"""Immutable binding for the migration-free SFH upsert backend release."""

from pathlib import Path

OPERATION = "sfh-31ce52ca"
SOURCE = (
    "31ce52caf8c26bb14610fad16bb835791046040f",
    "4216242e8c85278875bf47875cb24eddfa0f501a",
    "64c4267524b2750f3e0812761ac267a6a3213bebc37b2669daba3a3270f009bd",
)
IMAGE = "sha256:a1fe42f34d40dc7d35111af74196543afa7fb0928845011572a732aea58b3842"
RECOVERY_SOURCES = {
    "costflow-business-api": (
        "d942b0359136da9400f2731ca58b0403fd7bc042",
        "91fee1dc8058948dce69b061992972deb6b95918",
        "2b4e168e50786de74c7950db507125b38613abe82026602167a1695eba786400",
    ),
    "costflow-projection-job-executor": (
        "b8013725bd38bcd6d70767df4298245cd856e92f",
        "172a5ce9603c9b390ecd2d6906d63fe36613e90a",
        "2e92082661e93dde8ee1cdc3f36f6c2ff2d43da97e1a9614eb5d8956545cf903",
    ),
}
RECOVERY_IMAGES = {
    "costflow-business-api": "sha256:1a6f4fd7261a414f4023fff9db8c93b67989f094d8e944a7f6903a7bcbeb28d4",
    "costflow-projection-job-executor": "sha256:40d5c141ce4b9dffd750118b0247116f899c89a48431d89c2965b18017a75501",
}
ARCHIVE_HASHES = {
    "candidate": "984d61c69a3da7cb3bfea5076608757cc466cf066ae4774ff52cb9a5debac8e1",
    "costflow-business-api": "58c1f0fe5f6ef8c6e3d9fbaa3962489c25aa6b36bc635e9766b2ca3e22acb555",
    "costflow-projection-job-executor": "a2c8df1e0599fc383464febea7ac8fdbd8b6ef506124078c6a8f09b4ec9bcd60",
}
ARCHIVE_INPUTS = {
    "/home/ubuntu/costflow-2426-stage-20261111t0202-d17983cd/candidate.tar":
        "4b7f292a573b81d005f185870602cc3040bc9ed8a5423f82ede7d90dca089e93",
    "/home/ubuntu/costflow-2437-refresh-d942b035/candidate.tar.identity-archive.zst":
        "489fe4711b4dbe8146c58a05e4e7e030376bdd877f6dc0a83746f7ef5c256410",
    "/home/ubuntu/costflow-2437-worker-b8013725/candidate.tar.identity-archive.zst":
        "c88406a045c221247725b01a3addf52f8cdf9d92cfa8208961dc59d8342a6fc6",
}


def resident_recoveries(plan):
    return RECOVERY_IMAGES if plan.get("operation") == OPERATION else None


def validate_binding(plan):
    if (
        plan.get("migration_free") is not True
        or plan.get("candidate_image") != IMAGE
        or tuple(plan.get("source", ())) != SOURCE
        or plan.get("recovery_images") != RECOVERY_IMAGES
        or plan.get("recovery_sources") != {name: list(source) for name, source in RECOVERY_SOURCES.items()}
        or plan.get("artifact_sha256") != ARCHIVE_HASHES
        or set(plan["io"]["artifacts"]) != set(ARCHIVE_HASHES)
        or "recovery_image" in plan
        or "recovery_source" in plan
    ):
        raise RuntimeError("SFH candidate or per-role recovery binding mismatch")


def verify_recovery_archives(stable_file):
    for name, expected_sha in ARCHIVE_INPUTS.items():
        if stable_file(Path(name))[0] != expected_sha:
            raise RuntimeError("SFH recovery archive input changed")
