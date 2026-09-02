from __future__ import annotations

import copy
import hashlib
import json
import os
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from admin_service import backup_retention

COS = "costflow-private-cos:private-bucket/costflow-backups"
ONEDRIVE = "costflow-onedrive:CostFlowBackups"
NOW = datetime(2026, 9, 2, 12, tzinfo=UTC)


class FakeRclone:
    def __init__(self, listings: dict[str, list[dict[str, object]]]) -> None:
        self.listings = listings
        self.commands: list[list[str]] = []
        self.deleted: list[str] = []
        self.delete_failures: set[str] = set()
        self.hash_overrides: dict[str, str] = {}

    def __call__(self, command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        self.commands.append(command)
        if "lsjson" in command:
            target = command[command.index("lsjson") + 1]
            if "--recursive" in command:
                payload = self.listings.get(target, [])
            else:
                payload = []
                for base, items in self.listings.items():
                    for item in items:
                        if target == f"{base}/{item['Path']}":
                            payload.append(
                                {
                                    "Path": Path(str(item["Path"])).name,
                                    "Size": item["Size"],
                                    "ModTime": item["ModTime"],
                                    "IsDir": False,
                                }
                            )
            return subprocess.CompletedProcess(command, 0, json.dumps(payload), "")
        if "hashsum" in command:
            target = command[command.index("SHA-256") + 1]
            digest = self.hash_overrides.get(
                target, hashlib.sha256(target.encode("utf-8")).hexdigest()
            )
            return subprocess.CompletedProcess(
                command,
                0,
                f"{digest}  {Path(target).name}\n",
                "",
            )
        if "deletefile" in command:
            target = command[command.index("deletefile") + 1]
            self.deleted.append(target)
            return subprocess.CompletedProcess(
                command,
                1 if target in self.delete_failures else 0,
                "",
                "simulated failure" if target in self.delete_failures else "",
            )
        raise AssertionError(f"unexpected rclone command: {command}")


def _cloud_item(path: str, when: datetime, size: int = 100) -> dict[str, object]:
    return {
        "Path": path,
        "Size": size,
        "ModTime": when.isoformat().replace("+00:00", "Z"),
        "IsDir": False,
    }


def _monthly_backup_items(
    period: str,
    when: datetime,
    *,
    suffix: str = "id",
) -> list[dict[str, object]]:
    backup_id = f"monthly-{period}01-{suffix}"
    database = f"costflow-daily-{period}-database.dump.gpg"
    globals_file = f"costflow-daily-{period}-globals.sql.gpg"
    return [
        _cloud_item(f"{backup_id}/{database}", when),
        _cloud_item(f"{backup_id}/{database}.sha256", when, 64),
        _cloud_item(f"{backup_id}/{globals_file}", when),
        _cloud_item(f"{backup_id}/{globals_file}.sha256", when, 64),
    ]


def _write_status(
    root: Path,
    name: str,
    *,
    backup_id: str,
    objects: dict[str, str] | None = None,
) -> None:
    components = {}
    if objects:
        components = {
            "database": {
                "objects": {
                    destination: {"object": object_name}
                    for destination, object_name in objects.items()
                }
            }
        }
    payload = {
        "schema": "costflow.backup_status.v2",
        "kind": name.split(".", 1)[0],
        "backup_id": backup_id,
        "components": components,
    }
    (root / "status" / name).write_text(json.dumps(payload), encoding="utf-8")


def _set_age(path: Path, age: timedelta) -> None:
    timestamp = (NOW - age).timestamp()
    os.utime(path, (timestamp, timestamp))


def _workspace(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "backups"
    for name in ("hourly", "daily", "monthly", "release", "status"):
        (root / name).mkdir(parents=True, exist_ok=True)
    config = tmp_path / "rclone.conf"
    config.write_text("[test]\ntype = local\n", encoding="utf-8")
    _write_status(root, "hourly.latest.json", backup_id="hourly-current")
    _write_status(root, "daily.latest.json", backup_id="daily-current")
    return root.resolve(), config.resolve()


def _empty_listings() -> dict[str, list[dict[str, object]]]:
    return {
        f"{COS}/hourly": [],
        f"{COS}/daily": [],
        f"{COS}/monthly": [],
        f"{ONEDRIVE}/daily": [],
        f"{ONEDRIVE}/monthly": [],
    }


def _write_manifest(path: Path, payload: dict[str, object]) -> str:
    raw = (json.dumps(payload, indent=2, sort_keys=True) + "\n").encode()
    path.write_bytes(raw)
    return hashlib.sha256(raw).hexdigest()


def _apply(
    *,
    manifest: Path,
    digest: str,
    result: Path,
    root: Path,
    config: Path,
    fake: FakeRclone,
    unlinked: list[Path],
) -> dict[str, object]:
    return backup_retention.apply_plan(
        manifest_path=manifest,
        approved_manifest_sha256=digest,
        approval_id="GATE-S-RETENTION-20260902",
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        result_out=result,
        run=fake,
        unlink_file=unlinked.append,
    )


def test_plan_selects_exact_retention_and_preserves_latest_status(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    old_hourly = root / "hourly" / "costflow-hourly-old-database.dump.gpg"
    fresh_hourly = root / "hourly" / "costflow-hourly-fresh-database.dump.gpg"
    status_hourly = root / "hourly" / "costflow-hourly-current-database.dump.gpg"
    old_daily = root / "daily" / "costflow-daily-old-database.dump.gpg"
    for path, age in (
        (old_hourly, timedelta(hours=49)),
        (fresh_hourly, timedelta(hours=47)),
        (status_hourly, timedelta(days=20)),
        (old_daily, timedelta(days=15)),
    ):
        path.write_bytes(path.name.encode())
        _set_age(path, age)

    protected_cos_rel = "daily-protected/database.dump.gpg"
    protected_cos = f"{COS}/daily/{protected_cos_rel}"
    protected_onedrive = f"{ONEDRIVE}/daily/{protected_cos_rel}"
    _write_status(
        root,
        "daily.latest.json",
        backup_id="daily-current",
        objects={"cos": protected_cos, "onedrive": protected_onedrive},
    )

    listings = _empty_listings()
    listings[f"{COS}/hourly"] = [
        _cloud_item("hourly-old/database.dump.gpg", NOW - timedelta(days=8)),
        _cloud_item("hourly-fresh/database.dump.gpg", NOW - timedelta(days=6)),
    ]
    listings[f"{COS}/daily"] = [
        _cloud_item("daily-old/database.dump.gpg", NOW - timedelta(days=181)),
        _cloud_item(protected_cos_rel, NOW - timedelta(days=300)),
        _cloud_item(f"{protected_cos_rel}.sha256", NOW - timedelta(days=300), 64),
    ]
    listings[f"{ONEDRIVE}/daily"] = [
        _cloud_item("daily-old/database.dump.gpg", NOW - timedelta(days=181)),
        _cloud_item(protected_cos_rel, NOW - timedelta(days=300)),
    ]
    monthly_periods = [f"{year:04d}{month:02d}" for year in (2025, 2026) for month in range(1, 13)]
    monthly_periods = monthly_periods[8:21]  # 202509 through 202609, exactly 13 periods.
    for destination in (COS, ONEDRIVE):
        listings[f"{destination}/monthly"] = [
            item
            for period in monthly_periods
            for item in _monthly_backup_items(
                period,
                datetime(int(period[:4]), int(period[4:]), 15, tzinfo=UTC),
            )
        ]

    fake = FakeRclone(listings)
    manifest = tmp_path / "retention-plan.json"
    payload = backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )

    assert payload["status"] == "GREEN"
    candidate_targets = {item.get("path", item.get("object")) for item in payload["candidates"]}
    assert str(old_hourly) in candidate_targets
    assert str(old_daily) in candidate_targets
    assert str(fresh_hourly) not in candidate_targets
    assert str(status_hourly) not in candidate_targets
    assert f"{COS}/hourly/hourly-old/database.dump.gpg" in candidate_targets
    assert f"{COS}/hourly/hourly-fresh/database.dump.gpg" not in candidate_targets
    assert f"{COS}/daily/daily-old/database.dump.gpg" in candidate_targets
    assert f"{ONEDRIVE}/daily/daily-old/database.dump.gpg" in candidate_targets
    assert protected_cos not in candidate_targets
    assert f"{protected_cos}.sha256" not in candidate_targets
    assert protected_onedrive not in candidate_targets
    assert (
        f"{COS}/monthly/monthly-20250901-id/costflow-daily-202509-database.dump.gpg"
    ) in candidate_targets
    assert (
        f"{ONEDRIVE}/monthly/monthly-20250901-id/costflow-daily-202509-database.dump.gpg"
    ) in candidate_targets
    assert (
        f"{COS}/monthly/monthly-20251001-id/costflow-daily-202510-database.dump.gpg"
    ) not in candidate_targets
    assert payload["approval_required"] is True
    assert payload["apply_allowed"] is True
    assert all(len(item["sha256"]) == 64 for item in payload["candidates"])
    assert manifest.exists()
    assert not any("deletefile" in command for command in fake.commands)
    assert sum("lsjson" in command and "--recursive" in command for command in fake.commands) == 5


def test_incomplete_or_unknown_monthly_group_is_preserved_and_does_not_evict_complete_month(
    tmp_path: Path,
) -> None:
    root, config = _workspace(tmp_path)
    listings = _empty_listings()
    complete_periods = [
        "202509",
        "202510",
        "202511",
        "202512",
        "202601",
        "202602",
        "202603",
        "202604",
        "202605",
        "202606",
        "202607",
        "202608",
    ]
    listings[f"{COS}/monthly"] = [
        item
        for period in complete_periods
        for item in _monthly_backup_items(
            period,
            datetime(int(period[:4]), int(period[4:]), 15, tzinfo=UTC),
        )
    ]
    interrupted = _monthly_backup_items("202609", NOW, suffix="interrupted")
    interrupted.append(_cloud_item("monthly-20260901-interrupted/unexpected-object.txt", NOW))
    listings[f"{COS}/monthly"].extend(interrupted)

    payload = backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=tmp_path / "retention-plan.json",
        now=NOW,
        run=FakeRclone(listings),
    )

    monthly_candidates = [
        item
        for item in payload["candidates"]
        if item.get("kind") == "cloud" and item.get("tier") == "monthly"
    ]
    assert monthly_candidates == []
    interrupted_preserved = [
        item
        for item in payload["preserved"]
        if item.get("monthly_backup_id") == "monthly-20260901-interrupted"
    ]
    assert len(interrupted_preserved) == 5
    assert {item["policy_reason"] for item in interrupted_preserved} == {
        "preserved_incomplete_or_unknown_monthly_backup"
    }
    oldest_complete = f"{COS}/monthly/monthly-20250901-id/costflow-daily-202509-database.dump.gpg"
    assert oldest_complete in {item.get("object") for item in payload["preserved"]}


def test_runtime_contains_no_broad_deletion_primitive() -> None:
    source = Path(backup_retention.__file__).read_text(encoding="utf-8")
    assert ".glob(" not in source
    assert "rmtree" not in source
    assert '"sync"' not in source
    assert '"purge"' not in source
    assert "deletefile" in source
    assert "path.unlink()" in source


def test_apply_hash_mismatch_performs_zero_deletions(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    old_file = root / "hourly" / "old.gpg"
    old_file.write_bytes(b"old")
    _set_age(old_file, timedelta(days=3))
    fake = FakeRclone(_empty_listings())
    manifest = tmp_path / "retention-plan.json"
    payload = backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )
    assert payload["candidates"]
    unlinked: list[Path] = []
    result = _apply(
        manifest=manifest,
        digest="0" * 64,
        result=tmp_path / "result.json",
        root=root,
        config=config,
        fake=fake,
        unlinked=unlinked,
    )
    assert result["status"] == "RED"
    assert result["preflight_complete"] is False
    assert unlinked == []
    assert fake.deleted == []
    assert result["summary"]["attempted"] == 0


@pytest.mark.parametrize("escape_kind", ["local", "cloud"])
def test_apply_rejects_path_and_remote_escape_before_deletion(
    tmp_path: Path, escape_kind: str
) -> None:
    root, config = _workspace(tmp_path)
    old_file = root / "hourly" / "old.gpg"
    old_file.write_bytes(b"old")
    _set_age(old_file, timedelta(days=3))
    listings = _empty_listings()
    listings[f"{COS}/hourly"] = [
        _cloud_item("hourly-old/database.dump.gpg", NOW - timedelta(days=8))
    ]
    fake = FakeRclone(listings)
    source_manifest = tmp_path / "source.json"
    payload = backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=source_manifest,
        now=NOW,
        run=fake,
    )
    malicious = copy.deepcopy(payload)
    if escape_kind == "local":
        candidate = next(item for item in malicious["candidates"] if item["kind"] == "local")
        candidate["path"] = str(tmp_path / "outside.gpg")
    else:
        candidate = next(item for item in malicious["candidates"] if item["kind"] == "cloud")
        candidate["relative_path"] = "../victim.gpg"
        candidate["object"] = f"{COS}/hourly/../victim.gpg"
    manifest = tmp_path / f"malicious-{escape_kind}.json"
    digest = _write_manifest(manifest, malicious)
    unlinked: list[Path] = []
    fake.deleted.clear()

    result = _apply(
        manifest=manifest,
        digest=digest,
        result=tmp_path / f"result-{escape_kind}.json",
        root=root,
        config=config,
        fake=fake,
        unlinked=unlinked,
    )
    assert result["status"] == "RED"
    assert result["preflight_complete"] is False
    assert unlinked == []
    assert fake.deleted == []


