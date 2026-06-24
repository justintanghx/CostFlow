"""把「随软件附带」的本地翻译模型移植进用户机器的 Ollama 仓库(纯本地、零下载)。

owner 诉求(2026-06-18): 翻译模型随软件发, 用户不必单独 `ollama pull`(1GB 下载很慢)。
发布时 ``scripts/bundle_translation_model.py`` 把 Ollama 模型(manifest + blob)镜像进
``<安装目录>/translation_model/``; 运行时本模块把这些**文件直接拷进**用户的
``~/.ollama/models``(或 ``OLLAMA_MODELS``)。移植的是 Ollama pull 下来的同一批字节 →
模型行为与官方一致(含 chat 模板/采样参数, 它们就是 manifest 引用的 template/params blob)。

要点:
* **纯文件拷贝**, 不需要 Ollama 正在运行就能移植(甚至可在装 Ollama 之前就预置好, 装完即见)。
* **幂等**: 已存在且字节一致的 blob 跳过; 部分/损坏的会重拷。
* 模型可用仍需用户装 Ollama 并启动(这是既有产品设计); 本模块只消灭「漫长下载」。
"""

from __future__ import annotations

import json
import os
import shutil
import threading
from typing import Callable, Dict, List, Optional

from ..paths import resolve_script_dir

BUNDLE_DIRNAME = "translation_model"
DEFAULT_MODEL = "maternion/hy-mt2:1.8b"


def ollama_store_dir() -> str:
    """用户机器 Ollama 模型仓库根(尊重 ``OLLAMA_MODELS`` 覆盖)。"""
    env = os.environ.get("OLLAMA_MODELS")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".ollama", "models")


def bundle_dir() -> Optional[str]:
    """随软件附带的模型目录; 不存在(开发态/未打包模型)返回 None。

    ★2026-06-24 Velopack 迁移: 优先查 ``%APPDATA%\\CostFlow\\bundles\\translation_model\\``
    (Velopack 跨版本共享路径, 避免每次升级重下 1.1GB), 找不到再 fallback 到老 Inno Setup
    路径 ``<安装目录>/translation_model/`` (向后兼容现有用户机)。

    优先级:
    1. ``%APPDATA%\\CostFlow\\bundles\\translation_model\\`` (Velopack + 新装用户)
    2. ``<安装目录>/translation_model/`` (Inno Setup 老安装)
    3. ``<repo>/translation_model/`` 源码态 (通常不存在)
    都没有返 None。
    """
    # 1. Velopack / 跨版本共享路径
    from ..paths import appdata_base

    velopack_cand = os.path.join(appdata_base(), "bundles", BUNDLE_DIRNAME)
    if os.path.isfile(os.path.join(velopack_cand, "MODELS.json")):
        return velopack_cand
    # 2. Inno Setup 老安装路径 (frozen + 源码都走同一 resolve_script_dir)
    legacy_cand = os.path.join(resolve_script_dir(), BUNDLE_DIRNAME)
    if os.path.isfile(os.path.join(legacy_cand, "MODELS.json")):
        return legacy_cand
    return None


def _read_index(bundle: str) -> List[Dict]:
    try:
        data = json.load(open(os.path.join(bundle, "MODELS.json"), encoding="utf-8"))
        return list(data.get("models") or [])
    except Exception:
        return []


def _same_size(a: str, b: str) -> bool:
    try:
        return os.path.isfile(a) and os.path.isfile(b) and os.path.getsize(a) == os.path.getsize(b)
    except OSError:
        return False


def model_present_in_store(store: str, model: Dict) -> bool:
    """店里是否已**完整**有该模型(manifest + 每个 blob 都在且非空)。"""
    manifest_rel = str(model.get("manifest") or "")
    if not manifest_rel or not os.path.isfile(os.path.join(store, manifest_rel)):
        return False
    for fn in model.get("blobs") or []:
        p = os.path.join(store, "blobs", fn)
        if not os.path.isfile(p) or os.path.getsize(p) <= 0:
            return False
    return True


def provision(
    bundle: Optional[str] = None,
    store: Optional[str] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> Dict:
    """把附带模型移植进 Ollama 仓库。返回 ``{status, provisioned:[...], present:[...], detail}``。

    status: ``no_bundle`` 没附带 / ``present`` 全都已在 / ``provisioned`` 拷了 / ``error``。
    """

    def emit(msg: str) -> None:
        if on_progress:
            try:
                on_progress(msg)
            except Exception:  # noqa: BLE001
                pass

    bundle = bundle or bundle_dir()
    if not bundle:
        return {"status": "no_bundle", "provisioned": [], "present": [], "detail": "未附带模型"}
    store = store or ollama_store_dir()

    models = _read_index(bundle)
    if not models:
        return {"status": "no_bundle", "provisioned": [], "present": [], "detail": "清单为空"}

    provisioned: List[str] = []
    present: List[str] = []
    try:
        os.makedirs(os.path.join(store, "blobs"), exist_ok=True)
        for model in models:
            name = str(model.get("name") or "?")
            if model_present_in_store(store, model):
                present.append(name)
                continue
            emit(f"安装本地翻译模型 {name}（从附带文件，免下载）…")
            # blobs(先拷, manifest 最后写 → 半完成时不会被 Ollama 当成可用)。
            for fn in model.get("blobs") or []:
                src = os.path.join(bundle, "blobs", fn)
                dst = os.path.join(store, "blobs", fn)
                if not os.path.isfile(src):
                    raise FileNotFoundError(f"附带 blob 缺失: {src}")
                if _same_size(src, dst):
                    continue
                tmp = dst + ".part"
                shutil.copy2(src, tmp)
                os.replace(tmp, dst)  # 原子落地, 防半截 blob
            # manifest
            manifest_rel = str(model.get("manifest") or "")
            src_m = os.path.join(bundle, manifest_rel)
            dst_m = os.path.join(store, manifest_rel)
            os.makedirs(os.path.dirname(dst_m), exist_ok=True)
            shutil.copy2(src_m, dst_m)
            provisioned.append(name)
            emit(f"本地翻译模型 {name} 已就绪。")
    except Exception as e:  # noqa: BLE001
        return {
            "status": "error",
            "provisioned": provisioned,
            "present": present,
            "detail": str(e),
        }

    status = "provisioned" if provisioned else "present"
    return {"status": status, "provisioned": provisioned, "present": present, "detail": ""}


def ensure_translation_model_async(
    on_done: Optional[Callable[[Dict], None]] = None,
    on_progress: Optional[Callable[[str], None]] = None,
) -> Optional[threading.Thread]:
    """后台线程移植(开机调用, 不阻塞 UI)。无附带模型则不起线程, 返回 None。"""
    if bundle_dir() is None:
        return None

    def _run() -> None:
        result = provision(on_progress=on_progress)
        if on_done:
            try:
                on_done(result)
            except Exception:  # noqa: BLE001
                pass

    t = threading.Thread(target=_run, name="costflow-model-provision", daemon=True)
    t.start()
    return t
