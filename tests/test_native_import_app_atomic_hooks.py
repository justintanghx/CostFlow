"""Focused transaction-hook wiring tests without opening a database."""
import ast
import asyncio
from pathlib import Path
from types import SimpleNamespace as NS

import pytest


@pytest.mark.parametrize("invalid", ["", "claim", "pool", "identity", "final_identity", "wrong_claim", "expired_lease"])
def test_native_apply_binds_claim_and_finalization(invalid):
    tree = ast.parse((Path(__file__).parents[1] / "business_api/app.py").read_text(encoding="utf-8"))
    node = next(n for n in ast.walk(tree) if isinstance(n, ast.AsyncFunctionDef)
                and n.name == "apply_secure_file_import")
    events = []
    pool = object()
    user = NS(user_id="owner", org_id="org")

    class Store:
        _pool = pool if invalid != "pool" else object()

        async def require_active_claim_in_transaction(self, cur, **kwargs):
            assert cur == "cursor" and kwargs["claim_id"] == "claim"
            events.append("claim")
            assert kwargs["require_live"] is (events.count("claim") == 1)
            if invalid in {"wrong_claim", "expired_lease"}:
                raise PermissionError("claim or lease is no longer valid")

        async def mark_succeeded_in_transaction(self, cur, **kwargs):
            assert cur == "cursor" and kwargs["result"] == {"ok": True}
            events.append("success")

    async def authorize():
        events.append("authorize")
        if invalid == "identity" or (invalid == "final_identity" and events.count("authorize") == 2):
            raise PermissionError("current identity changed")
        return user

    async def permission(*args, **kwargs):
        assert kwargs["action"] == "import_contract_ledger"
        events.append("permission")

    async def apply(repository, parsed, **kwargs):
        assert kwargs["actor_session_id"] == "current-session"
        await kwargs["validate_in_transaction"]("cursor")
        events.append("writes")
        result = {"ok": True}
        await kwargs["finalize_in_transaction"]("cursor", result)
        return result

    state = NS(repository=NS(_dsn="test", _pool=pool), import_lifecycle_store=Store(),
               impact_graph=NS(resolve=lambda *args: NS(operation="import")))
    scope = dict(Any=object, UserContext=object, BusinessRepository=object,
                 ImpactGraph=object, app=NS(state=state), ORG_ID="org",
                 ImportAuthorizationError=PermissionError, PostgresImportLifecycleStore=Store,
                 ACTION_IMPORT_SOURCE_DATA="import", _require_business_permission=permission,
                 apply_business_file_import=apply)
    exec(compile(ast.Module(body=[node], type_ignores=[]), "app-hook", "exec"), scope)
    request = NS(org_id="org", operation_id="op", diagnostics_id="diag",
                 actor_session_id="old-session", base_revision=0)
    run = NS(request=request, user_id="owner", run_id="run",
             apply_claim_id="" if invalid == "claim" else "claim",
             confirmation_session_id="current-session", reauthorize=authorize)
    parsed = NS(source_kind="verified_lark_contract_capture", import_type="contract_ledger",
                entity_type="contract")
    call = scope["apply_secure_file_import"](parsed, run, "key", user=user)
    if invalid:
        with pytest.raises(PermissionError):
            asyncio.run(call)
        assert "success" not in events
        assert ("writes" in events) == (invalid == "final_identity")
        # This is hook propagation, not a real database rollback assertion.
    else:
        assert asyncio.run(call) == {"ok": True}
        assert events == ["authorize", "permission", "claim", "writes",
                          "authorize", "permission", "claim", "success"]
