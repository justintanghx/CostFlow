"""文档智能 —— 嵌入语义映射(大改造III F-M3, 轻量 AI: 明细 → Cost Code + 拆分额)。

owner 核心疑问"一份 $2000 采购票怎么知道涉及哪些 Cost Code、各多少钱": 机器这样推 ——
文件每行明细文字(RapidOCR 读出)⟷ 科目释义字典每个 Code 的描述, 用**嵌入模型**(fastembed
bge-small, 纯 CPU 毫秒级)求语义最近 → 每行配一个 Code + 置信 → 按 Code 汇总金额 → 提议拆分。

分层(准确优先, 宁缺毋滥):
  ① 先码精确 + 字面模糊(复用 ``budget_recognition.recognize_split_cost_code``, 不依赖模型);
  ② 再嵌入语义最近(字面对不上但语义相近, 如 "drywall screws"≈Gypsum Board);
  ③ 都低于阈值 → 标 unmatched(⚠️ 交人确认)。
缺 fastembed/模型未下 → 只走 ①(优雅降级, 不崩)。向量缓存在 ``cost_code_embeddings`` 表(算一次)。

铁律: 金额求和由代码做; 模型只做"语义相近"判断, 低置信交人勾选。本模块纯逻辑(吃 index + 文本),
``embedder`` 可注入便于单测(不必真装 fastembed)。
"""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

DEFAULT_EMBED_MODEL = "BAAI/bge-small-en-v1.5"
# 语义命中阈值(余弦相似度, 0..1)。低于此视为"对不上"留 unmatched。可在设置里调。
EMBED_THRESHOLD = 0.68


def _fastembed_cache_dir() -> str:
    """模型缓存到 ``~/.costflow/models/fastembed``(持久; 默认 temp 会被系统清理重下)。"""
    d = os.path.join(os.path.expanduser("~"), ".costflow", "models", "fastembed")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:  # noqa: BLE001
        pass
    return d


# --------------------------------------------------------------------------- #
# 嵌入器(fastembed) —— 接口 + 默认实现 + 优雅降级
# --------------------------------------------------------------------------- #
class Embedder:
    """嵌入器接口: ``embed(texts)->list[list[float]]``。``name`` 用于向量缓存键。"""

    name = "embedder"

    def embed(self, texts: List[str]) -> List[List[float]]:  # pragma: no cover - 接口
        raise NotImplementedError


class FastEmbedEmbedder(Embedder):
    """fastembed(ONNX bge-small, 纯 CPU)。惰性 + 类级单例(按模型名), 首次会下模型(约 130MB)。"""

    _cache: Dict[str, object] = {}

    def __init__(self, model: str = DEFAULT_EMBED_MODEL):
        self.name = model

    def _model(self):
        m = FastEmbedEmbedder._cache.get(self.name)
        if m is None:
            from fastembed import TextEmbedding

            m = TextEmbedding(self.name, cache_dir=_fastembed_cache_dir())
            FastEmbedEmbedder._cache[self.name] = m
        return m

    def embed(self, texts: List[str]) -> List[List[float]]:
        return [list(map(float, v)) for v in self._model().embed(list(texts))]


def fastembed_available() -> bool:
    try:
        import fastembed  # noqa: F401

        return True
    except Exception:  # noqa: BLE001
        return False


def get_default_embedder(model: str = DEFAULT_EMBED_MODEL) -> Optional[Embedder]:
    """有 fastembed 就返回 ``FastEmbedEmbedder``, 否则 None(优雅降级, 只走字面识别)。"""
    if fastembed_available():
        return FastEmbedEmbedder(model)
    return None


# --------------------------------------------------------------------------- #
# 向量数学(numpy)
# --------------------------------------------------------------------------- #
def _normalize(vec):
    import numpy as np

    arr = np.asarray(vec, dtype=np.float32)
    n = float(np.linalg.norm(arr))
    return arr / n if n > 0 else arr


def _text_hash(text: str) -> str:
    return hashlib.sha1(str(text or "").encode("utf-8")).hexdigest()[:16]


