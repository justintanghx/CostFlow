"""Preview supplier defaults against a complete, published project subject view."""

from collections import defaultdict

from .cost_code_utils import explicit_cost_code


def exact_proposed_code(text, options):
    value = str(text or "").strip()
    code = explicit_cost_code(value)
    matches = {option.value for option in options if option.value == code or option.label == value or option.value == value}
    if len(matches) != 1:
        raise ValueError("supplier_recode.invalid_code")
    return next(iter(matches))


def supplier_recode_groups(subject, suppliers):
    if (subject.scope.project_id != suppliers.scope.project_id or subject.scope.project_id == "__org__"
            or subject.projection_revision != suppliers.projection_revision or subject.has_more or suppliers.has_more):
        raise ValueError("supplier_recode.stale")
    masters = {str(row["values"].get("vendor_id") or ""): row["values"] for row in suppliers.rows
               if row.get("values", {}).get("vendor_id")}
    names = defaultdict(list)
    for master in masters.values():
        names[str(master.get("vendor_name") or "").strip().casefold()].append(master)
    groups = {}
    seen = set()
    for row in subject.rows:
        value = row.get("values") or {}
        if value.get("row_kind") != "detail":
            continue
        name = str(value.get("recognized_vendor_name") or value.get("vendor_name") or "").strip()
        master = masters.get(str(value.get("vendor_id") or ""))
        if master is None and len(names.get(name.casefold(), ())) == 1:
            master = names[name.casefold()][0]
        key = str((master or {}).get("vendor_id") or "name:" + name)
        group = groups.setdefault(key, {"supplier": name, "original": set(), "recognized": set(),
            "candidates": tuple(code.strip() for code in str((master or {}).get("vendor_scope_cost_codes") or "").split(";") if code.strip()),
            "targets": [], "off_process_count": 0, "uneditable_count": 0})
        if not value.get("is_off_process") and value.get("flow_cost_code"):
            group["original"].add(str(value["flow_cost_code"]))
        current = str(value.get("recognized_cost_code") or "")
        if current:
            group["recognized"].add(current)
        descriptor = (row.get("field_mutations") or {}).get("recognized_cost_code")
        if not descriptor or "recognized_cost_code" not in row.get("editable_fields", ()):
            group["uneditable_count"] += 1
            continue
        target = (descriptor["entity_type"], descriptor["entity_id"], descriptor["field_key"])
        if target in seen:
            continue
        seen.add(target)
        group["targets"].append((str(row["row_key"]), current))
        group["off_process_count"] += bool(value.get("is_off_process"))
    return sorted(groups.values(), key=lambda group: group["supplier"].casefold())
