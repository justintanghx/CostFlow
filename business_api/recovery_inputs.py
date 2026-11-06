"""Durable repair identities, separate from publication/OCC progress.

Only explicit input commit paths call advance_input_revision, under their
existing transaction fence. Missing/zero revisions are a fixed, unproven
migration generation: they allow one repair, never certify a financial seal.
"""

from __future__ import annotations

from .change_events import canonical_content_hash
from .dependency_scopes import DependencyScope

# Bump for relevant calculation/repair logic changes not covered by the schema
# contracts below. Never use a build SHA, presentation version or job identity.
RECOVERY_RULES_VERSION = "costflow.projection-recovery.v2"


async def advance_input_revision(cur, scope: DependencyScope):
    """Record a real input submission in its caller's existing transaction.

    Include the authoritative old/new/candidate closure, including read keys:
    some input edits have no immediate financial write project. Reusing a held
    fence must not skip a second real submission. SQL rollback and caller
    idempotency handle retries; there is deliberately no connection-side cache.
    """
    keys = ("global",) if scope.global_write else scope.keys
    if keys:
        await cur.execute("""insert into business_dependency_revisions
            (org_id,scope_key,revision,input_revision)
            select %s,key,0,1 from unnest(%s::text[]) key
            on conflict(org_id,scope_key) do update
              set input_revision=business_dependency_revisions.input_revision+1""",
            (scope.org_id, list(keys)))


async def capture_recovery_inputs(cur, *, org_id="local"):
    await cur.execute("select scope_key,input_revision from business_dependency_revisions "
                      "where org_id=%s and input_revision>0 order by scope_key", (org_id,))
    return tuple(sorted((row["scope_key"], int(row["input_revision"])) for row in await cur.fetchall()))


async def recovery_target(cur, *, org_id="local", project_id=None, input_versions=None):
    """Identify inputs for a fixed scope, not its changing repair work list."""
    from costflow.services.financial_ledger import RULE_VERSION
    from costflow.services.project_facts import (
        COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
        SCHEMA_VERSION,
    )

    from .cost_code_projection_jobs import COST_CODE_RULES_VERSION
    from .project_analysis_outputs import SCHEMA_VERSION as PROJECT_ANALYSIS_SCHEMA_VERSION
    from .project_publication_inputs import _FINANCIAL_SCOPE_RULES, _SCOPE_RULES
    from .vendor_supplier_jobs import VENDOR_RECOGNITION_SCHEMA_VERSION

    if input_versions is not None:
        keys = {"global", f"project:{project_id}", f"comparison:{project_id}"}
        versions = sorted((key, value) for key, value in input_versions
                          if value > 0 and (project_id is None or key in keys))
    elif project_id is None:
        await cur.execute("select scope_key,input_revision from business_dependency_revisions "
                          "where org_id=%s and input_revision>0 order by scope_key", (org_id,))
    else:
        keys = ["global", f"project:{project_id}", f"comparison:{project_id}"]
        await cur.execute("select scope_key,input_revision from business_dependency_revisions "
                          "where org_id=%s and input_revision>0 and scope_key=any(%s::text[]) "
                          "order by scope_key", (org_id, keys))
    if input_versions is None:
        versions = sorted((row["scope_key"], int(row["input_revision"])) for row in await cur.fetchall())
    return canonical_content_hash({
        "org_id": org_id, "scope": {"project_id": project_id},
        "initial_generation": "legacy-unknown.v1", "input_revisions": versions,
        "rules": [RECOVERY_RULES_VERSION, SCHEMA_VERSION, PROJECT_ANALYSIS_SCHEMA_VERSION,
                  COST_CODE_FINANCIAL_FACT_SCHEMA_VERSION,
                  RULE_VERSION, COST_CODE_RULES_VERSION, VENDOR_RECOGNITION_SCHEMA_VERSION,
                  _FINANCIAL_SCOPE_RULES, _SCOPE_RULES],
    })
