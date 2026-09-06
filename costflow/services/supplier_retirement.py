"""Plan the one-time roster merge without changing existing supplier choices."""

import hashlib
import json
from copy import deepcopy

from costflow.services.supplier_identity import supplier_resolver, supplier_spelling_key
from costflow.services.supplier_scope_codes import parse_supplier_codes


def retired_code_defaults(workers, suppliers, dictionary):
    """Identify the old unique-name fallback solely for migration of saved rows."""
    names = {}
    for supplier in suppliers:
        if not supplier.get("is_deleted"):
            name = str(supplier.get("vendor_name") or "").strip()
            names.setdefault(name.casefold(), []).append(name)
    candidates = {}
    for worker in workers:
        if worker.get("is_deleted"):
            continue
        raw = worker.get("raw_json") or {}
        if isinstance(raw, str):
            raw = json.loads(raw)
        name = str(raw.get("recognized_name") or worker.get("worker_name") or "").strip().casefold()
        code = str(worker.get("scope_cost_code") or "").strip()
        entry = dictionary.get(code)
        if entry is not None and str(entry.description or "").strip():
            code = entry.code
        if len(names.get(name, ())) == 1 and code:
            candidates.setdefault(name, set()).add(code)
    return {name: next(iter(codes)) for name, codes in candidates.items() if len(codes) == 1}


def plan_supplier_retirement(workers, suppliers, dictionary):
    masters = {str(row["vendor_id"]): deepcopy(row) for row in suppliers if not row.get("is_deleted")}
    resolver = supplier_resolver(list(masters.values()))
    changed, links, issues = {}, {}, []
    new_by_name = {}
    for worker in sorted(workers, key=lambda row: str(row["id"])):
        if worker.get("is_deleted"):
            continue
        raw = worker.get("raw_json") or {}
        if isinstance(raw, str):
            raw = json.loads(raw)
        name = str(worker.get("worker_name") or "").strip()
        if not name:
            raise ValueError("roster retirement requires a nonempty worker name")
        preferred = str(raw.get("recognized_name") or "").strip() or name
        match = resolver.resolve(preferred)
        key = supplier_spelling_key(name)
        identity = str(match.vendor_id or "") if match.state == "confirmed" else ""
        if not identity:
            identity = new_by_name.get(key, "")
        if not identity:
            identity = "supplier-retired-" + hashlib.sha256(key.encode()).hexdigest()[:32]
            new_by_name[key] = identity
            masters[identity] = {"vendor_id": identity, "vendor_name": name, "vendor_number": "",
                "scope_of_work": "", "scope_cost_codes": "", "scope_codes_manual": False,
                "is_supplemental": True, "recognition_aliases": [], "retirement_notes": []}
        target = masters[identity]
        links[str(worker["id"])] = identity
        note = {"worker_id": str(worker["id"]), "worker_name": name,
                "labor_trade": str(worker.get("labor_trade") or "").strip(),
                "cost_code": str(worker.get("scope_cost_code") or "").strip(), "conflicts": []}
        if match.state == "ambiguous":
            note["conflicts"].append("ambiguous_supplier")
        scope = str(target.get("scope_of_work") or "").strip()
        if not scope:
            target["scope_of_work"] = note["labor_trade"]
        elif note["labor_trade"] and note["labor_trade"] not in scope.split("; "):
            if identity in new_by_name.values():
                target["scope_of_work"] = scope + "; " + note["labor_trade"]
            else:
                note["conflicts"].append("scope_of_work")
        try:
            codes = "; ".join(parse_supplier_codes(note["cost_code"], dictionary)) if note["cost_code"] else ""
        except ValueError:
            codes = ""
            note["conflicts"].append("unknown_cost_code")
        existing = str(target.get("scope_cost_codes") or "").strip()
        if codes and not existing and not target.get("scope_codes_manual"):
            target["scope_cost_codes"] = codes
            target["scope_codes_manual"] = True
        elif codes and identity in new_by_name.values():
            target["scope_cost_codes"] = "; ".join(dict.fromkeys((*existing.split("; "), *codes.split("; "))))
        elif codes and not set(codes.split("; ")).issubset(existing.split("; ")):
            note["conflicts"].append("scope_cost_codes")
        target["recognition_aliases"] = list(dict.fromkeys([*(target.get("recognition_aliases") or []), name]))
        target["retirement_notes"] = [*(target.get("retirement_notes") or []), note]
        changed[identity] = target
        if note["conflicts"]:
            issues.append(note)
    return {"suppliers": list(changed.values()), "links": links, "issues": issues}
