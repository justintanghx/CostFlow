"""READ-ONLY diagnostic: prove & attribute the 已发生 (incurred) drift between the
canonical CostSummaryPresenter bucket and the per-code 费用类别 / 科目 footer.

It NEVER touches the live DB: it copies the .db (+ -wal + -shm) to a temp dir and
opens the COPY. It boots NO Qt MainWindow — it calls the pure service/presenter
functions exactly as the app does (loader + recognition hydrate + split-cache
hydrate + contract match + CostSummaryPresenter + build_rows/build_footer_row).

Usage:
    python scripts/diag_view_consistency.py [DB_PATH] [--project S0042]

DB_PATH defaults to %APPDATA%\\CostFlow\\costflow.db. If omitted, BOTH the APPDATA
copy and the repo data\\costflow.db are probed and the one containing 560 Madrone
(budget ~= 732,302.86) is used as primary; both are reported.

Output is plain stdout (re-runnable by the owner).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from collections import defaultdict


# Ensure the repo root (parent of this scripts/ dir) is importable when run directly.
_REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _REPO_ROOT not in sys.path:
    sys.path.insert(0, _REPO_ROOT)

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# Windows consoles default to cp1252 → Chinese labels mojibake. Force UTF-8.
try:
    sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
except Exception:
    pass

ORG_ID = "local"
TOL = 0.01


# ---------------------------------------------------------------------------
# DB copy (read-only safety)
# ---------------------------------------------------------------------------
def _copy_db_readonly(src_path: str) -> str | None:
    """Copy src .db + -wal + -shm into a temp dir; return the copied .db path."""
    if not os.path.isfile(src_path):
        return None
    tmpdir = tempfile.mkdtemp(prefix="costflow_diag_")
    base = os.path.basename(src_path)
    dst = os.path.join(tmpdir, base)
    for suffix in ("", "-wal", "-shm"):
        s = src_path + suffix
        if os.path.isfile(s):
            shutil.copy2(s, dst + suffix)
    return dst


def _candidate_db_paths() -> list[str]:
    appdata = os.environ.get("APPDATA", "")
    out = []
    if appdata:
        out.append(os.path.join(appdata, "CostFlow", "costflow.db"))
    out.append(os.path.join(_REPO_ROOT, "data", "costflow.db"))
    # de-dup preserving order
    seen = set()
    uniq = []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq


# ---------------------------------------------------------------------------
# Faithful headless load (mirrors the app; no MainWindow)
# ---------------------------------------------------------------------------
class LoadedDB:
    """Holds everything a faithful view build needs for one DB copy."""

    def __init__(self, db_path: str):
        from costflow.cost_code import load_cost_codes_from_db
        from costflow.db import Database
        from costflow.loader import hydrate_recognition_from_db, load_flow_transactions
        from costflow.master_data_sync import load_projects_from_db, load_vendors_from_db
        from costflow.project_map import ProjectResolver
        from costflow.services.split_cache import SplitCacheService
        from costflow.split_engine import SplitEngine

        self.db = Database(db_path)
        self.path = db_path

        load_res = load_flow_transactions(self.db)
        self.records = load_res.records
        hydrate_recognition_from_db(self.db, self.records)

        self.cost_codes = load_cost_codes_from_db(self.db, ORG_ID)
        self.projects = load_projects_from_db(self.db, ORG_ID)
        self.vendors = load_vendors_from_db(self.db, ORG_ID)
        self.project_resolver = ProjectResolver(self.projects)

        self.engine = SplitEngine(self.projects, self.cost_codes)
        self.hydrated = SplitCacheService(self.db).try_hydrate(self.engine, self.records)

        # Contract match context (global). For S0042 ledger may be empty.
        self.contracts_by_row = self._build_contracts_by_row()

    # -- contract match: mirror main_window._v2_compute_contract_match -------
    def _build_contracts_by_row(self) -> dict:
        from costflow.db import ContractLedgerDAO, ContractRowOverrideDAO
        from costflow.services.contract_matching import (
            LeafKey,
            LedgerContract,
            match_contracts,
        )

        rec_by_id = {r.record_id: r for r in self.records}

        def _canon_project(tok) -> str:
            raw = str(tok or "").strip()
            if not raw:
                return raw
            try:
                res = self.project_resolver.resolve_token(raw)
                return res.project_name or raw
            except Exception:
                return raw

        leaves: list = []
        for sr in (self.engine.all_rows or {}).values():
            if getattr(sr, "level", None) not in (0, 3):
                continue
            if getattr(sr, "is_off_process", False):
                continue
            rec = rec_by_id.get(getattr(sr, "record_id", None))
            derived = (getattr(rec, "derived", None) or {}) if rec is not None else {}
            vendor = str(
                derived.get("recognized_vendor_name")
                or (rec.get("payee") if rec is not None else "")
                or ""
            )
            detail = (
                " ".join(str(rec.get(k) or "") for k in ("desc_details", "desc_reason"))
                if rec is not None
                else ""
            )
            leaves.append(
                LeafKey(
                    row_id=sr.row_id,
                    code=(
                        getattr(sr, "recognized_cost_code", "")
                        or getattr(sr, "cost_code", "")
                        or ""
                    ),
                    project=str(getattr(sr, "recognized_project_name", "") or ""),
                    vendor=vendor,
                    amount=float(getattr(sr, "split_amount", 0.0) or 0.0),
                    detail=detail,
                )
            )
        contracts: list = []
        for c, lines in ContractLedgerDAO(self.db).list_with_lines(ORG_ID):
            contracts.append(
                LedgerContract(
                    contract_id=str(c["id"]),
                    name=str(c["contract_name"] or ""),
                    vendor=str(c["vendor_name"] or ""),
                    project=_canon_project(c["project_id"]),
                    amount=float(c["contract_amount"] or 0.0),
                    signed_date=str(c["signed_date"] or ""),
                    contract_method=str(
                        (c["contracting_method"] if "contracting_method" in c.keys() else "")
                        or ""
                    ),
                    lines=[
                        (str(ln["scope_cost_code"] or ""), float(ln["split_amount"] or 0.0))
                        for ln in lines
                    ],
                )
            )
        overrides = ContractRowOverrideDAO(self.db).all_overrides(ORG_ID)
        result = match_contracts(leaves, contracts, overrides)
        return dict(result.contracts_by_row)

    # -- project budgets: mirror analysis._v2_load_project_budgets_by_code ---
    def project_budgets_by_code(self, project_ids) -> dict:
        import json

        from costflow.db import ProjectBudgetVersionDAO
        from costflow.services.cost_code_utils import normalise_cost_code
        from costflow.services.project_budget_workbook import field_index_map

        out: dict = defaultdict(list)

        def _cell(values, f2i, r, field):
            i = f2i.get(field)
            if i is None or not (0 <= r < len(values)):
                return ""
            row = values[r]
            return row[i] if 0 <= i < len(row) else ""

        idx = self.cost_codes
        dao = ProjectBudgetVersionDAO(self.db)
        for pid in project_ids or []:
            ver = dao.current_for_project(ORG_ID, str(pid))
            if ver is None or int(ver["is_deleted"] or 0):
                continue
            try:
                grid = json.loads(ver["snapshot_json"] or "{}")
                recognized = json.loads(ver["recognized_json"] or "{}")
                label_map = json.loads(ver["column_label_map_json"] or "{}")
            except (ValueError, TypeError):
                continue
            values = (grid or {}).get("values") or []
            f2i = field_index_map(label_map)
            summary_manual = False
            summary_idx = -1
            try:
                summary_manual = bool(ver["summary_row_manual"])
                summary_idx = int(ver["summary_row_index"])
            except (KeyError, IndexError, TypeError, ValueError):
                pass
            cur_bare = None
            cur_rolled = False
            cur_explicit = ""
            for r_str, rec in sorted(
                (recognized or {}).items(),
                key=lambda kv: int(kv[0]) if str(kv[0]).lstrip("-").isdigit() else 0,
            ):
                try:
                    r = int(r_str)
                except (ValueError, TypeError):
                    continue
                if summary_manual and 0 <= summary_idx < r:
                    continue
                combined = str((rec or {}).get("cost_code") or "")
                if not combined:
                    continue
                bare = combined
                if idx is not None:
                    ent = idx.get(combined)
                    bare = ent.code if ent is not None else combined
                raw_cc = str(_cell(values, f2i, r, "cost_code") or "").strip()
                if raw_cc:
                    ex_tok = raw_cc.split()[0] if raw_cc.split() else ""
                    ex = normalise_cost_code(ex_tok)
                    cur_bare = bare
                    cur_rolled = bool(ex) and ex != bare
                    cur_explicit = ex
                    is_rolled = cur_rolled
                    row_explicit = ex
                else:
                    is_rolled = cur_rolled if cur_bare == bare else False
                    row_explicit = cur_explicit if cur_bare == bare else ""
                out[bare].append(
                    {
                        "item": str(_cell(values, f2i, r, "item") or ""),
                        "description": str(_cell(values, f2i, r, "description") or ""),
                        "quantity": _cell(values, f2i, r, "quantity"),
                        "unit": str(_cell(values, f2i, r, "unit") or ""),
                        "unit_price": _cell(values, f2i, r, "unit_price"),
                        "budget": _cell(values, f2i, r, "budget"),
                        "remark": str(_cell(values, f2i, r, "remark") or ""),
                        "project_id": str(pid),
                        "is_breakdown": not bool(raw_cc),
                        "is_rolled": is_rolled,
                        "explicit": row_explicit,
                    }
                )
        return dict(out)

    # -- budget grand total: mirror analysis._v2_budget_grand_total ----------
    def budget_grand_total(self, project_ids) -> float:
        from costflow.db import ProjectBudgetVersionDAO

        dao = ProjectBudgetVersionDAO(self.db)
        total = 0.0
        for pid in project_ids or []:
            ver = dao.current_for_project(ORG_ID, str(pid))
            if ver is None:
                continue
            try:
                total += float(ver["budget_amount"] or 0.0)
            except (TypeError, ValueError, KeyError):
                pass
        return round(total, 2)


# ---------------------------------------------------------------------------
# Per-project scoping (in-dynamic leaves recognized to the project)
# ---------------------------------------------------------------------------
def _scoped_flat_for_project(ld: LoadedDB, project_id: str):
    """Return (flat, leaf_info) where flat is the list of (record, split_row) that
    the app would show for a single selected project: in-dynamic leaves recognized
    to project_id. leaf_info maps row_id -> dict for attribution.

    Mirrors CostSummaryPresenter's canonical bucket filter:
      - leaf (level 0/3, not a parent), confirmed project state, recognized to pid,
      - effective_in_dynamic(flow type, status, override) is True.
    """
    from costflow.dynamic_cost import effective_in_dynamic
    from costflow.services.project_views import CONFIRMED_PROJECT_STATES

    rec_by_id = {r.record_id: r for r in ld.records}
    flat = []
    leaf_info: dict[str, dict] = {}
    for rec in ld.records:
        rows = ld.engine.rows_by_record.get(rec.record_id) or []
        parent_ids = {sr.parent_row_id for sr in rows if sr.parent_row_id}
        for sr in rows:
            if sr.level not in (0, 3):
                continue
            if sr.row_id in parent_ids:
                continue
            rpid = str(getattr(sr, "recognized_project_id", "") or "")
            rstate = str(getattr(sr, "recognized_project_state", "") or "")
            if rpid != str(project_id):
                continue
            if rstate not in CONFIRMED_PROJECT_STATES:
                continue
            flow = rec_by_id.get(rec.record_id)
            override = (getattr(flow, "derived", {}) or {}).get("include_in_dynamic")
            ft = flow.get("flow_type") if flow else ""
            st = flow.get("status") if flow else ""
            if not effective_in_dynamic(ft, st, override):
                continue
            flat.append((rec, sr))
            leaf_info[sr.row_id] = {
                "row_id": sr.row_id,
                "record_id": rec.record_id,
                "recognized_cost_code": str(getattr(sr, "recognized_cost_code", "") or ""),
                "cost_code": str(getattr(sr, "cost_code", "") or ""),
                "recognized_project_id": rpid,
                "recognized_project_state": rstate,
                "split_amount": float(getattr(sr, "split_amount", 0.0) or 0.0),
            }
    return flat, leaf_info


def _records_for_flat(flat):
    """Distinct records present in flat, preserving order."""
    seen = set()
    out = []
    for rec, _sr in flat:
        if rec.record_id not in seen:
            seen.add(rec.record_id)
            out.append(rec)
    return out


# ---------------------------------------------------------------------------
# Footer builders (mirror tests/test_footer_fee_category.py usage)
# ---------------------------------------------------------------------------
def _build_footer(ld: LoadedDB, flat, view_mode, pbc, budget_grand_total):
    from costflow.views.grid_columns import ViewMode, visible_columns
    from costflow.views.presenter import build_footer_row, build_rows

    records = _records_for_flat(flat)
    hide = {sr.row_id for rec in records for sr in (ld.engine.rows_by_record.get(rec.record_id) or [])}
    keep = {sr.row_id for _r, sr in flat}
    hide_split_row_ids = hide - keep  # hide every split row not in our scoped leaf set

    rows = build_rows(
        records,
        ld.engine,
        ld.cost_codes,
        view_mode=view_mode,
        contracts_by_row=ld.contracts_by_row,
        project_resolver=ld.project_resolver,
        project_budgets_by_code=pbc,
        hide_split_row_ids=hide_split_row_ids,
    )
    footer = build_footer_row(
        rows,
        visible_columns(view_mode),
        view_mode,
        budget_grand_total=budget_grand_total,
    )
    return rows, footer


def _amt(cell) -> float:
    if cell in (None, ""):
        return 0.0
    return float(str(cell).replace(",", ""))


# ---------------------------------------------------------------------------
# Canonical incurred per project (CostSummaryPresenter)
# ---------------------------------------------------------------------------
def _canonical_by_project(ld: LoadedDB) -> dict:
    """project_id -> {incurred, budget, name}."""
    from costflow.services.project_views import CostSummaryPresenter

    view = CostSummaryPresenter(ld.db).build_view(include_unconfirmed=False)
    out = {}
    for row in view.rows:
        v = row.values
        pid = str(v.get("summary_project_id") or "")
        if not pid:
            continue
        out[pid] = {
            "incurred": _amt(v.get("summary_incurred_cost")),
            "budget": _amt(v.get("summary_budget_amount")),
            "name": str(v.get("summary_project_name") or ""),
        }
    return out


# ---------------------------------------------------------------------------
# Attribution of the gap for one project
# ---------------------------------------------------------------------------
def _attribute_gap(ld: LoadedDB, project_id: str, flat, leaf_info):
    """Find leaves in the canonical bucket but NOT summed by the fee_category path.

    fee_category iterates cost_codes.ordered and uses grouped.get(code). A leaf whose
    grouping code is NOT in cost_codes.ordered (an 'extra') is dropped. Also a code
    that lands in cost_codes.ordered but where the whole code-bucket nets to 0 (e.g.
    all amounts cancel) would still be summed, so the true 'dropped' set = extras.
    """
    from costflow import cost_rollup
    from costflow.views.presenter import _group_flat_by_cost_code

    grouped, _order = _group_flat_by_cost_code(flat, ld.cost_codes)
    ordered_set = {e.code for e in ld.cost_codes.ordered}
    NO_LABEL = "（未识别 Cost Code）"
    try:
        from costflow.views.presenter import _NO_COST_CODE_LABEL as NL

        NO_LABEL = NL
    except Exception:
        pass

    # canonical bucket = every scoped leaf; sum of split_amount
    canonical_sum = sum(info["split_amount"] for info in leaf_info.values())

    # dropped = leaves whose grouping key is an 'extra' (not in ordered) OR the
    # no-cost-code bucket — these codes are never iterated by the per-code path.
    # Per-code 'incurred' is the SAME function the footer uses (contract_incurred_amount),
    # so the dropped total equals the fee_category gap exactly even when contracts apply.
    dropped_by_code: dict = defaultdict(lambda: {"amount": 0.0, "rows": [], "reason": ""})
    for code, bucket in grouped.items():
        if code in ordered_set:
            continue  # this code IS iterated by fee_category / cost_code path
        scoped_bucket = [(rec, sr) for rec, sr in bucket if sr.row_id in leaf_info]
        if not scoped_bucket:
            continue
        d = dropped_by_code[code]
        d["amount"] = cost_rollup.contract_incurred_amount(scoped_bucket, ld.contracts_by_row)
        d["rows"] = [leaf_info[sr.row_id] for _rec, sr in scoped_bucket]
        if code == NO_LABEL:
            d["reason"] = "no recognized cost code (blank) — code not in dict, never iterated"
        else:
            d["reason"] = "recognized code NOT in cost-code dict (extra) — never iterated by per-code loop"
    dropped_total = sum(v["amount"] for v in dropped_by_code.values())
    return canonical_sum, dropped_total, dict(dropped_by_code)


# ---------------------------------------------------------------------------
# Main report
# ---------------------------------------------------------------------------
def _find_s0042(canonical: dict) -> str | None:
    # Prefer exact id S0042; else a project named like '560 Madrone'.
    if "S0042" in canonical:
        return "S0042"
    for pid, info in canonical.items():
        if "madrone" in info["name"].lower() and "560" in info["name"]:
            return pid
    return None


def diagnose_db(src_path: str, only_project: str | None) -> dict | None:
    print("=" * 78)
    print(f"DB SOURCE: {src_path}")
    copy = _copy_db_readonly(src_path)
    if copy is None:
        print("  (file not found — skipped)")
        return None
    print(f"DB COPY  : {copy}")

    ld = LoadedDB(copy)
    print(f"  records loaded        : {len(ld.records)}")
    print(f"  split rows hydrated   : {ld.hydrated}")
    print(f"  cost-code dict entries: {len(list(ld.cost_codes.ordered))}")
    print(f"  projects (master)     : {len(list(getattr(ld.projects, 'all', [])))}")
    if ld.hydrated == 0:
        print("  !! WARNING: 0 split rows hydrated — wrong DB/org; numbers below will be empty.")

    canonical = _canonical_by_project(ld)
    s0042 = _find_s0042(canonical)
    has_madrone = s0042 is not None and abs(canonical[s0042]["budget"] - 732302.86) < 1.0

    summary = {
        "path": src_path,
        "s0042": s0042,
        "has_madrone_budget": has_madrone,
        "canonical": canonical,
        "ld": ld,
    }
    if s0042:
        info = canonical[s0042]
        print(
            f"  found project {s0042} '{info['name']}' "
            f"budget={info['budget']:,.2f} canonical_incurred={info['incurred']:,.2f}"
        )
    else:
        print("  560 Madrone / S0042 NOT found in this DB.")
    return summary


def report_project(ld: LoadedDB, canonical: dict, pid: str):
    info = canonical.get(pid, {})
    name = info.get("name", "")
    canon_incurred = info.get("incurred", 0.0)

    flat, leaf_info = _scoped_flat_for_project(ld, pid)
    pbc = ld.project_budgets_by_code({pid})
    bgt = ld.budget_grand_total({pid})

    from costflow.views.grid_columns import ViewMode

    _cc_rows, cc_footer = _build_footer(ld, flat, ViewMode.COST_CODE, pbc, bgt)
    _fee_rows, fee_footer = _build_footer(ld, flat, ViewMode.FEE_CATEGORY, pbc, bgt)

    cc_incurred = _amt(cc_footer.cells.get("subject_incurred_dynamic_cost")) if cc_footer else 0.0
    fee_incurred = _amt(fee_footer.cells.get("fee_incurred_dynamic_cost")) if fee_footer else 0.0

    print()
    print("-" * 78)
    print(f"PROJECT {pid}  '{name}'")
    print(f"  budget grand total (Excel anchor) : {bgt:,.2f}")
    print(f"  scoped in-dynamic leaves          : {len(flat)}")
    print(f"  CANONICAL incurred (CostSummary)  : {canon_incurred:,.2f}")
    print(f"  COST_CODE footer incurred         : {cc_incurred:,.2f}")
    print(f"  FEE_CATEGORY footer incurred      : {fee_incurred:,.2f}")
    print(f"  gap canonical - cost_code         : {canon_incurred - cc_incurred:,.2f}")
    print(f"  gap canonical - fee_category      : {canon_incurred - fee_incurred:,.2f}")

    # Attribution
    canon_sum, dropped_total, dropped_by_code = _attribute_gap(ld, pid, flat, leaf_info)
    print()
    print(f"  ATTRIBUTION (canonical bucket Σ leaves = {canon_sum:,.2f})")
    print(f"  leaves DROPPED by per-code path (code not in dict) Σ = {dropped_total:,.2f}")
    if dropped_by_code:
        print(f"  {'recognized_code':<28}{'amount':>14}  reason")
        for code, d in sorted(dropped_by_code.items(), key=lambda kv: -kv[1]["amount"]):
            print(f"  {str(code):<28}{d['amount']:>14,.2f}  {d['reason']}")
        print()
        print("  per-leaf detail of dropped rows:")
        for code, d in sorted(dropped_by_code.items(), key=lambda kv: -kv[1]["amount"]):
            for r in d["rows"]:
                print(
                    f"    row_id={r['row_id']:<22} rec={r['record_id']:<8} "
                    f"code='{r['recognized_cost_code']}' raw_cc='{r['cost_code']}' "
                    f"amt={r['split_amount']:,.2f}"
                )
    else:
        print("  (no dropped leaves found — gap is NOT from code-not-in-dict)")

    # Residual: canonical_sum (Σ leaves) vs canonical CostSummary incurred — contract effect
    print()
    print(f"  NOTE: canonical CostSummary incurred = {canon_incurred:,.2f}; "
          f"Σ scoped leaf split_amount = {canon_sum:,.2f}; "
          f"diff (contract max() effect) = {canon_incurred - canon_sum:,.2f}")
    return {
        "pid": pid,
        "name": name,
        "canonical": canon_incurred,
        "cost_code": cc_incurred,
        "fee": fee_incurred,
    }


def scan_all(ld: LoadedDB, canonical: dict):
    print()
    print("=" * 78)
    print("ALL-PROJECTS SCAN  (canonical incurred vs cost_code footer vs fee_category footer)")
    from costflow.views.grid_columns import ViewMode

    offenders = []
    n_cc_mismatch = 0
    n_fee_mismatch = 0
    for pid in sorted(canonical):
        info = canonical[pid]
        canon = info["incurred"]
        flat, _leaf = _scoped_flat_for_project(ld, pid)
        if not flat and abs(canon) < TOL:
            continue
        pbc = ld.project_budgets_by_code({pid})
        bgt = ld.budget_grand_total({pid})
        try:
            _r, cc_footer = _build_footer(ld, flat, ViewMode.COST_CODE, pbc, bgt)
            _r2, fee_footer = _build_footer(ld, flat, ViewMode.FEE_CATEGORY, pbc, bgt)
        except Exception as e:  # pragma: no cover
            print(f"  {pid} build error: {e}")
            continue
        cc = _amt(cc_footer.cells.get("subject_incurred_dynamic_cost")) if cc_footer else 0.0
        fee = _amt(fee_footer.cells.get("fee_incurred_dynamic_cost")) if fee_footer else 0.0
        cc_gap = canon - cc
        fee_gap = canon - fee
        cc_bad = abs(cc_gap) > TOL
        fee_bad = abs(fee_gap) > TOL
        if cc_bad:
            n_cc_mismatch += 1
        if fee_bad:
            n_fee_mismatch += 1
        if cc_bad or fee_bad:
            offenders.append((pid, info["name"], canon, cc, fee, cc_gap, fee_gap,
                              max(abs(cc_gap), abs(fee_gap))))

    print(f"  projects with canonical != cost_code footer  : {n_cc_mismatch}")
    print(f"  projects with canonical != fee_category footer: {n_fee_mismatch}")
    print(f"  projects flagged (either)                     : {len(offenders)}")
    print()
    print(f"  {'pid':<8}{'name':<26}{'canonical':>14}{'cost_code':>14}"
          f"{'fee_cat':>14}{'cc_gap':>12}{'fee_gap':>12}")
    for row in sorted(offenders, key=lambda r: -r[7])[:10]:
        pid, name, canon, cc, fee, cc_gap, fee_gap, _m = row
        print(f"  {pid:<8}{name[:25]:<26}{canon:>14,.2f}{cc:>14,.2f}"
              f"{fee:>14,.2f}{cc_gap:>12,.2f}{fee_gap:>12,.2f}")


def main(argv):
    only_project = None
    paths = []
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--project":
            only_project = argv[i + 1] if i + 1 < len(argv) else None
            i += 2
            continue
        paths.append(a)
        i += 1

    if paths:
        candidates = paths
    else:
        candidates = _candidate_db_paths()

    loaded = []
    for p in candidates:
        s = diagnose_db(p, only_project)
        if s is not None:
            loaded.append(s)

    if not loaded:
        print("\nNo readable DB found. Pass a path: python scripts/diag_view_consistency.py <db>")
        return 1

    # pick primary = the one with 560 Madrone budget ~732,302.86, else first with s0042, else first
    primary = next((s for s in loaded if s["has_madrone_budget"]), None)
    if primary is None:
        primary = next((s for s in loaded if s["s0042"]), loaded[0])

    print()
    print("#" * 78)
    print(f"# PRIMARY DB: {primary['path']}")
    print("#" * 78)

    ld = primary["ld"]
    canonical = primary["canonical"]

    target = only_project or primary["s0042"]
    if target and target in canonical:
        report_project(ld, canonical, target)
    elif target:
        print(f"\nProject {target} not in canonical view of primary DB.")

    scan_all(ld, canonical)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