def test_apply_rejects_identity_drift_before_any_deletion(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    old_file = root / "hourly" / "old.gpg"
    old_file.write_bytes(b"old")
    _set_age(old_file, timedelta(days=3))
    fake = FakeRclone(_empty_listings())
    manifest = tmp_path / "plan.json"
    backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    old_file.write_bytes(b"drifted")
    unlinked: list[Path] = []

    result = _apply(
        manifest=manifest,
        digest=digest,
        result=tmp_path / "result.json",
        root=root,
        config=config,
        fake=fake,
        unlinked=unlinked,
    )
    assert result["status"] == "RED"
    assert result["preflight_complete"] is False
    assert unlinked == []
    assert fake.deleted == []


def test_apply_rejects_cloud_sha256_drift_before_any_deletion(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    relative = "hourly-old/database.dump.gpg"
    exact_object = f"{COS}/hourly/{relative}"
    listings = _empty_listings()
    listings[f"{COS}/hourly"] = [_cloud_item(relative, NOW - timedelta(days=8))]
    fake = FakeRclone(listings)
    manifest = tmp_path / "plan.json"
    backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    fake.hash_overrides[exact_object] = "f" * 64

    result = _apply(
        manifest=manifest,
        digest=digest,
        result=tmp_path / "result.json",
        root=root,
        config=config,
        fake=fake,
        unlinked=[],
    )

    assert result["status"] == "RED"
    assert result["preflight_complete"] is False
    assert fake.deleted == []


def test_apply_uses_only_exact_unlink_and_rclone_deletefile(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    old_file = root / "hourly" / "old.gpg"
    old_file.write_bytes(b"old")
    _set_age(old_file, timedelta(days=3))
    cloud_relative = "hourly-old/database.dump.gpg"
    listings = _empty_listings()
    listings[f"{COS}/hourly"] = [_cloud_item(cloud_relative, NOW - timedelta(days=8), size=321)]
    fake = FakeRclone(listings)
    manifest = tmp_path / "plan.json"
    payload = backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )
    assert len(payload["candidates"]) == 2
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    unlinked: list[Path] = []
    fake.commands.clear()

    result = _apply(
        manifest=manifest,
        digest=digest,
        result=tmp_path / "result.json",
        root=root,
        config=config,
        fake=fake,
        unlinked=unlinked,
    )
    exact_cloud_object = f"{COS}/hourly/{cloud_relative}"
    assert result["status"] == "GREEN"
    assert result["preflight_complete"] is True
    assert unlinked == [old_file]
    assert fake.deleted == [exact_cloud_object]
    delete_commands = [command for command in fake.commands if "deletefile" in command]
    assert delete_commands == [
        ["rclone", "--config", str(config), "deletefile", exact_cloud_object]
    ]
    assert all("sync" not in command and "purge" not in command for command in fake.commands)


def test_partial_cloud_failure_is_immutable_red_result(tmp_path: Path) -> None:
    root, config = _workspace(tmp_path)
    relative = "hourly-old/database.dump.gpg"
    listings = _empty_listings()
    listings[f"{COS}/hourly"] = [_cloud_item(relative, NOW - timedelta(days=8))]
    fake = FakeRclone(listings)
    manifest = tmp_path / "plan.json"
    backup_retention.create_plan(
        backup_root=root,
        rclone_config=config,
        cos_remote=COS,
        onedrive_remote=ONEDRIVE,
        manifest_out=manifest,
        now=NOW,
        run=fake,
    )
    digest = hashlib.sha256(manifest.read_bytes()).hexdigest()
    exact_object = f"{COS}/hourly/{relative}"
    fake.delete_failures.add(exact_object)
    result_path = tmp_path / "result.json"

    result = _apply(
        manifest=manifest,
        digest=digest,
        result=result_path,
        root=root,
        config=config,
        fake=fake,
        unlinked=[],
    )
    assert result["status"] == "RED"
    assert result["summary"] == {"attempted": 1, "deleted": 0, "failed": 1}
    assert result_path.exists()
    deleted_before_retry = list(fake.deleted)
    with pytest.raises(FileExistsError):
        _apply(
            manifest=manifest,
            digest=digest,
            result=result_path,
            root=root,
            config=config,
            fake=fake,
            unlinked=[],
        )
    assert fake.deleted == deleted_before_retry
