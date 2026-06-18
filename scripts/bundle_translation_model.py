"""把本地 Ollama 里的翻译模型「打包随软件附带」(发布步骤, 在有该模型的机器上跑)。

owner 诉求: 模型随软件一起发, 用户不必单独 `ollama pull`(1GB 下载很慢)。本脚本把 Ollama
模型的 manifest + 全部 blob 原样镜像到一个目录(默认 ``dist/CostFlow/translation_model``),
随软件分发; 运行时 ``costflow.services.model_provision`` 再把它们「移植」进用户机器的 Ollama
仓库(纯本地文件拷贝, 秒级, 零下载)。镜像的是 Ollama 自己 pull 下来的同一批字节 → 模型行为
与 `ollama pull` 完全一致(含 chat 模板 / 采样参数, 它们就是 manifest 引用的 template/params blob)。

用法:
    python scripts/bundle_translation_model.py [target_dir] [model_ref]
    # 默认 target_dir=dist/CostFlow/translation_model, model_ref=maternion/hy-mt2:1.8b
"""

from __future__ import annotations

import json
import os
import shutil
import sys

# 防 Windows GBK 控制台/重定向文件对 ✓→· 等非 GBK 符号 UnicodeEncodeError(打包流水线里崩过)。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

DEFAULT_MODEL = "maternion/hy-mt2:1.8b"
DEFAULT_TARGET = os.path.join("dist", "CostFlow", "translation_model")


def ollama_store() -> str:
    """用户/本机 Ollama 模型仓库根(尊重 OLLAMA_MODELS 覆盖)。"""
    env = os.environ.get("OLLAMA_MODELS")
    if env:
        return env
    return os.path.join(os.path.expanduser("~"), ".ollama", "models")


def parse_ref(ref: str) -> tuple[str, str, str, str]:
    """``maternion/hy-mt2:1.8b`` → (registry, namespace, name, tag)。无命名空间→library。"""
    registry = "registry.ollama.ai"
    name_part, _, tag = ref.partition(":")
    tag = tag or "latest"
    bits = name_part.split("/")
    if len(bits) == 3:
        registry, namespace, name = bits
    elif len(bits) == 2:
        namespace, name = bits
    else:
        namespace, name = "library", bits[0]
    return registry, namespace, name, tag


def blob_filename(digest: str) -> str:
    """manifest 里 ``sha256:abc`` → 磁盘 blob 文件名 ``sha256-abc``。"""
    return digest.replace(":", "-")


def main(argv: list[str]) -> int:
    target = argv[1] if len(argv) > 1 else DEFAULT_TARGET
    model_ref = argv[2] if len(argv) > 2 else DEFAULT_MODEL

    store = ollama_store()
    registry, namespace, name, tag = parse_ref(model_ref)
    manifest_rel = os.path.join("manifests", registry, namespace, name, tag)
    manifest_src = os.path.join(store, manifest_rel)
    if not os.path.isfile(manifest_src):
        print(f"✗ 找不到模型 manifest: {manifest_src}")
        print(f"  请先在本机 `ollama pull {model_ref}` 后再运行本脚本。")
        return 1

    manifest = json.load(open(manifest_src, encoding="utf-8"))
    digests = []
    cfg = manifest.get("config") or {}
    if cfg.get("digest"):
        digests.append((cfg["digest"], int(cfg.get("size") or 0)))
    for layer in manifest.get("layers") or []:
        if layer.get("digest"):
            digests.append((layer["digest"], int(layer.get("size") or 0)))

    # 目标结构镜像 Ollama 仓库: <target>/manifests/... + <target>/blobs/sha256-...
    os.makedirs(os.path.join(target, os.path.dirname(manifest_rel)), exist_ok=True)
    os.makedirs(os.path.join(target, "blobs"), exist_ok=True)
    shutil.copy2(manifest_src, os.path.join(target, manifest_rel))

    blob_names = []
    total = 0
    for digest, size in digests:
        fn = blob_filename(digest)
        blob_names.append(fn)
        src = os.path.join(store, "blobs", fn)
        dst = os.path.join(target, "blobs", fn)
        if not os.path.isfile(src):
            print(f"✗ 缺 blob: {src}")
            return 1
        if os.path.isfile(dst) and os.path.getsize(dst) == os.path.getsize(src):
            print(f"  · 已存在跳过 {fn} ({os.path.getsize(src):,} B)")
        else:
            print(f"  → 拷贝 {fn} ({os.path.getsize(src):,} B) …")
            shutil.copy2(src, dst)
        total += os.path.getsize(dst)

    # 运行时清单: 列出附带的模型 + 其 manifest 相对路径 + blob 文件名(供 provision 校验/移植)。
    models_index = {
        "models": [
            {
                "name": model_ref,
                "manifest": manifest_rel.replace("\\", "/"),
                "blobs": blob_names,
            }
        ]
    }
    json.dump(
        models_index,
        open(os.path.join(target, "MODELS.json"), "w", encoding="utf-8"),
        ensure_ascii=False,
        indent=2,
    )
    print(f"✓ 已打包 {model_ref} → {target}  (共 {total:,} B ≈ {total / 1e9:.2f} GB)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
