"""Offline TAR metadata tests; no Docker, network or service."""
import hashlib
import io
import json
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from artifact_identity import inspect_archive, verify_engine_image

MT = "application/vnd.oci.image.manifest.v1+json"


def fixture(mode="direct", defect=None):
    blobs = {}

    def blob(value, duplicate=False):
        raw = json.dumps(value).encode()
        if duplicate:
            raw = raw.replace(b'"schemaVersion": 2', b'"schemaVersion": 2, "schemaVersion": 2')
        digest = hashlib.sha256(raw).hexdigest()
        blobs["blobs/sha256/" + digest] = raw
        return {"digest": "sha256:" + digest, "size": len(raw)}

    config = {"architecture": "arm64" if defect == "architecture" else "amd64",
              "os": "linux", "config": {}, "rootfs": {"diff_ids": []}}
    config_ref = blob(config)
    platform = {"schemaVersion": 2, "mediaType": MT, "config": dict(config_ref), "layers": []}
    if defect == "config_size":
        platform["config"]["size"] += 1
    if defect == "layers":
        platform["layers"] = [{"digest": "sha256:" + "0" * 64, "size": 1}]
    direct = blob(platform, duplicate=defect == "duplicate_key")
    if defect == "blob_hash":
        blobs["blobs/sha256/" + direct["digest"][7:]] += b" "
    direct["mediaType"] = MT
    root_descriptor = dict(direct)
    if mode == "nested":
        child = dict(direct, platform={"architecture": "amd64", "os": "linux"})
        root_descriptor = blob({"manifests": [child]})
        root_descriptor["mediaType"] = "application/vnd.oci.image.index.v1+json"
    if defect == "size":
        root_descriptor["size"] += 1
    if defect == "platform":
        root_descriptor["platform"] = {"architecture": "arm64", "os": "linux"}
    if defect == "digest":
        root_descriptor["digest"] = "sha256:" + "0" * 64
    root = {"manifests": [root_descriptor] * (2 if defect == "multi" else 1)}
    blobs["index.json"] = json.dumps(root).encode()
    blobs["manifest.json"] = json.dumps([{"Config": "blobs/sha256/" + config_ref["digest"][7:],
                                          "Layers": [], "RepoTags": []}]).encode()
    out = io.BytesIO()
    with tarfile.open(fileobj=out, mode="w") as archive:
        for name, raw in blobs.items():
            entry = tarfile.TarInfo(name)
            entry.size = len(raw)
            archive.addfile(entry, io.BytesIO(raw))
            if defect == "duplicate_member" and name == "index.json":
                archive.addfile(entry, io.BytesIO(raw))
    return out.getvalue()


class DirectManifestTests(unittest.TestCase):
    def inspect(self, mode="direct", defect=None):
        raw = fixture(mode, defect)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "image.tar"
            path.write_bytes(raw)
            return inspect_archive(path, hashlib.sha256(raw).hexdigest(), len(raw))

    def test_direct_and_nested_keep_both_engine_id_modes(self):
        for mode in ("direct", "nested"):
            d = self.inspect(mode)
            for engine in ("classic", "oci"):
                expected = d["config_id" if engine == "classic" else "oci_index"]
                actual = {"Id": expected, "Architecture": "amd64", "Os": "linux",
                          "RootFS": {"Layers": []}, "Config": {}}
                self.assertEqual(verify_engine_image(actual, d, engine), expected)
            if mode == "direct":
                self.assertEqual(d["platform_manifest"], d["oci_index"])

    def test_reject_invalid_direct_shapes(self):
        for defect in ("architecture", "config_size", "layers", "duplicate_key", "size",
                       "platform", "digest", "multi", "duplicate_member", "blob_hash"):
            with self.subTest(defect=defect), self.assertRaises((RuntimeError, KeyError)):
                self.inspect(defect=defect)


if __name__ == "__main__":
    unittest.main()
