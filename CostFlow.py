"""CostFlow — desktop application launcher (thin entry point).

The application itself lives in the :mod:`costflow` package. This file stays
intentionally small so the familiar ``python CostFlow.py`` keeps working:

1. bootstrap optional runtime dependencies (pip + Playwright kernel on first run);
2. hand off to :mod:`costflow.app.main_window`.

``MainWindow`` is re-exported for backward compatibility (tests and any external
scripts that referenced ``CostFlow.MainWindow``).
"""

from costflow.app.bootstrap import install_requirements

install_requirements()

# Imported after bootstrap so a fresh machine installs deps before the heavy
# GUI/automation modules load.
from costflow.app.main_window import MainWindow, main  # noqa: E402

__all__ = ["MainWindow", "main"]


if __name__ == "__main__":
    main()
