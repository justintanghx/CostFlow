"""本地翻译模型「附带→移植进 Ollama 仓库」单测(services/model_provision)。

纯文件操作(不需要 Ollama / Qt), 验证: 移植成功 + 幂等 + 半截 blob 重拷 + 无附带优雅返回。
"""

from __future__ import annotations

import json
import os

from costflow.services import model_provision as mp


def _make_bundle(root, blobs):
    """造一个最小「附带模型」目录, 镜像 Ollama 仓库结构。返回 (bundle_dir, model_dict)。"""
    bundle = os.path.join(root, "translation_model")
    manifest_rel = "manifests/registry.ollama.ai/acme/mt/1.0b"
    os.makedirs(os.path.join(bundle, os.path.dirname(manifest_rel)))
    os.makedirs(os.path.join(bundle, "blobs"))
    with open(os.path.join(bundle, manifest_rel), "w", encoding="utf-8") as fh:
        fh.write('{"layers": []}')
    blob_names = []
    for name, content in blobs.items():
        blob_names.append(name)
        with open(os.path.join(bundle, "blobs", name), "wb") as fh:
            fh.write(content)
    model = {"name": "acme/mt:1.0b", "manifest": manifest_rel, "blobs": blob_names}
    json.dump(
        {"models": [model]},
        open(os.path.join(bundle, "MODELS.json"), "w", encoding="utf-8"),
        ensure_ascii=False,
    )
    return bundle, model


def test_provision_copies_then_idempotent(tmp_path):
    root = str(tmp_path)
    bundle, model = _make_bundle(root, {"sha256-aaa": b"MODELBYTES", "sha256-bbb": b"TPL"})
    store = os.path.join(root, "store")

    assert not mp.model_present_in_store(store, model)
    r1 = mp.provision(bundle=bundle, store=store)
    assert r1["status"] == "provisioned"
    assert "acme/mt:1.0b" in r1["provisioned"]
    assert os.path.isfile(os.path.join(store, model["manifest"]))
    assert os.path.isfile(os.path.join(store, "blobs", "sha256-aaa"))
    assert mp.model_present_in_store(store, model)

    # 再来一次 → 已全在, present, 不重拷。
    r2 = mp.provision(bundle=bundle, store=store)
    assert r2["status"] == "present"
    assert r2["provisioned"] == []


def test_partial_blob_is_recopied(tmp_path):
    root = str(tmp_path)
    bundle, model = _make_bundle(root, {"sha256-aaa": b"FULLCONTENT", "sha256-bbb": b"T"})
    store = os.path.join(root, "store")
    os.makedirs(os.path.join(store, "blobs"))
    # 预放一个「半截」blob(大小不符) → 应被重拷。
    with open(os.path.join(store, "blobs", "sha256-aaa"), "wb") as fh:
        fh.write(b"HALF")
    assert not mp.model_present_in_store(store, model)
    r = mp.provision(bundle=bundle, store=store)
    assert r["status"] == "provisioned"
    with open(os.path.join(store, "blobs", "sha256-aaa"), "rb") as fh:
        assert fh.read() == b"FULLCONTENT"


def test_no_bundle_returns_gracefully(tmp_path):
    # 指向一个没有 MODELS.json 的目录 → no_bundle, 不抛。
    r = mp.provision(bundle=str(tmp_path / "nope"), store=str(tmp_path / "store"))
    assert r["status"] == "no_bundle"
