"""内置 Ollama 引擎 —— 让翻译/本地 AI **彻底不依赖用户自己装 Ollama**(owner 2026-06-18)。

打包时 ``scripts/bundle_ollama.py`` 把 ollama.exe + CPU 运行时拷进 ``<安装目录>/ollama_runtime/``;
模型由 ``scripts/bundle_translation_model.py`` 放在 ``<安装目录>/translation_model/``(Ollama 仓库布局)。
运行时本模块:

* 若**系统**已装并跑着 Ollama 且有该模型 → 直接用它(尊重用户已有环境)。
* 否则拉起**内置** ``ollama serve``(私有端口 + ``OLLAMA_MODELS`` 指向附带模型仓库, 模型**直接可用,
  无需移植**)→ 返回它的 base_url 供翻译用。
* 都没有(开发态/未打包) → 回退默认地址(翻译失败给清晰指引)。

进程**单例**, 退出时(atexit / 主窗关闭)关掉。纯本地、离线、零安装。**llama-cpp-python 无 Py3.14 轮子,
故走「内置 Ollama 运行时」这条最稳的路**(翻译代码零改动, 行为与系统 Ollama 完全一致)。
"""

from __future__ import annotations

import atexit
import os
import subprocess
import threading
import time
from typing import Optional

RUNTIME_DIRNAME = "ollama_runtime"
MODELS_DIRNAME = "translation_model"
BUNDLED_PORT = 11435  # 避开系统 Ollama 默认 11434
DEFAULT_MODEL = "maternion/hy-mt2:1.8b"
DEFAULT_BASE = "http://localhost:11434"

_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None
_base: Optional[str] = None


def _script_dir() -> str:
    from ..paths import resolve_script_dir

    return resolve_script_dir()


def _bundles_appdata_dir() -> str:
    """``%APPDATA%\\CostFlow\\bundles\\`` — Velopack 跨版本共享根。"""
    from ..paths import appdata_base

    return os.path.join(appdata_base(), "bundles")


def bundled_ollama_exe() -> Optional[str]:
    """随软件附带的 ollama.exe; 不存在(开发态/未打包)返回 None。

    ★2026-06-24 Velopack 迁移: 优先查 ``%APPDATA%\\CostFlow\\bundles\\ollama_runtime\\`` (跨版本共享),
    再 fallback 到老 Inno Setup 路径 ``<安装目录>/ollama_runtime/``。
    """
    velopack = os.path.join(_bundles_appdata_dir(), RUNTIME_DIRNAME, "ollama.exe")
    if os.path.isfile(velopack):
        return velopack
    legacy = os.path.join(_script_dir(), RUNTIME_DIRNAME, "ollama.exe")
    return legacy if os.path.isfile(legacy) else None


def bundled_models_dir() -> Optional[str]:
    """随软件附带的模型仓库(Ollama 布局, 含 blobs/).

    ★2026-06-24 Velopack 迁移: 与 bundled_ollama_exe 同款优先级 (APPDATA 优先, install 兜底)。
    """
    velopack = os.path.join(_bundles_appdata_dir(), MODELS_DIRNAME)
    if os.path.isdir(os.path.join(velopack, "blobs")):
        return velopack
    legacy = os.path.join(_script_dir(), MODELS_DIRNAME)
    return legacy if os.path.isdir(os.path.join(legacy, "blobs")) else None


def _reachable(base: str, timeout: float = 1.5) -> Optional[dict]:
    """GET /api/tags; 通则返回 json, 否则 None(不抛)。"""
    try:
        import httpx

        r = httpx.get(base.rstrip("/") + "/api/tags", timeout=timeout)
        if r.status_code == 200:
            return r.json()
    except Exception:
        return None
    return None


def _has_model(tags: Optional[dict], model: str) -> bool:
    names = [
        str(m.get("name") or m.get("model") or "") for m in (tags or {}).get("models", []) or []
    ]
    stem = model.split(":")[0]
    return any(n == model or n.startswith(stem) for n in names)


def ensure_engine(default_base: str = DEFAULT_BASE, model: str = DEFAULT_MODEL) -> str:
    """返回可用于翻译的 Ollama base_url。优先系统(已跑且有模型), 否则拉起内置引擎; 都无则回退默认。"""
    global _proc, _base
    # 1) 系统 Ollama 已跑且有模型 → 用它。
    tags = _reachable(default_base)
    if tags is not None and _has_model(tags, model):
        return default_base.rstrip("/")
    with _lock:
        # 2) 内置引擎已起且仍活 → 复用。
        if _base and _reachable(_base) is not None:
            return _base
        exe = bundled_ollama_exe()
        models = bundled_models_dir()
        if not exe or not models:
            return default_base.rstrip("/")  # 没内置 → 回退(失败给清晰指引)
        base = f"http://127.0.0.1:{BUNDLED_PORT}"
        # 端口已被(上次残留的)内置引擎占用且可用 → 直接复用。
        existing = _reachable(base)
        if existing is not None and _has_model(existing, model):
            _base = base
            return base
        env = dict(os.environ)
        env["OLLAMA_HOST"] = f"127.0.0.1:{BUNDLED_PORT}"
        env["OLLAMA_MODELS"] = models
        env.pop("OLLAMA_DEBUG", None)
        try:
            proc = subprocess.Popen(
                [exe, "serve"],
                env=env,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000),
            )
        except Exception as e:  # noqa: BLE001
            print(f"[ollama_runtime] spawn failed: {e}")
            return default_base.rstrip("/")
        for _ in range(60):  # 等服务起来(最多 ~30s)
            if _reachable(base) is not None:
                _proc = proc
                _base = base
                atexit.register(stop_engine)
                return base
            if proc.poll() is not None:  # 进程已退出 → 放弃
                break
            time.sleep(0.5)
        try:
            proc.terminate()
        except Exception:  # noqa: BLE001
            pass
        return default_base.rstrip("/")


def warm_engine_async(default_base: str = DEFAULT_BASE, model: str = DEFAULT_MODEL) -> None:
    """开机后台预热(把内置引擎先拉起来, 让首次翻译不等)。无内置则什么都不做。"""
    if bundled_ollama_exe() is None:
        return

    threading.Thread(
        target=lambda: ensure_engine(default_base, model),
        name="costflow-ollama-warm",
        daemon=True,
    ).start()


def stop_engine() -> None:
    """关掉内置引擎进程(退出 / 主窗关闭时调; 幂等)。"""
    global _proc, _base
    p, _proc, _base = _proc, None, None
    if p is None:
        return
    try:
        p.terminate()
        p.wait(timeout=8)
    except Exception:  # noqa: BLE001
        try:
            p.kill()
        except Exception:  # noqa: BLE001
            pass
