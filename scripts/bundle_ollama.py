"""把本机 Ollama 的 **CPU 运行时** 打包随软件附带(发布步骤) —— 让用户**彻底不用装 Ollama**。

owner 2026-06-18: 要「彻底打包安装」, 翻译引擎也进包。Ollama 装目录 ~3GB 几乎全是 GPU 运行时
(cuda/rocm/vulkan), 翻译 1.8B 用 **CPU** 足够。本脚本只拷:
  * ollama.exe(~34MB)
  * lib/ollama 下的 **CPU** 件(ggml-cpu-*.dll / libllama*.dll / llama-server.exe / 各依赖 dll, ~35MB)
  跳过 lib/ollama/{cuda_*, rocm_*, vulkan} 子目录(GPU, 不需要)。
→ 约 70MB, 收进 ``<安装目录>/ollama_runtime/{ollama.exe, lib/ollama/*}``。
运行时 ``services/ollama_runtime`` 拉起它(私有端口 + OLLAMA_MODELS 指向附带模型仓库)。

用法: python scripts/bundle_ollama.py [target_dir]   (默认 dist/CostFlow/ollama_runtime)
"""

from __future__ import annotations

import os
import shutil
import sys

# 防 Windows GBK 控制台/重定向文件对非 GBK 符号 UnicodeEncodeError。
try:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
except Exception:
    pass

DEFAULT_TARGET = os.path.join("dist", "CostFlow", "ollama_runtime")
# lib/ollama 下要跳过的 GPU 运行时子目录前缀。
_GPU_PREFIXES = ("cuda", "rocm", "vulkan")


def find_ollama_dir() -> str | None:
    """定位本机 Ollama 安装目录(含 ollama.exe)。"""
    cands = [
        os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama"),
        os.path.join(os.environ.get("ProgramFiles", ""), "Ollama"),
    ]
    which = shutil.which("ollama")
    if which:
        cands.insert(0, os.path.dirname(which))
    for d in cands:
        if d and os.path.isfile(os.path.join(d, "ollama.exe")):
            return d
    return None


def main(argv: list[str]) -> int:
    target = argv[1] if len(argv) > 1 else DEFAULT_TARGET
    src = find_ollama_dir()
    if not src:
        print("[x] 没找到本机 Ollama(ollama.exe)。请先安装 Ollama 并 `ollama pull` 模型后再打包。")
        return 1
    print(f"Ollama 源: {src}")

    os.makedirs(target, exist_ok=True)
    # 1) ollama.exe
    shutil.copy2(os.path.join(src, "ollama.exe"), os.path.join(target, "ollama.exe"))

    # 2) lib/ollama 下的 CPU 件(跳过 GPU 子目录)。
    src_lib = os.path.join(src, "lib", "ollama")
    dst_lib = os.path.join(target, "lib", "ollama")
    if not os.path.isdir(src_lib):
        print(f"[x] 缺 {src_lib}(Ollama 版本结构不同?)。")
        return 1
    os.makedirs(dst_lib, exist_ok=True)
    total = 0
    for name in os.listdir(src_lib):
        full = os.path.join(src_lib, name)
        if os.path.isdir(full):
            if name.lower().startswith(_GPU_PREFIXES):
                continue  # 跳过 GPU 运行时
            shutil.copytree(full, os.path.join(dst_lib, name), dirs_exist_ok=True)
        else:
            shutil.copy2(full, os.path.join(dst_lib, name))
            total += os.path.getsize(full)

    # 校验: 至少有 ollama.exe + 一个 ggml-cpu dll。
    has_cpu = any(n.lower().startswith("ggml-cpu") for n in os.listdir(dst_lib))
    ok = os.path.isfile(os.path.join(target, "ollama.exe")) and has_cpu
    size = sum(os.path.getsize(os.path.join(r, f)) for r, _d, fs in os.walk(target) for f in fs)
    print(f"{'[ok]' if ok else '[x]'} 打包 Ollama CPU 运行时 → {target}  (~{size / 1e6:.0f} MB)")
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
