"""Make NumPy's bundled DLLs discoverable before frozen imports begin."""

from __future__ import annotations

import os
import sys

_NUMPY_DLL_DIRECTORY = None


def _add_numpy_dll_directory() -> None:
    """Register the one-folder NumPy DLL directory for the frozen interpreter."""

    frozen_root = getattr(sys, "_MEIPASS", None)
    if not frozen_root:
        return
    numpy_libs = os.path.join(frozen_root, "numpy.libs")
    if not os.path.isdir(numpy_libs):
        return
    global _NUMPY_DLL_DIRECTORY
    try:
        os.environ["PATH"] = numpy_libs + os.pathsep + os.environ.get("PATH", "")
        _NUMPY_DLL_DIRECTORY = os.add_dll_directory(numpy_libs)
    except (AttributeError, OSError):
        # Source runs and unsupported platforms do not need this Windows loader seam.
        return


_add_numpy_dll_directory()
