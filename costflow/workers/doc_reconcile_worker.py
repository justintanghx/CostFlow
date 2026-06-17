"""本地文档核对 worker(大改造III F-M4): 后台跑 OCR → 抽取 → 语义映射 → 对账, 不冻结 UI。

owner req1: 右键"本地核对所选行" → 读附件(RapidOCR)+ 本行字段 → 逐行产 ``RecordReview``。
OCR/嵌入较慢(纯本机), 故放 QThread; SQLite(check_same_thread=False+RLock)跨线程安全, 故缓存
向量/OCR 文字的 DAO 可在本线程用。结果经 ``finished_ok`` 传回主线程开审阅弹窗。
"""

from __future__ import annotations

from PyQt6.QtCore import QThread, pyqtSignal


class DocReconcileWorker(QThread):
    progress = pyqtSignal(int, int, str)
    finished_ok = pyqtSignal(list)  # list[RecordReview]
    failed = pyqtSignal(str)

    def __init__(
        self,
        jobs,
        *,
        db=None,
        cost_code_index=None,
        use_embedder=True,
        use_ocr=True,
        model_caller=None,
        embed_model=None,
        vision_eye=None,
        code_matcher=None,
        parent=None,
    ):
        super().__init__(parent)
        self.jobs = list(jobs or [])  # [{"record_id", "system", "path"}]
        self.db = db
        self.cost_code_index = cost_code_index
        self.use_embedder = use_embedder
        self.use_ocr = use_ocr
        self.model_caller = model_caller
        self.embed_model = embed_model
        self.vision_eye = vision_eye  # 云视觉眼睛(可选): 图片优先云端读, 失败退本地 OCR
        # AI 按科目释义配码的 chat_fn(owner 2026-06-18): None → 走本地 TF-IDF/嵌入匹配。在本后台线程
        # 调用(网络), 不冻结 UI; 失败/未登录静默退本地。
        self.code_matcher = code_matcher
        self._abort = False

    def request_abort(self):
        self._abort = True

    def run(self):
        try:
            from costflow.db import CostCodeEmbeddingDAO
            from costflow.services.doc_intelligence import (
                extract_document,
                get_default_embedder,
                get_default_ocr_provider,
            )
            from costflow.services.doc_intelligence.review import build_record_review
            from costflow.services.doc_intelligence.semantic_map import SemanticMapper

            ocr_provider = get_default_ocr_provider() if self.use_ocr else None
            embedder = None
            if self.use_embedder:
                embedder = (
                    get_default_embedder(self.embed_model)
                    if self.embed_model
                    else get_default_embedder()
                )
            dao = CostCodeEmbeddingDAO(self.db) if self.db is not None else None
            mapper = None
            if self.cost_code_index is not None:
                mapper = SemanticMapper(self.cost_code_index, embedder=embedder, dao=dao)

            total = len(self.jobs)
            results = []
            for i, job in enumerate(self.jobs, 1):
                if self._abort:
                    self.failed.emit("用户取消")
                    return
                rid = job.get("record_id")
                self.progress.emit(i - 1, total, f"正在核对 {i}/{total}…")
                document = None
                path = job.get("path")
                if path:
                    try:
                        res = extract_document(
                            path,
                            model_caller=self.model_caller,
                            ocr_provider=ocr_provider,
                            vision_eye=self.vision_eye,
                        )
                        document = res.document
                        if self.db is not None and getattr(res, "ocr_text", ""):
                            self._cache_ocr(rid, path, res.ocr_text)
                        # ★AI 按「科目释义」逐行配码(已核验在字典里); 未登录/断网/失败 → 不动各行,
                        #   下游 split 退回本地 TF-IDF/嵌入匹配(优雅降级)。
                        if (
                            document is not None
                            and self.code_matcher is not None
                            and self.cost_code_index is not None
                        ):
                            try:
                                from costflow.services.doc_intelligence.ai_cost_match import (
                                    annotate_document_codes,
                                )

                                n, tot = annotate_document_codes(
                                    document, self.cost_code_index, self.code_matcher
                                )
                                print(f"ai code match rid={rid}: {n}/{tot} 行按释义配中")
                            except Exception as e:  # noqa: BLE001 — 配码失败不阻断, 退本地
                                print(f"ai code match failed rid={rid}: {e}")
                    except Exception as e:  # noqa: BLE001 — 单行抽取失败转 math-only, 不中断整批
                        print(f"reconcile extract failed rid={rid}: {e}")
                review = build_record_review(rid, job.get("system") or {}, document, mapper)
                if path:
                    import os

                    review.file_name = os.path.basename(path)
                results.append(review)
                self.progress.emit(i, total, f"已完成 {i}/{total}")
            self.finished_ok.emit(results)
        except Exception as e:  # noqa: BLE001
            import traceback

            traceback.print_exc()
            self.failed.emit(str(e))

    def _cache_ocr(self, record_id, path, text):
        try:
            import hashlib
            import os

            from costflow.db import OcrTextCacheDAO

            st = os.stat(path)
            fh = hashlib.sha1(f"{path}|{st.st_size}|{int(st.st_mtime)}".encode()).hexdigest()[:24]
            OcrTextCacheDAO(self.db).put(
                fh,
                path,
                text,
                ocr_engine="rapidocr",
                record_id=int(record_id) if record_id is not None else None,
                line_count=str(text).count("\n") + 1,
            )
        except Exception:  # noqa: BLE001 — 缓存失败无所谓
            pass
