"""Enable ``python -m costflow`` as an alternative to ``python CostFlow.py``.

Bootstraps optional runtime dependencies, then launches the GUI. Kept in sync
with the thin launcher in ``CostFlow.py``.
"""

from costflow.app.bootstrap import install_requirements

install_requirements()

from costflow.app.main_window import main  # noqa: E402

if __name__ == "__main__":
    main()