# --------------------------------------------------------------------------- #
# 映射结果
# --------------------------------------------------------------------------- #
@dataclass
class MappedLine:
    description: str = ""
    amount: float = 0.0
    code: str = ""
    desc_zh: str = ""
    score: float = 0.0
    method: str = ""  # literal / embed / unmatched


@dataclass
class MappingResult:
    lines: List[MappedLine] = field(default_factory=list)
    by_code: Dict[str, float] = field(default_factory=dict)  # 提议拆分: code → 金额合计
    unmatched_amount: float = 0.0
    total: Optional[float] = None
    receipt_trade: object = None  # TradeResult|None: 整票工种判定(逐行配不准的零售小票兜底)
    trade_split: object = None  # TradeSplit|None: 大类码拆分(工种→CSI大类; 旧路径/req1 用)
    leaf_split: object = (
        None  # TradeSplit|None: 叶子码拆分(工种锁族+只材料+解释分rough/finish; 新核对结果用)
    )


def _num(x) -> Optional[float]:
    if x is None or x == "":
        return None
    try:
        return float(str(x).replace(",", "").replace("$", "").strip())
    except (TypeError, ValueError):
        return None


class SemanticMapper:
    """把"文件明细文字"映射到 Cost Code(① 字面识别 → ② 嵌入语义 → ③ unmatched)。

    ``index`` = CostCodeIndex(科目释义字典); ``embedder`` 注入(缺=只走字面); ``dao`` =
    CostCodeEmbeddingDAO(可选, 缓存字典向量算一次)。
    """

    def __init__(
        self,
        index,
        *,
        embedder: Optional[Embedder] = None,
        dao=None,
        threshold: float = EMBED_THRESHOLD,
    ):
        self.index = index
        self.embedder = embedder
        self.dao = dao
        self.threshold = threshold
        self._codes: List[str] = []
        self._descs: Dict[str, str] = {}
        self._matrix = None  # np.ndarray [n, dim] (已归一化)
        self._ready = False

    # ---- 字典文本(嵌入源) --------------------------------------------------
    def _code_text(self, entry) -> str:
        """一个 Cost Code 的嵌入文本: 英文描述 + 英文释义 + 中文(尽量丰富语义)。"""
        parts = [
            getattr(entry, "description", ""),
            getattr(entry, "scope_en", ""),
            getattr(entry, "desc_zh", ""),
            getattr(entry, "scope_zh", ""),
        ]
        return " ; ".join(p for p in parts if p).strip()

    # ---- 预备字典向量(算一次, 缓存) ---------------------------------------
    def ensure_embeddings(self) -> bool:
        """嵌入字典每个码(优先用 DAO 缓存的向量; 缺/失效才算)。返回是否就绪(有 embedder + 有码)。"""
        if self._ready:
            return self._matrix is not None
        self._ready = True
        if self.embedder is None or self.index is None:
            return False
        import numpy as np

        entries = [e for e in getattr(self.index, "ordered", []) if getattr(e, "code", "")]
        model = self.embedder.name
        codes: List[str] = []
        vectors: List = []
        to_embed: List[Tuple[str, str, str]] = []  # (code, text, text_hash) 需现算的
        for e in entries:
            text = self._code_text(e)
            if not text:
                continue
            th = _text_hash(text)
            self._descs[e.code] = getattr(e, "desc_zh", "") or getattr(e, "description", "")
            cached = self.dao.get(e.code, "combined", model) if self.dao is not None else None
            if cached and cached.get("text_hash") == th and cached.get("vector"):
                vec = np.frombuffer(cached["vector"], dtype=np.float32)
                codes.append(e.code)
                vectors.append(_normalize(vec))
            else:
                to_embed.append((e.code, text, th))
        if to_embed:
            embs = self.embedder.embed([t for _, t, _ in to_embed])
            for (code, _text, th), emb in zip(to_embed, embs):
                arr = np.asarray(emb, dtype=np.float32)
                if self.dao is not None:
                    try:
                        self.dao.put(
                            code,
                            "combined",
                            model,
                            dim=int(arr.shape[0]),
                            vector=arr.tobytes(),
                            text_hash=th,
                            source_text=_text[:300],
                        )
                    except Exception:  # noqa: BLE001 — 缓存失败不影响本次映射
                        pass
                codes.append(code)
                vectors.append(_normalize(arr))
        if not codes:
            return False
        self._codes = codes
        self._matrix = np.vstack(vectors)
        return True

    # ---- 单行映射 ---------------------------------------------------------
    def map_text(self, text: str) -> Tuple[str, str, float, str]:
        """一行明细文字 → (code, desc_zh, score, method)。method ∈ literal/embed/unmatched。"""
        text = str(text or "").strip()
        if not text:
            return ("", "", 0.0, "unmatched")
        # ① 字面识别(码精确 + 描述模糊 + 关键词), 复用既有引擎, 不依赖模型。
        try:
            from .recognition_bridge import literal_cost_code

            code, desc_zh, state = literal_cost_code(text, self.index)
        except Exception:  # noqa: BLE001
            code, desc_zh, state = ("", "", "")
        if code:
            return (code, desc_zh, 0.95 if state == "confirmed" else 0.8, "literal")
        # ② 嵌入语义最近。
        if self.ensure_embeddings() and self._matrix is not None:
            import numpy as np

            q = _normalize(self.embedder.embed([text])[0])
            scores = self._matrix @ q
            j = int(np.argmax(scores))
            best = float(scores[j])
            if best >= self.threshold:
                code = self._codes[j]
                return (code, self._descs.get(code, ""), best, "embed")
            return ("", "", best, "unmatched")
        return ("", "", 0.0, "unmatched")

    # ---- 整篇文档映射 → 提议拆分 ------------------------------------------
    def map_document(self, document) -> MappingResult:
        """文件每行明细 → Code, 按 Code 汇总金额 → 提议拆分(by_code) + unmatched 金额。"""
        res = MappingResult(total=_num(getattr(document, "total", None)))
        for it in getattr(document, "line_items", None) or []:
            amt = _num(getattr(it, "amount", None)) or 0.0
            code, desc_zh, score, method = self.map_text(getattr(it, "description", ""))
            res.lines.append(
                MappedLine(
                    description=str(getattr(it, "description", "") or ""),
                    amount=amt,
                    code=code,
                    desc_zh=desc_zh,
                    score=round(score, 3),
                    method=method,
                )
            )
            if code:
                res.by_code[code] = round(res.by_code.get(code, 0.0) + amt, 2)
            else:
                res.unmatched_amount = round(res.unmatched_amount + amt, 2)
        # 整票工种判定: 零售小票货号逐行配不准时, 据工种关键词把整张票判成一个工种 → 配该工种 Code。
        try:
            from .receipt_classify import classify_receipt

            agg = (
                (getattr(document, "raw_text", "") or "")
                + " "
                + " ".join(
                    str(getattr(it, "description", "") or "")
                    for it in (getattr(document, "line_items", None) or [])
                )
            )
            res.receipt_trade = classify_receipt(agg, self)
        except Exception:  # noqa: BLE001 — 工种判定失败不影响逐行结果
            res.receipt_trade = None
        # 多工种拆分(零售小票一票多 Cost Code): 逐行判工种→配码→按码汇总, 税费摊入各码使求和=总额。
        try:
            from .receipt_classify import split_by_trade

            res.trade_split = split_by_trade(document, self)
        except Exception:  # noqa: BLE001 — 拆分失败不影响逐行/整票结果
            res.trade_split = None
        # 叶子码拆分(owner 2026-06-16 细码): 工种锁族 + 采购小票只材料 + 解释分 rough/finish。
        try:
            from .receipt_classify import split_by_leaf

            res.leaf_split = split_by_leaf(document, self)
        except Exception:  # noqa: BLE001 — 叶子拆分失败退回大类(trade_split)
            res.leaf_split = None
        return res
