"""Extract the byte-pinned original CostFlow reader into a new isolated directory."""

import argparse
import hashlib
import io
import json
from pathlib import Path
import subprocess
import sys
from zipfile import ZipFile


ARCHIVE_SHA256 = "f68b94150a865a2fb3c3da4a208407dd47aa3870337f7b6d25eda2072064fad4"
CLIENT_SHA256 = "64a1651f97ff8d30f7c9e9f145a7d5f95d4f5fffea696973f0d7240cbb67ab34"


def _verified_archive():
    archive = Path(__file__).with_name("original-reader.zip").read_bytes()
    if hashlib.sha256(archive).hexdigest() != ARCHIVE_SHA256:
        raise ValueError("Original reader archive changed")
    return ZipFile(io.BytesIO(archive))


def materialize(destination):
    root = Path(destination).absolute()
    with _verified_archive() as bundle:
        root.mkdir(exist_ok=False)
        bundle.extractall(root)
    return root


def verify(root):
    # Import the historical reader only in a fresh interpreter. The reader
    # itself verifies every source file, imported module and both validators.
    root = Path(root).resolve(strict=True)
    # Check the extracted scripts before importing them, including helper
    # modules which are outside the original business/source-tree checksum.
    with _verified_archive() as archive:
        files = set(archive.namelist())
        actual = set()
        for path in root.rglob("*"):
            if path.is_symlink() or not path.resolve().is_relative_to(root):
                raise ValueError("Unexpected link in original reader")
            if path.is_file():
                name = path.relative_to(root).as_posix()
                if name not in files or path.read_bytes() != archive.read(name):
                    raise ValueError("Original reader file changed")
                actual.add(name)
        if actual != files:
            raise ValueError("Original reader file missing")
    script = """
import hashlib, json, sys
from pathlib import Path
root = Path(sys.argv[1]).resolve()
sys.path[:0] = [str(root / "scripts"), str(root)]
import contract_publication_queries as queries
import contract_transition_export as facade
bridge = root / "scripts/native_export_bridge"
proof = {name: hashlib.sha256((bridge / name).read_bytes()).hexdigest()
         for name in facade.BRIDGE_FILES}
if queries.verify_original_sources() != root:
    raise ValueError("Original reader root changed")
modules = facade._load_bridge({"bridge_root": str(bridge), "bridge_modules": proof})
client_hash = modules["export_packet"].source_hash(root)
if client_hash != sys.argv[2]:
    raise ValueError("Original export client changed")
count = queries.prepare_fixed_readers(bridge, proof)
print(json.dumps({"source_tree": queries.ORIGINAL_TREE_SHA256,
                  "client_source": client_hash, "compiled_calls": count}))
"""
    run = subprocess.run(
        [sys.executable, "-I", "-B", "-c", script, str(root), CLIENT_SHA256],
        cwd=root, stdout=subprocess.PIPE, text=True, check=True,
    )
    return json.loads(run.stdout)


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("destination", type=Path, help="new directory for the original reader")
    root = materialize(cli.parse_args().destination)
    print(json.dumps(verify(root), sort_keys=True))
