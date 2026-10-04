"""Fixed adapter CLI for the separately namespaced, preserved native signer."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from scripts.cloud_fixed_signing_runtime import main

if __name__ == "__main__":
    raise SystemExit(main())
