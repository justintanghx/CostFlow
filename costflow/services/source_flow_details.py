"""Read original source transactions into conserved, source-bound flow details.

This adapter never loads split_rows or inferred prior allocations. A caller may
supply structured rows only after decoding a verified upstream detail schema.
"""

import hashlib
import json
import re
import unicodedata
from copy import deepcopy
from dataclasses import dataclass, replace
from decimal import ROUND_DOWN, ROUND_HALF_UP, Decimal, InvalidOperation
from typing import Any

from costflow.amount_classifier import BASIS_AVERAGE, classify_and_split, split_bound_work_times
from costflow.project_addresses import property_references, site_mentions
from costflow.project_map import (
    ProjectResolution,
    expanded_address_cores,
    is_project_placeholder,
    project_label_address,
    project_label_positions,
)
from costflow.services.budget_recognition import recognize_split_cost_code
from costflow.services.contract_source_allocation import (
    _CHANGE_AMOUNT_LABEL,
    FlowDetail,
    _declared_work_amounts,
    base_invoice_component,
    cent_shares,
    money_minor,
)
from costflow.services.cost_code_utils import (
    flow_dictionary_cost_code,
    original_expense_selection,
    source_cost_code_items,
    source_cost_code_labels,
    source_has_code,
)


@dataclass(frozen=True)
class SourceFlowResult:
    source_identity: tuple[str, str]
    total_minor: int | None
    details: tuple[FlowDetail, ...]
    reasons: tuple[str, ...]
    raw_source: dict[str, Any]
    raw_details: tuple[dict[str, Any], ...]
    diagnostics: tuple[str, ...] = ()

    @property
    def ready(self):
        return not self.reasons


def _positions(value):
    if isinstance(value, (list, tuple)):
        return list(value)
    if value is None or value == "":
        return []
    return str(value).split("|")


def _complete_entry_amounts(entries, total):
    """Preserve stated cents; explicit percentages refer to the transaction total."""
    missing = [row for row in entries if row.get("amount") in ("", None)]
    if not missing:
        return
    known = sum(money_minor(row["amount"]) for row in entries if row.get("amount") not in ("", None))
    rest = total - known
    sign = -1 if total < 0 else 1
    if sign * rest < 0:
        raise ValueError("detail_total_mismatch")
    weighted = []
    unweighted = []
    for row in missing:
        ratio = row.get("allocation_percent")
        if ratio in ("", None):
            unweighted.append(row)
            continue
        try:
            pct = Decimal(str(ratio).strip().removesuffix("%"))
        except InvalidOperation as exc:
            raise ValueError("detail_allocation_percent_invalid") from exc
        if not pct.is_finite() or not 0 <= pct <= 100:
            raise ValueError("detail_allocation_percent_invalid")
        exact = Decimal(abs(total)) * pct / 100
        cents = int(exact.to_integral_value(rounding=ROUND_DOWN))
        weighted.append((row, exact - cents, cents))
    exact_total = sum(frac + cents for _, frac, cents in weighted)
    if exact_total > abs(rest) or (not unweighted and abs(rest) != exact_total):
        raise ValueError("detail_allocation_percent_total_mismatch")
    # Largest remainder, with stable source order breaking equal fractions.
    rounded = int(Decimal(exact_total).to_integral_value(rounding=ROUND_HALF_UP))
    extras = rounded - sum(cents for _, _, cents in weighted)
    for i, (row, _, cents) in enumerate(sorted(weighted, key=lambda item: -item[1])):
        row["amount"] = str(Decimal(sign * (cents + (i < extras))).scaleb(-2))
        row["amount_basis"] = "explicit_percent"
    if unweighted:
        cents_left = rest - sign * rounded
        for row, share in zip(unweighted, cent_shares(cents_left, len(unweighted)), strict=True):
            row["amount"] = str(Decimal(share).scaleb(-2))
            row["amount_basis"] = "residual_equal_share"


def _original_project_key(value, resolved):
    caption = getattr(resolved, "original_name", "")
    return "raw:" + caption if caption and not resolved.project_id and resolved.state != "ignored" else ""


def project_field_captions(value, *, declared):
    """Only independent site text can teach the resolver a new address."""
    if not isinstance(value, str) or not value.strip():
        return ()
    if declared:
        return (value,)
    return tuple(site.caption for site in site_mentions(value, project_field=False)
                 if site.suffix or not site.door)


def resubmission_reference(source):
    """Bucket original single-site requests for comparison, never by project code."""
    label = str(source.get("sw_project_addr") or "").strip()
    supplier = " ".join(str(source.get("payee") or "").casefold().split())
    request = str(source.get("request_no") or "")
    if (not re.fullmatch(r"20\d{10}", request) or len(supplier) < 4
            or source.get("status") not in {"Approved", "Rejected", "Recalled", "Under Review"}
            or not (road := re.fullmatch(r"\d{2,5}\s+([a-z]{4,})\b[a-z .,()]*", label, re.I))):
        return None
    try:
        amount = money_minor(source.get("amount"))
    except ValueError:
        return None
    if amount <= 0:
        return None
    bucket = (str(source.get("source_key") or ""), supplier, road[1].casefold())
    key = hashlib.sha256(json.dumps(bucket).encode()).hexdigest()
    invoice = re.search(r"\binv(?:oice)?\s*#\s*(\d+)", str(source.get("desc_details")), re.I)
    return f"resubmit:{key}:{request}:{amount}:{source['status']}:{invoice[1] if invoice else ''}", label


def _resubmitted_site(source, label, resolver):
    reference = resubmission_reference(source)
    if not reference or reference[1] != label:
        return None
    _, key, request, amount, status, invoice = reference[0].split(":")
    door, road = label.casefold().split(maxsplit=1)
    if door in resolver.index.by_door or re.search(r"\b(?:lot|unit|apt|adu|suite)\b", road):
        return None
    records = resolver.index.resubmissions.get(key, ())
    amounts = {v for req, v, _, _, text in records if req[:8] == request[:8] and text == label}
    candidates = {}
    for req, cents, state, ref_invoice, text in records:
        if req == request or cents != amount or text == label:
            continue
        number, street = text.casefold().split(maxsplit=1)
        # A rejected or recalled request and a same-day approved replacement
        # need a matching address stem as well as the identical payee and amount.
        replaced = (status in {"Rejected", "Recalled"} and state == "Approved" and req[:8] == request[:8]
                    and (door == number or len(door) == len(number) and len(door) >= 4
                         and sum(a != b for a, b in zip(door, number, strict=True)) == 1))
        # An extra trailing zero must be corroborated by the entire batch
        # of at least three distinct prices at an independently listed site.
        repeated = (door == number + "0" and len(amounts) >= 3 and number in resolver.index.by_door
                    and road == re.sub(r"\s*\(adu\),?$", "", street).strip(" ,")
                    and amounts <= {v for prior, v, _, _, title in records
                                    if prior[:8] < request[:8] and re.sub(r"\s*\(adu\),?$", "", title.casefold()).strip(" ,") == f"{number} {road}"})
        if not (replaced or repeated):
            continue
        if replaced and not (invoice and invoice == ref_invoice and number == door):
            if (len(road.split()[0]) < 6 or road.split()[0] != street
                    or len(road.split()) > 2 or invoice or ref_invoice):
                continue
        matches = resolver.field_projects(text, project_field=True)
        if len(matches) == 1 and (matches[0].project_id or replaced and number == door):
            candidates[matches[0].key] = replace(matches[0], raw_token=label)
    return next(iter(candidates.values())) if len(candidates) == 1 else None


def source_reference_captions(sources):
    for source in sources:
        if reference := resubmission_reference(source):
            yield reference
        raw = source.get("raw_json") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                continue
        original = raw.get("_original_form") if isinstance(raw, dict) else None
        if not isinstance(original, dict) or original.get("binding_invalidated_reason"):
            continue
        items = original.get("native_details")
        if not isinstance(items, list):
            continue
        for item in items:
            if isinstance(item, dict):
                for ref in property_references(item.get("work_description")):
                    yield ref, str(item.get("project") or "")


def source_project_captions(sources, *, declared_only=False):
    """Build one vocabulary before resolving any monetary row in a capture."""
    names = set()
    for source in sources:
        raw = source.get("raw_json") or {}
        if isinstance(raw, str):
            try:
                raw = json.loads(raw)
            except ValueError:
                raw = {}
        packet = (raw.get("_original_form") or {}) if isinstance(raw, dict) else {}
        fields = [(source.get(key), True) for key in ("sw_project_addr", "desc_project")]
        fields.extend((source.get(key), False) for key in ("desc_details", "desc_reason", "remark", "desc_project_addr"))
        for item in packet.get("native_details") or () if isinstance(packet, dict) else ():
            if isinstance(item, dict):
                fields.extend(((item.get("project"), True), (item.get("work_description"), False)))
                fields.extend((text, False) for text in (item.get("project_evidence") or {}).values())
        for value, explicit in fields:
            if declared_only and not explicit:
                continue
            names.update(project_field_captions(value, declared=explicit))
    return names


def _stated_site_amounts(caption, resolver):
    stated = {}
    for line in caption.splitlines():
        if m := re.fullmatch(r"\s*[-•]\s*(.+?)\s*=\s*\$([\d,]+\.\d{2})\s*", line):
            matches = resolver.field_projects(m[1], project_field=True)
            if len(matches) == 1:
                if matches[0].key in stated:
                    return {}
                stated[matches[0].key] = money_minor(m[2].replace(",", ""))
    return stated


def _bind_shared_project_amounts(entries, total, resolver):
    """Bind a repeated multi-site caption to each native item's own work site."""
    if len(entries) < 2 or total is None:
        return
    captions = {str(e.get("project") or e.get("header_project") or "").strip() for e in entries}
    if len(captions) != 1:
        return
    caption = captions.pop()
    targets = {}
    for line in re.split(r"[\r\n]+|\s+[&|]\s+", caption):
        name = re.sub(r"^\s*[-•]\s*", "", line.split("=")[0]).strip()
        for p in resolver.field_projects(name, project_field=True):
            targets[p.key] = name
    if len(targets) != len(entries):
        return
    bound = []
    for entry in entries:
        matches = resolver.field_projects(entry.get("work_description"), project_field=False)
        keys = {p.key for p in matches} & targets.keys()
        if len(keys) != 1:
            return
        bound.append(keys.pop())
    if set(bound) != targets.keys():
        return
    try:
        observed = [money_minor(e["amount"]) for e in entries]
    except (KeyError, ValueError):
        return
    shares = observed
    if sum(observed) != total:
        stated = _stated_site_amounts(caption, resolver)
        if stated.keys() == targets.keys() and sum(stated.values()) == total:
            shares = [stated[k] for k in bound]
        elif len(set(observed)) == 1 and abs(total - sum(observed)) < len(entries):
            shares = cent_shares(total, len(entries))
        else:
            return
    for e, key, cents in zip(entries, bound, shares, strict=True):
        e["project"] = targets[key]
        e["amount"] = str(Decimal(cents).scaleb(-2))


def is_multiple_project_label(value):
    return bool(re.fullmatch(r"multi(?:ple)?\s+(?:p(?:ro|or)jects?|jobs?)(?:\s*\([^()]*\))?[.:]?",
                             str(value or "").strip(), re.I))


def _complete_multisite_lines(text, resolver, found):
    """A declared list can mix directory sites and abbreviated original addresses."""
    if len({p.project_id for p in found if p.project_id}) < 2:
        return found
    lines = [s.strip() for s in str(text).splitlines() if s.strip()]
    listed = {}
    for line in reversed(lines):
        if not re.fullmatch(r"\d{1,6}\s+(?:[a-z][a-z.'-]*|\d+(?:st|nd|rd|th))"
                            r"(?:\s+(?:[a-z][a-z.'-]*|\d+(?:st|nd|rd|th))){0,5}", line, re.I):
            break
        sites = site_mentions(line, project_field=True)
        if len(sites) != 1 or not sites[0].door or not sites[0].street:
            break
        hits = resolver.field_projects(line, project_field=True)
        if len(hits) != 1:
            break
        hit = resolver.accounting_destination(hits[0])
        # A quantity followed by a noun is not a new address. Short forms
        # must have independent door evidence or an explicit numbered street.
        if (not hit.project_id and not sites[0].suffix and sites[0].door not in resolver.index.by_door
                and not re.search(r"\b\d+(?:st|nd|rd|th)\b", line, re.I)):
            break
        listed[hit.key] = hit
    if ({p.key for p in found} < listed.keys()
            and not re.search(r"\b(?:remit|vendor|billing|ship to|budget reference)\b", str(text), re.I)):
        return list(reversed(listed.values()))
    return found


def _directory_caption_sites(entry, primary, resolver):
    """Accept shorthand only with a corroborating observation from the same item."""
    titles = [re.sub(r"[_]+", " ", str(s).rsplit(".", 1)[0]) for s in entry.get("attachment_names") or ()]
    if not primary or not titles:
        return []
    # The association suffix belongs to the legal entity. Keep a phase
    # only when the attached document names the same development and phase.
    association = re.fullmatch(r"([a-z][a-z '-]{2,32})\s+(?:at|@)\s+([a-z0-9]+ street) association",
                               primary, re.I)
    if association:
        pattern = (r"\b" + re.escape(association[1]) + r"\s+(?:at|@)\s+" + re.escape(association[2])
                   + r"\s*[-–]?\s*(?:phase|ph\.?)\s+(\d{1,3})\b")
        phases = {p for title in titles for p in re.findall(pattern, title, re.I)}
        if len(phases) == 1:
            label = f"{association[1]} @ {association[2]} – Phase {phases.pop()}"
            matches = resolver.field_projects(label, project_field=True)
            if len(matches) == 1:
                return [("project", matches[0])]
    parts = re.split(r"\s+[-–&]\s+", primary)
    if (len(parts) == 2 and all(re.fullmatch(r"[a-z][a-z ]{4,35}", part, re.I) for part in parts)
            and any(primary.casefold() in title.casefold() for title in titles)):
        hits = []
        for part in parts:
            sites = resolver.index.street_sites.get(part.strip().lower(), ())
            roads = {site.caption for site in sites if not site.part and site.door}
            if len(roads) != 1:
                return []
            match = resolver.field_projects(roads.pop(), project_field=True)
            if len(match) != 1 or not match[0].project_id:
                return []
            hits.append(("project", match[0]))
        if hits[0][1].key != hits[1][1].key:
            return hits
    # A singular development label may have been written in the plural
    # on the invoice. A different street in the narrative is not a second fee.
    home = re.fullmatch(r"([a-z][a-z '-]{4,36}) home", primary, re.I)
    if home and any(re.search(r"\b" + re.escape(primary) + r"s\b", t, re.I) for t in titles):
        sites = resolver.index.street_sites.get(home[1].lower(), ())
        if len({s.door for s in sites if s.door}) == 1:
            matches = resolver.field_projects(primary + "s", project_field=True)
            if len(matches) == 1:
                return [("project", matches[0])]
            if not matches and (primary + "s").casefold() not in resolver.ignores:
                return [("project", ProjectResolution(primary, original_name=(primary + "s").title()))]
    return []


def _item_project_evidence(entry, source, resolver, *, single_item):
    evidence = entry.get("project_evidence") or {}
    work = str(entry.get("work_description") or evidence.get("desc_details") or evidence.get("desc_reason") or "")
    if single_item and source.get("source_key") == "ramp":
        from costflow.integrations.ramp_line_evidence import ramp_work

        work = ramp_work(source, work)
        evidence = {**evidence, "desc_details": work}
    destinations = {label.strip().casefold() for label in re.findall(
        r"(?<![a-z])(?:days?|hours?|hrs?|h|min(?:utes?)?)\s+at\s+([^|\r\n]+)", work, re.I)}
    destinations.update(label.strip().casefold() for label in re.findall(
        r"(?:^|[|\r\n])\s*([^|\r\n]+?)\s*[-:–]\s*\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|h)\b",
        work, re.I))
    if entry.get("amount_basis") == "explicit_days_times_daily_rate":
        return [("project", p) for p in resolver.declared_site_projects(entry["project"])]
    declared = str(entry.get("project") or "").strip()
    header = str(entry.get("header_project") or "").strip()
    primary = declared or header
    if not primary:
        if re.search(r"\b(?:hoa|association)\b", work, re.I) and not site_mentions(work, project_field=False):
            # Repeated named community in separate charges, no competing address.
            titles = re.findall(r"\b(The [a-z][a-z'-]{2,25})\s*(?:@|\bat\b)\s*"
                                r"(\d{1,3}(?:st|nd|rd|th))\s+St(?:reet)?\b", work, re.I)
            if len(titles) >= 2 and len(set(titles)) == 1:
                matches = resolver.field_projects(f"{titles[0][0]} @ {titles[0][1]} Street", project_field=True)
                if len(matches) == 1:
                    return [("work_description", matches[0])]
        # A short legal matter label is not a street name. Use its door
        # only if the directory has exactly one physical project owner.
        matter = re.search(r"(?<![\w$#-])(\d{3,5})\s+(?:(?:potential|loan|escrow|mortgage)\s+)*"
                           r"(?:fraud|litigation|lawsuit|legal dispute)\b", work, re.I)
        if matter and not re.search(r"\b(?:case|file|claim|invoice|reference)\s*(?:no\.?)?\s*$", work[:matter.start()], re.I):
            door = matter[1]
            if (len(resolver.index.by_door.get(door, ())) == 1
                    and door not in resolver.ignores and not site_mentions(work[:matter.start()], project_field=False)):
                result = resolver.resolve_token(door)
                if result.project_id:
                    return [("work_description", result)]
    global_project = " ".join(primary.casefold().split()) in {"all project", "all projects"}
    if global_project:
        primary = ""
    shared_header = not primary or is_multiple_project_label(primary)
    caption = (work if shared_header else primary).strip()
    origin = "work_description" if shared_header else ("project" if declared else "header_project")
    # One address with a former address in parentheses is one site. Keep
    # the unmodified caption as source evidence and require a catalog owner.
    former = re.fullmatch(r"(\d+[^()|\n&]+?)\s*\(\s*(?:old\b|formerly\b)[^()|]+\)"
                          r"(?:\s*lot\s*#?\s*\d+[a-z]?)?", caption, re.I)
    if former and len(site_mentions(former[1], project_field=True)) == 1:
        hits = resolver.field_projects(former[1], project_field=True)
        if len(hits) == 1 and hits[0].project_id:
            return [(origin, hits[0])]
    # A lot can precede its street on the prior line of a priced item.
    preceding = re.fullmatch(r"[a-z .'-]*?\b(lot\s*#?\s*\d+[a-z]?)\s*[\r\n]+\s*"
                             r"([a-z][a-z .'-]+)", caption, re.I) if shared_header else None
    if preceding:
        hits = resolver.field_projects(f"{preceding[2]} {preceding[1]}", project_field=True)
        if len(hits) == 1 and hits[0].project_id:
            return [(origin, hits[0])]
    paired_lot = re.fullmatch(r"(\d+[^()|\n&]+?)\s*\(\s*(lot\s*#?\s*\d+[a-z]?)\s*-\s*"
                              r"(\d{2,6}\s+[a-z .'-]+)\s*\)(?:\s+[a-z .'-]+)?", caption, re.I)
    if paired_lot:
        current = resolver.field_projects(paired_lot[1], project_field=True)
        old = resolver.field_projects(f"{paired_lot[3]} {paired_lot[2]}", project_field=True)
        if len(current) == 1 and current[0].project_id:
            lot = re.sub(r"^lot\s*#?\s*0*", "", paired_lot[2], flags=re.I)
            catalog = rf"[(（]\s*{paired_lot[3].split()[0]}\s+lot\s*#?\s*0*{lot}\s*[)）]"
            if (re.search(catalog, current[0].project_name, re.I)
                    or len(old) == 1 and current[0].project_id == old[0].project_id):
                return [(origin, current[0])]
    # Some retained source adapters supplied the preceding location's ZIP
    # as the next line item's door. Repair only against the original list.
    original_sites = str(source.get("sw_project_addr") or "")
    if primary and primary != original_sites and re.match(r"^\d{5}\b", primary):
        declared_sites = site_mentions(primary, project_field=True)
        if len(declared_sites) == 1:
            [site] = declared_sites
            original = site_mentions(original_sites, project_field=True)
            if any(other.postal_code == site.door and other.door != site.door for other in original):
                candidates = {other.caption for other in original if other.door and other.door != site.door
                              and replace(site, door=other.door).same_street(other)}
                if len(candidates) == 1:
                    primary = candidates.pop()
    if not primary:
        # A school district may name both sites in one RFP fee in either order.
        district = re.match(r"([A-Z]{2,8}USD) RFP FOR ([a-z][a-z '-]+?) & ([a-z][a-z '-]+?)\s*(?:\n|$)", work, re.I)
        if not district:
            district = re.fullmatch(r"Professional Services for RFP Phase of ([a-z ]+ USD) - "
                                    r"([a-z][a-z '-]+?) & ([a-z][a-z '-]+?) Sites", work.strip(), re.I)
        if district:
            words = district[1].upper().split()
            owner = "".join(w[0] for w in words[:-1]) + words[-1]
            names = [f"{owner} {site.strip().title()}" for site in district.groups()[1:]]
            if names[0] != names[1]:
                return [("work_description", ProjectResolution(n, original_name=n)) for n in names]
        shared = re.search(r"\bfor ([a-z]{4,}) and ([a-z]{4,}) project (?:marketing|advertising)\b"
                           r"[^.]*\.[^\n]*?\bbill to ([a-z]+) and ([a-z]+)\b",
                           " ".join(work.split()), re.I)
        if shared:
            targets = []
            for name, billed in zip(shared.groups()[:2], shared.groups()[2:], strict=True):
                name, billed = name.casefold(), billed.casefold()
                streets = [road for road in resolver.index.directory_streets
                           if road == name or (len(name) >= 6 and len(road) == len(name) + 1
                                               and any(road[:i] + road[i+1:] == name for i in range(len(road))))]
                if len(streets) != 1 or not any(term in billed for term in (name, streets[0])):
                    break
                road = streets[0]
                sites = resolver.index.street_sites[road]
                bases = {replace(s, part="").caption for s in sites if s.door and s.suffix}
                historical = resolver.index.declared_sites_by_street.get(road, ())
                unique_door = len({s.door for s in (*sites, *historical) if s.door}) == 1
                found = (resolver.field_projects(next(iter(bases)), project_field=True)
                         if len(bases) == 1 and unique_door else resolver.declared_site_projects(road))
                if len(found) != 1:
                    break
                targets.append(("work_description", found[0]))
            if len(targets) == 2 and targets[0][1].key != targets[1][1].key:
                return targets
    if re.search(r"\b(?:salary|labor)\b", work, re.I) and not resolver.field_projects(primary, project_field=True):
        net = re.search(r"=\s*\$([\d,]+(?:\.\d{1,2})?)\s+\d+(?:\.\d+)?\s+days? at (\d{2,5})\b", work, re.I)
        destinations_in_work = set(re.findall(r"\bat\s+(\d{2,5})\b", work, re.I))
        if net and destinations_in_work == {net[2]} and re.fullmatch(r"[\d,.]+", str(entry.get("amount") or "")):
            if money_minor(net[1].replace(",", "")) == money_minor(entry["amount"]):
                return [("work_description", p) for p in resolver.declared_site_projects(net[2])]
    if shared_header:
        # Only the current item's own work can qualify a shared header.
        lot_work = re.fullmatch(r"([a-z][a-z .'-]*?)\s*[-,]\s*(lot\s*#?\s*\d+[a-z]?)"
                                r"\s+(?:(?:\d+(?:st|nd|rd|th)|&|and|floor|subfloor|rough|finish)\s+)*"
                                r"(?:framing|plumbing|grading|electrical|demolition|inspection)", work.strip(), re.I)
        if lot_work:
            targets = resolver.field_projects(" ".join(lot_work.groups()), project_field=True)
            if len(targets) == 1:
                return [("work_description", targets[0])]
    primary_sites = site_mentions(primary, project_field=True)
    primary_matches = resolver.field_projects(primary, project_field=True) if primary else []
    if len(primary_matches) == 1 and primary_matches[0].method == "catalog_pair":
        return [("project" if declared else "header_project", primary_matches[0])]
    if (single_item and primary and len(primary_matches) == 1 and not primary_matches[0].project_id
            and primary_matches[0].method != "location_conflict" and primary.casefold() not in resolver.ignores
            and (correction := _resubmitted_site(source, primary, resolver))):
        return [("project", correction)]
    if not primary_matches and primary.casefold() not in resolver.ignores:
        listings = re.findall(r"\blisting expense for\s+(\d{1,6}),?\s+"
                              r"([a-z][a-z .'-]+?,\s*[a-z .'-]+?,\s*[a-z ]+\s+\d{5})"
                              r"(?=\s*(?:[.!?](?:\s|$)|$))", work, re.I)
        if len(listings) == 1:
            door, location = listings[0]
            targets = resolver.field_projects(f"{door} {location}", project_field=True)
            if len(targets) == 1:
                return [("work_description", targets[0])]
    if not primary and re.search(r"\b(?:RFI|RFP)\b", work, re.I):
        short = re.search(r"\b(?:for|invoice:)\s+([a-z][a-z ]{3,60}?)\s+(RFI|RFP)\s+(?:proposal|response preparation)\b", work, re.I)
        if short:
            short_name = re.sub(r"\bcal(?:ifornia)? state university\b", "CSU", short[1], flags=re.I)
            words = set(short_name.casefold().split())
            titles = {n.casefold(): n for n in sorted(resolver.index.campus_tenders)
                      if n.upper().endswith(" " + short[2].upper()) and words <= set(n.casefold().split())}
            if len(words) >= 3 and len(titles) == 1:
                title = next(iter(titles.values()))
                return [("work_description", ProjectResolution(short[0], original_name=title))]
    # A site-specific tender may identify a development before it has a civic address.
    tender = re.fullmatch(r"([A-Z][\w /&'-]{3,65} (?:Campus|Station|TOD) (?:RFI|RFP))", primary, re.I)
    if not primary:
        tender = re.search(r"\b(?:services (?:related to|for)|work on) (?:the )?"
                           r"([A-Z][\w /&'-]{3,65}? (?:Campus|Station|TOD) (?:RFI|RFP))\b", work, re.I)
    if tender and not primary_matches and primary.casefold() not in resolver.ignores:
        name = " ".join(tender[1].split())
        return [("project" if primary else "work_description", ProjectResolution(name, original_name=name))]
    if primary and not primary_matches and primary.casefold() not in resolver.ignores:
        if single_item and (shorthand := _directory_caption_sites(entry, primary, resolver)):
            return shorthand
        if re.search(r"\b(?:salary|labor|wages)\b", primary, re.I):
            shift = re.fullmatch(r"[^|]*?\bwork at\s+(\d{1,5})[.! ]*", work.strip(), re.I)
            if shift:
                return [("work_description", p) for p in resolver.declared_site_projects(shift[1])]

        corrected = re.sub(r"\btowhomes\b", "Townhomes", primary, flags=re.I)
        if corrected != primary and re.fullmatch(r"[a-z][a-z '-]+ Townhomes", corrected, re.I):
            targets = resolver.field_projects(corrected, project_field=True)
            if targets:
                return [("project", target) for target in targets]
        commission = re.fullmatch(r"(?:agent|broker(?:age)?|sales) commission", primary, re.I)
        if commission:
            entity = re.fullmatch(re.escape(primary) + r"\s*[-:]\s*([a-z][\w& '-]{2,60} (?:learning center|"
                                  r"shopping center|business park|industrial park|townhomes|residences))", work.strip(), re.I)
            if entity:
                return [("work_description", ProjectResolution(entity[1], original_name=entity[1].title()))]
            scopes = [m[1].strip() for line in work.splitlines() if (m := re.fullmatch(
                re.escape(primary) + r"\s*[-:]\s*(\d{1,6}\s+[^|\n]+?,\s*[a-z ]+,\s*[a-z]{2}\s+\d{5})", line.strip(), re.I))]
            if len(scopes) == 1:
                targets = resolver.field_projects(scopes[0], project_field=True)
                if len(targets) == 1:
                    return [("work_description", targets[0])]
        if (re.fullmatch(r"[a-z0-9][\w '-]+ (?:sfh development|townhomes|street project)", primary, re.I)
                and (primary.casefold() in work.casefold() or re.search(r"\b(?:marketing|design|construction)\b", work, re.I))):
            return [("project", ProjectResolution(primary, original_name=primary))]
        if (primary.casefold() in resolver.index.directory_streets and primary.casefold() not in resolver.index.directory_cities
                and len(primary) >= 4 and not is_project_placeholder(primary)
                and not resolver.field_projects(work, project_field=False)
                and not re.search(r"\b(?:city|county|business licen[cs]e)\b", work, re.I)):
            if re.search(r"\b(?:survey|community listing)\b", work, re.I):
                return [("project", ProjectResolution(primary, original_name=primary.title()))]
            return [("project", p) for p in resolver.declared_site_projects(primary)]
        if m := re.fullmatch(r"([a-z. ]+?)\s+(?:and|&)\s+([a-z. ]+?),?", primary, re.I):
            roads = [site_mentions(t, project_field=True) for t in m.groups()]
            if all(len(v) == 1 and not v[0].door and v[0].suffix for v in roads):
                name = " & ".join(sorted(v[0].caption for v in roads))
                return [("project", ProjectResolution(primary, original_name=name))]
        intersection = re.fullmatch(r"([a-z. ]+?)\s+(?:and|&)\s+([a-z. ]+?)(?:,\s*|\s+)([a-z ]+)", primary, re.I)
        if not intersection or intersection[3].strip().casefold() not in resolver.index.directory_cities:
            intersection = None
            for city in resolver.index.directory_cities if re.search(r"\s(?:and|&)\s", primary, re.I) else ():
                if primary.casefold().endswith(" " + city):
                    intersection = re.fullmatch(r"([a-z. ]+?)\s+(?:and|&)\s+([a-z. ]+?)\s*,?\s+("
                                                + re.escape(city) + ")", primary, re.I)
                    if intersection:
                        break
        if intersection:
            roads = [site_mentions(t, project_field=True) for t in intersection.groups()[:2]]
            if all(len(road) == 1 and road[0].suffix and not road[0].door for road in roads):
                lots = re.findall(r"\blot\s*#?\s*(\d+[a-z]?)\b", work, re.I)
                if len(set(lots)) == 1:
                    targets = {p.key: p for road in roads for p in resolver.field_projects(
                        f"{road[0].caption} Lot {lots[0]}", project_field=True) if p.project_id}
                    if len(targets) == 1:
                        return [("work_description", next(iter(targets.values())))]
                name = " & ".join(sorted(road[0].caption for road in roads))
                return [("project", ProjectResolution(primary, original_name=f"{name}, {intersection[3].title()}"))]
        if (m := re.fullmatch(r"([A-Z][a-z]+(?: [A-Z][a-z]+)* Home) Remodel(?:ing)?", primary)) and re.search(
                r"subcontract|remodel|labor", work, re.I):
            return [("project", ProjectResolution(primary, original_name=m[1] + " Remodeling"))]
        if name := _community_name(primary, work, resolver):
            return [("project", name)]
        if m := re.fullmatch(r"([a-z][a-z .]+?)\s+(\d{1,3}(?:/\d{1,3})+)", primary, re.I):
            if m[1].casefold() in resolver.index.directory_streets:
                labels = [f"{m[1].title()} {n}" for n in dict.fromkeys(m[2].split("/"))]
                return [("project", ProjectResolution(name, original_name=name)) for name in labels]
        # Typed detail labels can name a design without providing a construction
        # address. Preserve plan variants, floor area and stated locality.
        # A floor area alone is neither a door nor a plan. A separate line
        # on this same item can supply the omitted, matching design label.
        area = re.fullmatch(r"(\d{2,4})\s*(?:sf|sq\.?\s*ft)", primary, re.I)
        if area and not site_mentions(work, project_field=False):
            plans = re.findall(r"(?im)^[ \t]*(\d{2,4})[ \t]*(?:sf|sq\.?[ \t]*ft)[ \t]+ADU[ \t]*$", work)
            if set(plans) == {area[1]}:
                primary = f"{area[1]} SF ADU"
        plan = re.fullmatch(r"(\d{2,4})\s*(?:sf|sq\.?\s*ft)\s+ADU(?:\s*[-,]?\s+(.+))?", primary, re.I)
        if plan and (not plan[2] or re.search(r"\b(?:design|truss|engineering|plan|layout)\b",
                                               work + " " + str(entry.get("code") or ""), re.I)):
            name = f"{plan[1]} SF ADU" + (f" {plan[2].strip()}" if plan[2] else "")
            return [("project", ProjectResolution(primary, original_name=name))]
        typed = re.sub(r"^P\d+\s*\|\s*", "", primary, flags=re.I)
        if (re.search(r"\b(?:design|specialized consultant)\s*-", str(entry.get("code") or ""), re.I)
                and re.fullmatch(r"[a-z][a-z -]{2,45} (?:triangle(?: properties)?|townhomes|development)", typed, re.I)):
            return [("project", ProjectResolution(primary, original_name=typed.title()))]
        if re.fullmatch(r"\d{1,5}", primary) and (resolver.index.catalog_sites.get(primary)
                or resolver.index.door_evidence.get(primary)):
            try:
                equals_amount = money_minor(primary) == money_minor(entry.get("amount"))
            except ValueError:
                equals_amount = True
            if not equals_amount:
                precise = {p.key: p for site in site_mentions(work, project_field=False)
                           if site.door == primary and site.suffix
                           for p in resolver.field_projects(site.caption, project_field=True)}
                if precise:
                    return [("work_description", p) for p in precise.values()]
                return [("project", p) for p in resolver.declared_site_projects(primary)]
        if re.fullmatch(r"\d{2,5}(?:[/.,]\d{2,5}){2,}|\d{2,5}[/,]\d{2,5}|\d{3,5}\.\d{4,5}", primary) and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", primary):
            parts = re.split(r"[/.,]", primary)
            if all(resolver.index.catalog_sites.get(n) or resolver.index.door_evidence.get(n) for n in parts):
                return [("project", p) for p in {p.key: p for n in parts for p in resolver.declared_site_projects(n)}.values()]
        if re.fullmatch(r"\d+\s*\(?\s*(?:j?adu|lot|unit|apt)\s*#?\s*[\da-z]*\)?", primary, re.I):
            return [("project", p) for p in resolver.declared_site_projects(primary)]
    if declared and not primary_matches and re.fullmatch(r"\$?(?:\d{1,3}(?:,\d{3})+|\d+)\.\d{2}", declared):
        slots = project_label_positions(source.get("sw_project_addr"), resolver)
        captions = {v.strip() for v in slots if v.strip() and not re.fullmatch(r"[\d,.$ ]+", v)}
        if len(captions) == 1:
            found = resolver.field_projects(captions.pop(), project_field=True)
            work_sites = resolver.field_projects(work, project_field=False)
            if len(found) == 1 and all(p.key == found[0].key for p in work_sites):
                return [("header_project", found[0])]
    if declared and not primary_matches and re.search(r"\bDesign\s+-", str(entry.get("code")), re.I):
        titled = re.fullmatch(r"[A-Z][\w '-]+,\s*([a-z ]+)", declared, re.I)
        if ((titled and titled[1].casefold() in resolver.index.directory_cities)
                or re.fullmatch(r"[A-Z][\w -]+ (?:Panels|Plans)(?: structural)?", declared, re.I)
                or re.fullmatch(r"[A-Z][a-z]+(?: [A-Z][a-z]+)+ for [A-Z][a-z]+", declared)):
            return [("project", ProjectResolution(declared, original_name=declared))]
    if single_item and not primary_matches and source.get("source_key") == "ramp" and primary.casefold() not in resolver.ignores:
        packet = source.get("raw_json")
        if isinstance(packet, str):
            try:
                packet = json.loads(packet)
            except ValueError:
                packet = None
        canonical = packet.get("canonical") if isinstance(packet, dict) else None
        if isinstance(canonical, dict) and isinstance(canonical.get("project"), str):
            observed = resolver.field_projects(canonical["project"], project_field=True)
            if observed:
                return [("Intacct Project", p) for p in observed]
    if not primary_matches and primary.casefold() not in resolver.ignores:
        references = property_references(work)
        proof = {caption for ref in references for caption in resolver.index.reference_captions.get(ref, ())}
        if proof and len(references) == len({ref.split(":")[0] for ref in references}):
            bindings = [resolver.field_projects(caption, project_field=True) for caption in proof]
            # A shared bond or a multi-address deed does not select a single parcel.
            def concrete_site(group):
                if len(group) != 1:
                    return False
                if group[0].project_id:
                    return True
                sites = site_mentions(group[0].original_name, project_field=True)
                return len(sites) == 1 and bool(sites[0].door and sites[0].street and sites[0].suffix)

            if all(concrete_site(group) for group in bindings):
                unique = {group[0].key: group[0] for group in bindings}
                if len(unique) == 1:
                    return [("work_description", next(iter(unique.values())))]
    # A monetary project cell can accompany a street directly followed by Chinese work text.
    if primary.isdecimal() and re.fullmatch(re.escape(primary) + r"(?:\.0+)?", str(entry.get("amount") or "")):
        caption = re.match(r"^(\d{1,6}\s+(?:[NSEW]\.?\s+)?[a-z]+(?: [a-z]+){0,3})(?=[\u3400-\u9fff])", work.strip(), re.I)
        if caption and not re.search(r"\b\d{1,6}\s+(?:[a-z]+\s+)?[a-z]{3,}", work[caption.end():], re.I):
            address = site_mentions(caption[1], project_field=True)
            if len(address) == 1 and any(s.street == address[0].street and s.suffix
                    for s in resolver.index.original_sites.get(address[0].door, ())):
                targets = resolver.field_projects(caption[1], project_field=True)
                if len(targets) == 1:
                    return [("work_description", targets[0])]
    if primary_matches and not primary.isdigit() and (
            primary_sites or all(p.project_id for p in primary_matches)):
        field = "header_project" if header and primary == header else "project"
        # A detail's explicit site can narrow a shared form header. A
        # subaddress of the declared street can refine its Lot/Unit identity.
        if field == "header_project":
            for key, value in (("project_details", entry.get("project_details")), *evidence.items()):
                if key.casefold() in {"project_details", "project address", "job site", "site address", "desc_project_addr"}:
                    located = resolver.field_projects(value, project_field=False)
                    if located and site_mentions(value, project_field=True):
                        return [(key, p) for p in located]
        if len(primary_sites) == len(primary_matches) == 1 and not primary_matches[0].project_id:
            base = primary_sites[0]
            if base.door and base.postal_code:
                # A corrected city in the same item's work can confirm the
                # primary street. Keep the declared unit, door and ZIP intact.
                matches = {}
                for site in site_mentions(work, project_field=False):
                    if (site.postal_code == base.postal_code and site.city
                            and base.same_street(replace(site, city=base.city))):
                        hit = resolver.index.match_site(site)
                        if hit and hit.is_matched:
                            matches[hit.matched.project_id] = site
                if len(matches) == 1:
                    uid, site = next(iter(matches.items()))
                    for target in resolver.field_projects(work, project_field=False):
                        if target.project_id == uid:
                            return [("work_description", target)]
        finer = [site for site in site_mentions(work, project_field=False)
                 if site.part and any(not base.part and site.door == base.door
                                      and site.same_street(base) for base in primary_sites)]
        if finer and len(primary_matches) == 1:
            hits = {p.key: p for site in finer for p in resolver.field_projects(site.caption, project_field=True)}
            if hits:
                return [("work_description", p) for p in hits.values()]
        if field == "project" or len(primary_matches) == 1:
            return [(field, p) for p in primary_matches]
    # A named housing development may have no street address in the directory.
    # Require the same title in this item's own architectural work description.
    if (declared and re.fullmatch(r"[a-z][a-z '-]{1,45} (?:homes|village)", declared, re.I)
            and work.casefold().startswith(declared.casefold())
            and re.search(r"\b(?:design|entitlement|plan check|schematic|construction documents)\b",
                          work + " " + str(entry.get("code") or ""), re.I)):
        return [("project", ProjectResolution(declared, original_name=declared.title()))]
    if len(destinations) > 1 and (declared.casefold() == "labor"
            or not resolver.field_projects(declared, project_field=True)):
        # A partially understood time sheet cannot assign its entire wage
        # to the one named street that happens to be in the directory.
        return []
    fields = [] if entry.get("header_project") else [("project", entry.get("project"), True)]
    for field in ("project_details", "work_description", "payment_reason", "remark"):
        fields.append((field, entry.get(field), field == "project_details"))
    for field, value in (entry.get("project_evidence") or {}).items():
        fields.append((field, value, field.casefold() in {
            "desc_project", "project address", "job site", "site address"}))
    header_start = len(fields)
    fields.append(("header_project", entry.get("header_project"), True))
    if single_item:
        fields.extend((field, text, False) for field, text in (entry.get("header_text") or {}).items())
        fields.extend((field, source.get(field), field in {"sw_project_addr", "desc_project"})
                      for field in ("sw_project_addr", "desc_project", "desc_details", "desc_reason", "remark", "desc_project_addr"))
    detail_sites = {}
    header_sites = {}
    global_sites = {}
    declared_door = str(entry.get("project") or "").strip()
    door_only = []
    for pos, (field, value, project_field) in enumerate(fields):
        sites = detail_sites if pos < header_start else header_sites
        if sites is header_sites and detail_sites:
            break
        if sites is header_sites and header == primary and len(primary_matches) > 1 and primary_sites:
            # The original multi-site header is complete. A derived address
            # summary may contain spurious sites and cannot add another charge.
            return [("header_project", item) for item in primary_matches]
        if not value:
            continue
        if project_field and " ".join(str(value).casefold().split()) in resolver.ignores:
            return []
        # A form's descriptive project caption may name the development. Once
        # the expense item identifies a site, extract supporting sites from the
        # caption without turning its free-form title into another charge.
        if field == "desc_project" and detail_sites:
            project_field = False
        projects = resolver.field_projects(value, project_field=project_field)
        if field in {"work_description", "payment_reason", "desc_details", "desc_reason"} and is_multiple_project_label(primary):
            projects = _complete_multisite_lines(value, resolver, projects)
        if field in {"project", "header_project"} and re.fullmatch(r"[1-9]\d{0,4}", str(value).strip()):
            door = str(value).strip()
            labels = project_label_positions(source.get("sw_project_addr"), resolver)
            declared = len(labels) > 1 and door in [str(label).strip() for label in labels]
            if projects or declared or re.search(r"\bat\s+" + door + r"\b", str(entry.get("work_description") or ""), re.I):
                projects = resolver.declared_site_projects(door)
        if not projects:
            continue
        for item in projects:
            if " ".join((item.project_name or item.original_name).casefold().split()) in {"all project", "all projects"}:
                global_sites.setdefault(item.key, (field, item))
        projects = [item for item in projects if item.key not in global_sites]
        if not projects:
            continue
        found = [(field, item) for item in projects]
        if project_field and " ".join(str(value).casefold().split()) in resolver.aliases:
            return found
        if str(value).strip().isdigit():
            # A bare number can support an otherwise unambiguous project column.
            # Prefer a named site; never adopt the detail's monetary amount as its door.
            try:
                same_amount = money_minor(value) == money_minor(entry.get("amount"))
            except ValueError:
                same_amount = False
            if not same_amount and not door_only:
                door_only = found
            continue
        for item in projects:
            sites.setdefault(item.key, (field, item))
    sites = list((detail_sites or header_sites).values())
    if declared_door.isdigit() and sites:
        pattern = re.compile(re.escape(declared_door) + r"\b")
        corroborated = [pair for pair in sites if pattern.match(pair[1].raw_token)]
        if corroborated:
            return corroborated
    if not sites and not door_only and single_item and shared_header:
        # An attachment belongs to the whole approval. Only use a complete
        # known site in its title, never a vendor address or a free number.
        files = entry.get("attachment_names") or []
        if len(files) == 1 and not is_multiple_project_label(declared or header):
            title = re.sub(r"[_]+", " ", str(files[0]).rsplit(".", 1)[0])
            if not re.search(r"\b(?:vendor|bank|remit|billing|ship to|w-?9|invoices? for)\b", title, re.I):
                matches = {p.key: p for site in site_mentions(title, project_field=False)
                           if site.door and site.suffix
                           for p in resolver.field_projects(site.caption, project_field=True) if p.project_id}
                if len(matches) == 1:
                    return [("attachment_name", next(iter(matches.values())))]
    return sites or door_only or list(global_sites.values())


def _community_name(label, work, resolver):
    if not re.search(r"\bcommunity listing\b", work, re.I):
        return None
    matches = resolver.field_projects(label, project_field=True)
    if len(matches) == 1:
        return matches[0]
    named = re.fullmatch(r"([a-z][a-z '-]+?)\s+(?:at|@)\s+([a-z][a-z ]+)", label.strip(), re.I)
    if named and named[2].casefold() in resolver.index.directory_cities:
        return ProjectResolution(label, original_name=f"{named[1].title()} at {named[2].title()}")
    return None


def _listing_charges(entry, resolver):
    work = str(entry.get("work_description") or "")
    label = str(entry.get("project") or entry.get("header_project") or "")
    if "&" not in label or not re.search(r"\bcommunity listing\b", work, re.I):
        return []
    names = [name.strip() for name in label.split("&")]
    sections = re.split(r"\r?\n\s*\r?\n", work.strip())
    if len(sections) != len(names) or len(set(names)) != len(names):
        return []
    allocations = {}
    for section in sections:
        title, *charges = section.splitlines()
        if title.strip() not in names or not charges:
            return []
        prices = [re.fullmatch(r"\s*>\s*[^$]+\s*[-:]\s*\$([\d,]+(?:\.\d{1,2})?)\s*", line) for line in charges]
        target = _community_name(title.strip(), work, resolver)
        if target is None or not all(prices):
            return []
        allocations[title.strip()] = target, sum(money_minor(m[1].replace(",", "")) for m in prices)
    try:
        total = money_minor(entry.get("amount"))
    except ValueError:
        return []
    if len(allocations) != len(names) or sum(v[1] for v in allocations.values()) != total:
        return []
    return [({**entry, "source_item_id": f"{entry['source_item_id']}:listing:{i}", "amount": str(Decimal(n).scaleb(-2))},
             "project", title, target.key) for i, (title, (target, n)) in enumerate(allocations.items())]


def _calendar_sites(schedule, resolver):
    """Decode wrapped door/street text, leaving unclear cells out of specific projects."""
    columns = schedule.get("columns")
    if (not re.fullmatch(r"[0-9a-f]{64}", str(schedule.get("sha256", "")))
            or not isinstance(columns, list) or not 2 <= len(columns) <= 64):
        return []
    by_door = {}
    for entries in (resolver.index.street_sites, resolver.index.declared_sites_by_street):
        for sites in entries.values():
            for site in sites:
                if site.door.isdecimal() and not site.part and site.suffix:
                    by_door.setdefault(site.door, set()).add(site)
    found = {}
    for column in columns:
        if not isinstance(column, str) or len(column) > 512:
            return []
        text = re.sub(r"[^a-z0-9]", "", column.casefold())
        for hit in re.finditer(r"(?<!\d)\d{1,7}", text):
            if re.search(r"(?:unit|lot|suite|apt|hours?)$", text[:hit.start()]):
                continue
            choices = {}
            for width in range(1, min(len(hit[0]), 5) + 1):
                door = hit[0][:width]
                tail = text[hit.start() + width:]
                for site in by_door.get(door, ()):
                    road = site.street.replace(" ", "")
                    if not road or not (tail.startswith(road) or
                            len(road) >= 6 and tail.startswith(road[:5]) and len(tail) < len(road)):
                        continue
                    if len(road) < 4 and not tail.startswith(road + site.suffix):
                        continue
                    remainder = tail[len(road):]
                    if re.match(r"(?:[a-z]{0,4})?(?:unit|lot|suite|apt)\d", remainder):
                        continue
                    targets = resolver.field_projects(site.caption, project_field=True)
                    if len(targets) == 1:
                        choices[targets[0].key] = targets[0]
            if len(choices) == 1:
                found.update(choices)
    return list(found.values()) if len(found) >= 2 else []


def _attachment_schedule(entry, resolver, total):
    schedule = entry.get("site_schedule")
    if not isinstance(schedule, dict) or not is_multiple_project_label(entry.get("project") or entry.get("header_project")):
        return []
    basis = schedule.get("basis")
    if basis == "calendar_columns":
        sites = _calendar_sites(schedule, resolver)
        if not sites or not total or total <= 0 or entry.get("amount") is None:
            return []
        try:
            if money_minor(entry["amount"]) != total:
                return []
        except ValueError:
            return []
        return [({**entry, "source_item_id": f"{entry['source_item_id']}:timesheet:{i}",
                  "amount": str(Decimal(cents).scaleb(-2)), "amount_basis": "calendar_equal"},
                 "attachment_project", site.raw_token, site.project_id or _original_project_key(site.raw_token, site))
                for i, (site, cents) in enumerate(zip(sites, cent_shares(total, len(sites)), strict=True))]
    rows = schedule.get("rows")
    if not isinstance(rows, (list, tuple)) or len(rows) < 2:
        return []
    try:
        cents = money_minor(entry.get("amount"))
        labels, units = zip(*rows, strict=True)
        if not total or total <= 0 or not all(isinstance(v, str) and v.strip() for v in labels):
            return []
        if basis == "attachment_prices":
            # The lone form line may have been copied from a different
            # period. Only the original header can validate a complete bill.
            if not all(type(n) is int and n > 0 for n in units) or sum(units) != total:
                return []
            shares = units
        elif basis == "attachment_time" and schedule.get("unit") in {"hours", "days"}:
            if cents != total:
                return []
            counts = re.findall(r"\b(\d+)\s+workers?\b", str(entry.get("work_description") or ""), re.I)
            if any(int(n) != schedule.get("workers") for n in counts):
                return []
            if not all(re.fullmatch(r"\d{1,9}(?:\.\d{1,18})?", str(n)) and Decimal(str(n)) > 0 for n in units):
                return []
            weights = [Decimal(str(n)) for n in units]
            total = sum(weights)
            exact = [cents * n / total for n in weights]
            shares = [int(n) for n in exact]
            for pos in sorted(range(len(rows)), key=lambda i: shares[i] - exact[i])[:cents - sum(shares)]:
                shares[pos] += 1
        else:
            return []
    except (ValueError, TypeError):
        return []
    result = []
    trades = schedule.get("hourly_trades") or []
    for index, (label, amount) in enumerate(zip(labels, shares, strict=True)):
        targets = {} if re.fullmatch(r"holiday(?: pay)?|other|off|n/?a", label, re.I) else {
            hit.key: hit for hit in resolver.declared_site_projects(label)}
        if not targets and re.fullmatch(r"[a-z][a-z &'-]{2,40} (?:warehouse|yard|showroom)", label, re.I):
            targets[label] = ProjectResolution(label, original_name=label.title())
        for hit, share in zip(targets.values() or [None], cent_shares(amount, len(targets) or 1), strict=True):
            child = {**entry, "source_item_id": f"{entry['source_item_id']}:timesheet:{len(result)}",
                     "amount": str(Decimal(share).scaleb(-2)), "amount_basis": basis}
            types = {str(t).casefold() for t in entry.get("expense_types") or ()}
            if (basis == "attachment_prices" and len(trades) == len(rows) and trades[index]
                    and (not types or "labor" in types and types <= {"labor", "subcontractor"})):
                # The itemized hourly rate identifies labor on this particular
                # shift even when both types were checked on the entire form.
                child["expense_types"] = ["Labor", trades[index]]
            result.append((child, "attachment_project", label,
                           (hit.project_id or _original_project_key(hit.raw_token, hit)) if hit else ""))
    return result


def _declared_door_schedule(entry, resolver):
    label = unicodedata.normalize("NFKC", str(entry.get("project") or entry.get("header_project") or "")).strip()
    percent = r"(\d{1,5})\s*\(\s*(\d+(?:\.\d+)?)%\s*\)"
    if not re.fullmatch(rf"(?:{percent}\s*){{2,}}", label):
        explicit = False
        enumerated = re.fullmatch(r"\d{1,5}(?:\s*[/,]\s*\d{1,5})+", label) and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", label)
        generic = re.fullmatch(r"mix(?:ed)?", label, re.I) or is_multiple_project_label(label)
        if not enumerated and not generic:
            return []
        work = unicodedata.normalize("NFKC", str(entry.get("work_description") or ""))
        amounts = re.findall(r"(?m)^\s*(\d{1,5})\s*:\s*\$?(\d+(?:\.\d{1,2})?)\s*$", work)
        doors = [n.strip() for n in re.split(r"[/,]", label)] if enumerated else [n for n, _ in amounts]
        if (len(doors) < 2 or set(doors) != {n for n, _ in amounts} or len(amounts) != len(doors)
                or (generic and not all(resolver.index.catalog_sites.get(n) or resolver.index.door_evidence.get(n) for n in doors))):
            return []
    else:
        explicit = True
        amounts = re.findall(percent, label)
    try:
        total = money_minor(entry["amount"])
        children = [{**entry, "source_item_id": f"{entry['source_item_id']}:door:{n}",
                     "amount": None if explicit else value, "allocation_percent": value if explicit else None}
                    for n, value in amounts]
        if len({e["source_item_id"] for e in children}) != len(children):
            return []
        _complete_entry_amounts(children, total)
        difference = total - sum(money_minor(e["amount"]) for e in children)
        if difference and (explicit or not 0 < difference < min(money_minor(e["amount"]) for e in children)):
            return []
    except (ValueError, KeyError):
        return []
    result = []
    for child, (n, _) in zip(children, amounts, strict=True):
        matches = resolver.declared_site_projects(n)
        if len(matches) != 1:
            return []
        resolved = matches[0]
        result.append((child, "project", n, resolved.key))
    if difference:
        result.append(({**entry, "source_item_id": f"{entry['source_item_id']}:unallocated-total-difference",
                        "amount": str(Decimal(difference).scaleb(-2))}, "", "", ""))
    return result


def _lot_due_schedule(entry, resolver):
    """Bind each stated due amount to the lots on its own property line."""
    work = str(entry.get("work_description") or "")
    if not re.search(r"(?im)^total due\s*:", work):
        return []
    base = str(entry.get("project") or "").strip()
    if not base or len(resolver.field_projects(base, project_field=True)) != 1:
        return []
    money = r"\$?((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?)"
    blocks = re.split(r"\r?\n\s*\r?\n", work.strip())
    total = re.fullmatch(r"Total due\s*:\s*" + money, blocks[-1], re.I)
    try:
        entry_total = money_minor(entry.get("amount"))
    except ValueError:
        return []
    if not total:
        return []
    due = re.compile(r"^(?:minimum|amount) due\s*:\s*" + money + r"\s*$", re.I | re.M)
    lot = re.compile(r"\blots?\s+(\d+[a-z]?(?:\s*(?:&|and|,)\s*\d+[a-z]?)*)(?:\s*)$", re.I)
    items = []
    summed = 0
    for block in blocks[:-1]:
        if not due.search(block) and not items and base.casefold() not in block.casefold():
            continue
        lines = block.strip().splitlines()
        amounts = due.findall(block)
        if len(amounts) != 1 or not lines or not lines[0].casefold().startswith(base.casefold() + " "):
            return []
        parts = lot.search(lines[0])
        if not parts:
            return []
        numbers = re.findall(r"\d+[a-z]?", parts[1], re.I)
        cents = money_minor(amounts[0].replace(",", ""))
        summed += cents
        for number, share in zip(numbers, cent_shares(cents, len(numbers)), strict=True):
            caption = f"{base} Lot {number}"
            targets = resolver.field_projects(caption, project_field=True)
            if len(targets) != 1:
                return []
            items.append(({**entry, "amount": str(Decimal(share).scaleb(-2)),
                "work_description": block,
                "source_item_id": f"{entry['source_item_id']}:due:{len(items)}"},
                "work_description", targets[0].raw_token,
                targets[0].project_id or _original_project_key(caption, targets[0])))
    if summed != money_minor(total[1].replace(",", "")) or summed != entry_total:
        return []
    return items


_TIME = r"(?:\d+(?:\.\d+)?\s*(?:days?|hours?|hrs?|h|minutes?|mins?|天|小时)|half day)"
_TIME_SPAN = rf"{_TIME}(?:\s*(?:plus|and|&|\+)?\s*{_TIME})*"


def _quantity_site_schedule(entry, resolver):
    """Split a single material line whose project field apportions units to two destinations."""
    label = unicodedata.normalize("NFKC", str(entry.get("project") or entry.get("header_project") or ""))
    match = re.fullmatch(r"([1-9]\d{0,4}) for (\d{2,5}),\s*([1-9]\d{0,4}) for (warehouse|inventory)", label.strip(), re.I)
    work = str(entry.get("work_description") or "").strip()
    if not match or not re.fullmatch(r"[a-z]+(?: [a-z]+){0,5}[_#-]\d+", work, re.I):
        return []
    targets = resolver.declared_site_projects(match[2])
    if len(targets) != 1:
        return []
    try:
        cents = money_minor(entry.get("amount"))
    except ValueError:
        return []
    quantity, stored = int(match[1]), int(match[3])
    used = int((Decimal(cents) * quantity / (quantity + stored)).quantize(Decimal(1), rounding=ROUND_HALF_UP))
    allocations = []
    for i, (caption, key, share) in enumerate(((match[2], targets[0].key, used), (match[4], "", cents - used))):
        detail = {**entry, "source_item_id": f"{entry['source_item_id']}:quantity:{i}",
                  "amount": str(Decimal(share).scaleb(-2))}
        allocations.append((detail, "project", caption, key))
    return allocations


def _mixed_site_schedule(entry, resolver):
    """Preserve every declared destination in a mixed payroll list, including unlocated ones."""
    label = str(entry.get("project") or entry.get("header_project") or "")
    work = str(entry.get("work_description") or "")
    travel = re.fullmatch(r"\s*(?:\d{2,5}\s*,\s*){2,}[a-z][a-z ]+ city\s*", label, re.I)
    if travel:
        if not re.search(r"\b(?:gas|mileage|travel|fuel)\b", work, re.I):
            return []
    elif "/" not in label or not re.search(r"\bpayroll\b", work, re.I):
        return []
    if re.search(r"\$|\b(?:days?|hrs?|hours?|rate|amounts?)\b", work, re.I):
        return []
    parts = [p.strip() for p in label.split("," if travel else "/")]
    if travel and not all(resolver.index.catalog_sites.get(n) or resolver.index.door_evidence.get(n)
                          for n in parts[:-1]):
        return []
    if not travel and (not any(re.fullmatch(r"\d{2,5}", p) for p in parts)
            or not any(re.fullmatch(r"[a-z][a-z ]+ (?:lot|unit)\s*\d+[a-z]?", p, re.I) for p in parts)
            or not all(re.fullmatch(r"[\w -]{1,45}", p) for p in parts)):
        return []
    targets = {}
    for part in parts:
        matches = resolver.declared_site_projects(part)
        if len(matches) > 1:
            return []
        key = matches[0].key if matches else ""
        targets.setdefault(key or part.casefold(), (part, key))
    try:
        shares = cent_shares(money_minor(entry.get("amount")), len(targets))
    except ValueError:
        return []
    allocations = []
    for i, ((part, key), share) in enumerate(zip(targets.values(), shares, strict=True)):
        detail = {**entry, "source_item_id": f"{entry['source_item_id']}:destination:{i}",
                  "amount": str(Decimal(share).scaleb(-2))}
        allocations.append((detail, "project", part, key))
    return allocations


def _rated_site_days(entry, resolver):
    """Bind site * days entries to the wage rate printed in the same schedule."""
    work = str(entry.get("work_description") or "")
    lines = [line.strip() for line in work.splitlines() if line.strip()]
    if len(lines) < 2 or not re.search(r"\b(?:salary|labor|wages)\b", lines[0], re.I):
        return []
    rate = re.search(r"\b\d+(?:\.\d+)?\s*days?\s*[*x×]\s*\$?(\d+(?:\.\d{1,2})?)\s*$", lines[0], re.I)
    if not rate:
        rate = re.search(r"\b\d+(?:\.\d+)?\s*[*x×]\s*\$(\d+(?:\.\d{1,2})?)\s+"
                         r"[a-z]{3,9}\s*\d{1,2}\s*[-–]\s*\d{1,2}\s*$", lines[0], re.I)
    if resolver.field_projects(entry.get("project") or entry.get("header_project"), project_field=True):
        return []
    if not rate or not any(re.search(r"\*\s*\d+(?:\.\d+)?\s*days?\b", line, re.I) for line in lines[1:]):
        return []
    try:
        total = money_minor(entry.get("amount"))
    except ValueError:
        return []
    result = []
    remainder = total
    for pos, line in enumerate(lines[1:]):
        match = re.fullmatch(r"([^*$]+?)\s*\*\s*(\d+(?:\.\d+)?)(?:\s*days?)?", line, re.I)
        if not match:
            return []
        label = match[1].strip()
        hits = resolver.declared_site_projects(label)
        if len(hits) != 1:
            return []
        amount = money_minor(Decimal(match[2]) * Decimal(rate[1]))
        child = {**entry, "source_item_id": f"{entry['source_item_id']}:shift:{pos}",
                 "amount": str(Decimal(amount).scaleb(-2))}
        result.append((child, "work_description", label, hits[0].key))
        remainder -= amount
    if remainder < 0:
        return []
    if remainder:
        result.append(({**entry, "source_item_id": f"{entry['source_item_id']}:unallocated-total-difference",
                        "amount": str(Decimal(remainder).scaleb(-2))}, "", "", ""))
    return result


def _timesheet_items(entry, resolver):
    """Allocate one original detail without transferring unknown sites' shares."""
    work = str(entry.get("work_description") or "")
    declared = str(entry.get("project") or entry.get("header_project") or "").strip()
    numbers = re.fullmatch(r"\d{1,5}(?:\s*/\s*\d{1,5}){2,}", declared)
    if (not work and not numbers) or entry.get("amount_basis") == "explicit_days_times_daily_rate":
        return []
    if not numbers and resolver.field_projects(declared, project_field=True):
        return []
    try:
        amount = money_minor(entry.get("amount"))
    except ValueError:
        return []
    # A printed rate multiplied by a quantity gives the exact site amount.
    # Accept the schedule only when every monetary line reconciles.
    parts = [line.strip() for line in work.splitlines() if line.strip()]
    if len(parts) > 1 and re.search(r"\b(?:labor|salary|wages)\b", parts[0], re.I):
        rates = [re.fullmatch(r"\$(\d+(?:\.\d{1,2})?)\s*[*×]\s*(\d+(?:\.\d+)?)\s+at\s+(\d{1,5})", line, re.I)
                 for line in parts[1:]]
        if all(rates):
            cents = [money_minor(Decimal(m[1]) * Decimal(m[2])) for m in rates]
            if sum(cents) == amount:
                work = "\n".join(f"1 day at {m[3]} $" + str(Decimal(n).scaleb(-2)) for m, n in zip(rates, cents, strict=True))
    slots = {}
    durations = {}
    stated = {}
    tokens = []
    # Forms also use slash-delimited shifts, including "1500/1 Day".
    # A slash between two doors in one destination remains a joint site.
    schedule = re.sub(rf"(?<!\w)(\d{{1,5}})\s*/\s*(?={_TIME}(?:\s*(?:/|$)))", r"\1 ", work, flags=re.I | re.M)
    separator = rf"[|;\r\n]+|/(?=\s*(?:\d+\s+{_TIME}|break\s+with\s+pay))|,(?=\s*{_TIME_SPAN}\s+at\b)"
    for part in re.split(separator, schedule, flags=re.I):
        part = re.sub(r"^\s*(?:salary|labor)\s+(?=\d+\s+(?:\d|half\b))", "", part.strip(), flags=re.I)
        explicit = re.search(r"\s+(?:=\s*)?\$\s*(\d+(?:,\d{3})*(?:\.\d{1,2})?)\s*$", part)
        if explicit:
            part = part[:explicit.start()].strip()
        rate = re.search(r"(?<=[a-z天时])\s*[*×x]\s*\$?\s*(\d+(?:\.\d+)?)(?=\s*(?:at\b|at\d|$))", part, re.I)
        if rate:
            part = part[:rate.start()] + " " + part[rate.end():]
        before = re.fullmatch(rf"({_TIME_SPAN})\s*(?:at\s*|(?=\s+\d)\s+)(.+)", part.strip(), re.I)
        after = re.fullmatch(rf"(.+?)\.?\s+(?:[-:–]\s*)?({_TIME_SPAN})", part.strip(), re.I)
        if before:
            duration, label = before.groups()
        elif after:
            label, duration = after.groups()
            # Payroll headers often end in a day count and rate. A person's
            # name is not a site; accept a doorless suffix only with evidence.
            if (not label[:1].isdigit() and not re.search(r"[-:–]", part)
                    and not resolver.field_projects(label, project_field=True)
                    and label.casefold() not in {"break with pay", "paid leave"}):
                continue
            if not re.fullmatch(r"\d+[a-z]?(?:[-/& ]+[a-z0-9]+){0,6}|[a-z][a-z '-]{1,35}", label, re.I):
                continue
        elif site_line := re.fullmatch(r"(?:at\s+|(?:job site|project site)\s*:\s*)(.+)", part, re.I):
            label, duration = site_line[1].strip(), ""
        else:
            continue
        if re.search(r"salary|labor|total|合计|[=$*]", label, re.I):
            continue
        cents = money_minor(explicit[1].replace(",", "")) if explicit else None
        derived = None
        if cents is None and rate and (days := re.fullmatch(r"(\d+(?:\.\d+)?)\s*days?", duration, re.I)):
            derived = money_minor(Decimal(days[1]) * Decimal(rate[1]))
        tokens.append((label.strip(), duration, cents, derived))
    field = "work_description"
    if not tokens and numbers:
        tokens = [(door.strip(), "", None, None) for door in declared.split("/")]
        field = "project"
    computed = [cents if cents is not None else derived for _, _, cents, derived in tokens]
    reconciled = all(c is not None for c in computed) and sum(computed) == amount
    for label, duration, cents, derived in tokens:
        if cents is None and reconciled:
            cents = derived
        labels = re.split(r"\s*(?:&|/|,|and)\s*", label, flags=re.I) if re.fullmatch(
            r"\d{1,5}(?:\s*(?:&|/|,|and)\s*\d{1,5})+", label, re.I) else [label]
        targets = {}
        for part in labels:
            matches = resolver.declared_site_projects(part)
            if not matches:
                targets.setdefault("unresolved:" + part.casefold(), (part, None))
            for hit in matches:
                targets.setdefault(hit.key, (part, hit))
        key = tuple(sorted(targets))
        slots.setdefault(key, targets)
        if cents is None:
            durations.setdefault(key, []).append(duration)
        else:
            stated[key] = stated.get(key, 0) + cents
    if not slots or not any(hit for targets in slots.values() for _, hit in targets.values()):
        return []
    residual = amount - sum(stated.values())
    conflict = bool(stated) and (residual * amount < 0 or not durations and residual != 0)
    shares = dict(stated)
    if conflict:
        # Conflicting line amounts cannot replace the authoritative item total.
        # Keep the known destinations and apply the existing equal-share rule.
        shares = dict(zip(slots, cent_shares(amount, len(slots)), strict=True))
    elif durations:
        remaining = split_bound_work_times(durations.values(), residual) or cent_shares(residual, len(durations))
        for key, share in zip(durations, remaining, strict=True):
            shares[key] = shares.get(key, 0) + share
    result = []
    for key, targets in slots.items():
        for target, share in zip(targets.values(), cent_shares(shares[key], len(targets)), strict=True):
            label, hit = target
            child = {**entry, "source_item_id": f"{entry['source_item_id']}:timesheet:{len(result)}",
                     "amount": str(Decimal(share).scaleb(-2))}
            if conflict:
                child["allocation_note"] = "stated_project_amounts_conflict_equal_share"
            result.append((child, field, label,
                           (hit.project_id or _original_project_key(label, hit)) if hit else ""))
    return result


def _explicit_daily_items(entries, total, resolver):
    """Expand only a complete original daily-rate schedule, never weighted means.

    Hour/day conversion, multiple rates, unresolved projects and any unmatched
    schedule text retain the original unresolved total. Every derived cent has
    its original quantity/rate provenance and the complete source must balance.
    """
    if len(entries) != 1 or total is None:
        return entries
    entry = entries[0]
    if (not entry.get("source_item_id")
            or str(entry.get("project") or entry.get("header_project") or "").strip().casefold() not in {"labor", "salary"}):
        return entries
    text = str(entry.get("work_description") or "").splitlines()
    if len(text) < 2:
        return entries
    rates = re.findall(r"(?<![\w.])(\d+(?:\.\d+)?)\s*days?\s*\*\s*\$?(\d+(?:\.\d+)?)", text[0], re.I)
    if not rates:
        # Payroll forms also state the same operands in rate-first order.
        # Extra arithmetic (deductions, adjustments) requires its own evidence.
        if re.search(r"=|deduction|adjustment", text[0], re.I):
            return entries
        rates = [(days, rate) for rate, days in re.findall(
            r"\$(\d+(?:\.\d+)?)\s*(?:/\s*day)?\s*[x×*]\s*(\d+(?:\.\d+)?)\s*days?\b",
            text[0], re.I)]
    if len(rates) != 1:
        return entries
    days, rate = map(Decimal, rates[0])
    if days <= 0 or rate < 0 or days * rate * 100 != total:
        return entries
    result, observed_days = [], Decimal(0)
    for pos, token in enumerate("|".join(text[1:]).split("|")):
        match = re.fullmatch(r"\s*(\d+(?:\.\d+)?)\s*days?\s+at\s+(.+?)\s*", token, re.I)
        if not match:
            return entries
        quantity, project = Decimal(match[1]), match[2]
        targets = resolver.field_projects(project, project_field=True)
        if quantity <= 0:
            return entries
        if len(targets) != 1 or not targets[0].project_id:
            # Preserve a balanced, previously supported timesheet's observed
            # monetary slots even if a short site label has no safe identity.
            # The shared field resolver still decides attribution for each slot.
            prior = resolver.resolve_token(project)
            if (str(entry.get("project") or entry.get("header_project") or "").strip().casefold() != "labor"
                    or prior.state not in {"confirmed", "suggested"}
                    or not prior.project_id or prior.method == "fuzzy"):
                return entries
        amount = quantity * rate
        if amount * 100 != (amount * 100).to_integral_value():
            return entries
        observed_days += quantity
        result.append({**entry, "source_item_id": f"{entry['source_item_id']}:daily:{pos}",
                       "project": project, "amount": str(amount),
                       "amount_basis": "explicit_days_times_daily_rate",
                       "source_days": match[1], "source_daily_rate": rates[0][1]})
    return result if observed_days == days else entries


def _completed_work_items(entry, total, index):
    """Use itemized payment instructions only when the work text confirms every charge."""
    header = entry.get("header_text")
    if not isinstance(header, dict) or not total or total <= 0 or source_has_code(entry.get("code")):
        return []
    memo = str(header.get("Memo") or "")
    if not re.search(r"(?i)\bpayment is only for .{0,40}completed work items\b", memo):
        return []
    work = " ".join(str(entry.get("work_description") or "").casefold().split())
    parts = []
    for line in memo.splitlines():
        if "$" not in line and not re.match(r"^\s*\d+[.)]", line):
            continue
        match = re.fullmatch(r"\s*(\d{1,3})[.)]\s+([a-z][\w &'/-]{2,90}?)\s+[-–:]\s+"
                             r"\$((?:\d{1,3}(?:,\d{3}){1,3}|\d{1,12})(?:\.\d\d)?)\s*", line, re.I)
        if not match or int(match[1]) != len(parts) + 1 or " ".join(
                line[match.start(2):].casefold().split()) not in work:
            return []
        price = money_minor(match[3].replace(",", ""))
        if price <= 0:
            return []
        tag = match[2]
        subject, _, _ = recognize_split_cost_code("", tag, index, expense_context={})
        parts.append((tag, price, subject))
    if len(parts) < 2 or not any(p[2] for p in parts) or sum(p[1] for p in parts) != total:
        return []
    return [{**entry, "source_item_id": f"{entry['source_item_id']}:fragment:{pos}",
             "work_description": label, "amount": str(Decimal(cost).scaleb(-2)),
             "original_price_minor": cost, "amount_basis": "completed_work_prices"}
            for pos, (label, cost, _) in enumerate(parts)]


def _reconcile_item_prices(entries, total):
    """Keep original prices as weights and assign the invoice cents once."""
    if not total or not entries or any(e.get("allocation_percent") not in (None, "") for e in entries):
        return ""
    values = [money_minor(e["amount"]) for e in entries]
    if sum(values) == total:
        return ""
    # Repeated invoice totals for different sites have a separate rule.
    if (len(entries) > 1 and all(v == total for v in values)
            and len({e.get("project") or "" for e in entries}) == len(entries)):
        return ""
    credits = [i for i, e in enumerate(entries) if values[i] > 0 and re.search(
        r"\b(?:credit memo|refund|credit note)\b", str(e.get("work_description") or "").replace("_", " "), re.I)]
    if credits and sum(values) - 2 * sum(values[i] for i in credits) == total:
        shares = [-v if i in credits else v for i, v in enumerate(values)]
        basis = "verified_credit_memo"
    elif (((len(entries) > 1 and any(e.get("code") for e in entries))
           or (len(entries) == 1 and source_has_code(entries[0].get("code"))
               and len(source_cost_code_items(entries[0]["code"])) == 1))
          and all(v * total >= 0 for v in values) and sum(values)):
        weights = [abs(v) for v in values]
        denominator = sum(weights)
        parts = [divmod(abs(total) * v, denominator) for v in weights]
        shares = [q for q, _ in parts]
        for i in sorted(range(len(parts)), key=lambda j: -parts[j][1])[:abs(total)-sum(shares)]:
            shares[i] += 1
        if total < 0:
            shares = [-v for v in shares]
        basis = "proportional_original_item_prices"
    else:
        return ""
    for item, price, share in zip(entries, values, shares, strict=True):
        item["original_price_minor"] = price
        item["amount_basis"] = basis
        item["amount"] = str(Decimal(share).scaleb(-2))
    return basis


def _priced_milestones(detail):
    """Only a complete, balanced payment schedule can subdivide one work item."""
    work = detail.work_description
    if (detail.amount_minor <= 0 or detail.code or detail.code_protected or detail.invoice_components
            or detail.invoice_relation_state or work.count("$") < 2
            or re.search(r"\b(?:change order|credit|refund|deduct\w*|retainage)\b", work, re.I)):
        return (detail,)
    parts = []
    for line in work.splitlines():
        if "$" not in line or re.match(r"^\s*(?:contract|invoice|total)\s*(?:amount)?\s*[:=]?\s*\$", line, re.I):
            continue
        hit = re.fullmatch(
            r"\s*(?:(?:\d+\s*[-.):]|\*|-)\s*)?((?:after|upon|when|on completion of)\b[^$]+?)"
            r"\s*[:=]?\s*\$\s*((?:[0-9]+|[0-9]{1,3}(?:,[0-9]{3})+)(?:\.\d{1,2})?)\s*", line, re.I)
        if not hit or hit[1].rstrip().endswith(("-", "(")):
            return (detail,)
        amount = money_minor(hit[2].replace(",", ""))
        if amount <= 0:
            return (detail,)
        parts.append(replace(detail, amount_minor=amount, work_description=hit[1].strip(),
                             source_item_id=f"{detail.source_item_id}:milestone:{len(parts)}",
                             invoice_relation_state="priced_milestone"))
    if len(parts) < 2 or sum(p.amount_minor for p in parts) != detail.amount_minor:
        return (detail,)
    return tuple(parts)


def adapt_source_transaction(
    source,
    *,
    project_resolver,
    vendor_resolver,
    code_index,
    structured_details=None,
    supplier_from_raw=None,
    contract_supplier=None,
    native_instance=False,
):
    """Return source evidence plus FlowDetail rows or explicit pending reasons.

    structured_details, when supplied, is an ordered sequence of dictionaries
    with source_item_id, project, code, work_description, amount, and optional
    supplier. It is supplied by a verified source-schema decoder, not discovered
    by probing arbitrary JSON keys. Missing structured values do not fall back
    to an old generated split or distribute the transaction total.

    contract_supplier is a separately verified supplier name from an original
    approval or linked vendor form. It is not the payment recipient and never
    replaces source.payee. A supplied empty/invalid name remains unresolved.
    """
    raw = deepcopy(source)
    channel = str(source.get("source_key") or "").strip()
    identity = str(source.get("source_record_id") or "").strip()
    # No row number, date, or display description is an alternate identity.
    reasons = []
    diagnostics = []
    if not channel or not identity:
        reasons.append("source_identity_missing")
    try:
        total = money_minor(source.get("amount"))
    except ValueError:
        total = None
        reasons.append("source_total_missing_or_invalid")
    from .supplier_identity import observed_vendor_resolution

    vendor_raw = source.get("payee") or ""
    if not vendor_raw and supplier_from_raw is not None:
        vendor_raw = supplier_from_raw(raw)
    if contract_supplier is not None:
        if not isinstance(contract_supplier, str):
            reasons.append("contract_supplier_invalid")
            vendor_raw = ""
        else:
            vendor_raw = contract_supplier.strip()

    if structured_details is not None:
        if not isinstance(structured_details, (list, tuple)) or not structured_details:
            reasons.append("structured_details_empty_or_invalid")
            entries = []
        elif not all(isinstance(item, dict) for item in structured_details):
            reasons.append("structured_detail_not_object")
            entries = []
        else:
            entries = deepcopy(list(structured_details))
            if native_instance and source.get("verified_native_items"):
                from costflow.integrations.speed_original_source import missing_expense_code

                for entry in entries:
                    fresh = source["verified_native_items"].get(entry.get("source_item_id"), {})
                    if missing_expense_code(entry.get("code")) and fresh.get("code"):
                        entry["code"] = fresh["code"]
                    if (str(entry.get("project") or "").strip().casefold() in {"", "all project", "all projects"}
                            and fresh.get("project")):
                        entry["project"] = fresh["project"]
                    for field in ("work_description", "project_evidence", "header_text", "expense_types", "attachment_names"):
                        if not entry.get(field) and fresh.get(field):
                            entry[field] = fresh[field]
            if native_instance and source.get("source_key") == "speed_lark":
                from costflow.integrations.speed_original_source import missing_expense_code

                selections = source.get("observed_expense_codes") or {}
                for entry in entries:
                    selection = selections.get(entry.get("source_item_id"))
                    if (missing_expense_code(entry.get("code"))
                            and selection and selection["amount"] == str(entry.get("amount"))):
                        entry["code"] = selection["code"]
            if native_instance and source.get("source_key") == "payment_lark":
                # Some older forms have only a labeled description column.
                # A single unpriced selector cannot be assigned to siblings.
                if len(entries) == 1 and "code" not in entries[0] and not source.get("sw_cost_code"):
                    label = str(source.get("desc_cost_code") or "").strip()
                    evidence = source.get("raw_json")
                    if isinstance(evidence, str):
                        try:
                            evidence = json.loads(evidence)
                        except ValueError:
                            evidence = None
                    if (isinstance(evidence, dict) and label and evidence.get("流程描述COST CODE") == label
                            and original_expense_selection(label)[0] and not flow_dictionary_cost_code(label, code_index)):
                        entries[0]["code"] = label
                observed = source.get("observed_refund_projects") or {}
                for entry in entries:
                    if not entry.get("project") and (title := observed.get(entry.get("source_item_id"))):
                        entry["project"] = title
    else:
        amounts = _positions(source.get("flow_split_amount"))
        if not amounts:
            amounts = [source.get("amount")]
        codes = source_cost_code_labels(source.get("sw_cost_code"), preserve_empty=True)
        project_text = source.get("sw_project_addr")
        # A Ramp line is already priced. Its legacy address extraction can
        # flatten a single catalog caption (including its former door or Lot)
        # into several pipe-separated destinations. Resolve the intact control
        # before treating those derived fragments as separate monetary slots.
        if channel == "ramp" and len(amounts) == 1:
            original = str(source.get("desc_project") or "").strip()
            if (original and original != project_text and not is_multiple_project_label(original)
                    and original.casefold() not in {"all project", "all projects"}
                    and len(project_label_positions(original, project_resolver, 1)) == 1):
                declared = project_resolver.field_projects(original, project_field=True)
                if len(declared) == 1 and declared[0].project_id and declared[0].state == "confirmed":
                    project_text = original
        projects = project_label_positions(project_text, project_resolver, len(amounts))
        work = _positions(source.get("desc_details"))
        if not work:
            work = _positions(source.get("desc_reason"))
        count = len(amounts)
        if count == 1:
            # These are scope labels on one observed amount, not monetary rows.
            # Keep every code/work hint for the existing contract allocator.
            if len(projects) > 1:
                positions = {}
                for pos, value in enumerate(projects):
                    matches = project_resolver.field_projects(value, project_field=True)
                    if not matches and len(codes) == len(projects) and str(value or "").strip():
                        # Its distinct code slot is real even if its project text is unusable.
                        positions[("unidentified", pos)] = (value, pos)
                    for match in matches:
                        key = match.project_id or _original_project_key(value, match)
                        if key:
                            positions.setdefault(key, (match.raw_token, pos))
                global_labels = {"all project", "all projects", "multiple project", "multiple projects"}
                if any(str(value).strip().casefold() not in global_labels for value, _ in positions.values()):
                    positions = {key: pair for key, pair in positions.items()
                                 if str(pair[0]).strip().casefold() not in global_labels
                                 or str(pair[0]).strip().casefold() in project_resolver.aliases}
                if positions:
                    if len(codes) == len(projects):
                        codes = [codes[pos] for _, pos in positions.values()]
                    if len(work) == len(projects):
                        work = [work[pos] for _, pos in positions.values()]
                    projects = [token for token, _ in positions.values()]
                else:
                    projects = []
            # A single source amount can cover several separately named
            # projects. Keep positional code/work evidence attached to each.
            if len(projects) > 1 and all(str(project or "").strip() for project in projects):
                try:
                    observed = money_minor(amounts[0])
                except ValueError:
                    pass  # The original amount validation records the issue below.
                else:
                    count = len(projects)
                    amounts = [str(Decimal(cents).scaleb(-2)) for cents in cent_shares(observed, count)]
            if count == 1:
                codes = [source.get("sw_cost_code") or ""]
                work = ["\n".join(str(value or "") for value in work)]
                if channel == "ramp":
                    from costflow.integrations.ramp_line_evidence import ramp_work

                    work = [ramp_work(source, work[0])]
        elif len(projects) > 1 and len(projects) != count:
            # Explicit money slots already exist. Duplicated project tokens
            # may share a scope, not change those slots or their code/work.
            # A blank or explicit lot/unit/dwelling label is not safe to
            # broadcast on a count mismatch, even if an alias maps to a parent.
            probes = [project_label_address(str(value or ""), project_resolver) for value in projects]
            address_sets = [expanded_address_cores(probe) for probe in probes]
            if len({core for cores in address_sets for core in cores}) <= 1 and all(
                str(raw or "").strip()
                and not re.search(r"\b(?:lots?|units?|suites?|ste|apartments?|apart|apts?|adt|adus?|sb9|buildings?|bldg|phases?)(?=\b|\d)|#\s*[a-z0-9]", str(raw), re.I)
                and len(cores) <= 1
                for raw, cores in zip(projects, address_sets, strict=True)
            ):
                matches = [project_resolver.resolve_token(probe) for probe in probes]
                keys = [
                    match.project_id
                    if match.project_id and match.state == "confirmed"
                    and match.method in {"exact_name", "norm_core", "alias"}
                    else _original_project_key(raw, match) if match.state == "unmatched" else ""
                    for raw, match in zip(projects, matches, strict=True)
                ]
                if all(keys) and len(set(keys)) == 1:
                    projects = [projects[0]]
        if len(codes) not in (0, 1, count):
            # Unknown code positions do not erase observed project/amount rows.
            codes = [source.get("sw_cost_code") or ""]
        for name, values in (("codes", codes), ("projects", projects)):
            if len(values) not in (0, 1, count):
                reasons.append(name + "_amount_position_conflict")
        if count == 1 and (len(codes) > 1 or len(projects) > 1):
            reasons.append("multiple_items_without_real_amounts")

        # Descriptions cannot create additional rows or displace explicit amounts.
        def at(values, pos):
            return values[pos] if len(values) == count else (values[0] if len(values) == 1 else "")

        entries = [
            {
                "source_item_id": str(pos),
                "project": at(projects, pos),
                "code": at(codes, pos),
                "work_description": at(work, pos),
                "amount": amount,
            }
            for pos, amount in enumerate(amounts)
        ]
        if len(work) not in (0, 1, count):
            reasons.append("description_amount_position_conflict")
    if structured_details is None and len(entries) > 1:
        # Only positionally bound source columns can contribute to a detail.
        # An unaligned header or another line's description is not evidence.
        for field in ("desc_project_addr", "desc_project", "desc_details", "desc_reason", "remark"):
            values = _positions(source.get(field))
            if len(values) == len(entries):
                for entry, value in zip(entries, values, strict=True):
                    if value:
                        entry.setdefault("project_evidence", {}).setdefault(field, value)
    if structured_details is not None and not reasons:
        entries = _explicit_daily_items(entries, total, project_resolver)
    raw_entries = tuple(deepcopy(entries))
    if structured_details is not None and not reasons:
        _bind_shared_project_amounts(entries, total, project_resolver)
    if total is not None and not reasons and entries:
        try:
            _complete_entry_amounts(entries, total)
            if native_instance and structured_details is not None and (
                    basis := _reconcile_item_prices(entries, total)):
                diagnostics.append(basis)
        except ValueError as exc:
            reasons.append(str(exc))
    if (native_instance and not reasons and len(entries) == 1 and entries[0].get("project")
            and entries[0].get("header_text") and not entries[0].get("amount_basis")
            and (priced := _completed_work_items(entries[0], total, code_index))
            and money_minor(entries[0].get("amount")) == total
            and len(project_resolver.field_projects(entries[0]["project"], project_field=True)) == 1):
        entries = priced
    expanded = []
    for entry in entries:
        if schedule := _quantity_site_schedule(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _mixed_site_schedule(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _listing_charges(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _declared_door_schedule(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _rated_site_days(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _timesheet_items(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if schedule := _lot_due_schedule(entry, project_resolver):
            expanded.extend(schedule)
            continue
        if native_instance and len(entries) == 1 and (schedule := _attachment_schedule(entry, project_resolver, total)):
            expanded.extend(schedule)
            continue
        projects = _item_project_evidence(entry, source, project_resolver, single_item=len(entries) == 1)
        if not projects:
            expanded.append((entry, "", "", ""))
            continue
        identities = [(field, project.raw_token, project.project_id or _original_project_key(project.raw_token, project))
                      for field, project in projects]
        if len(identities) == 1:
            expanded.append((entry, *identities[0]))
            continue
        try:
            cents = money_minor(entry.get("amount"))
            identities.sort(key=lambda item: item[2])
            shares = cent_shares(cents, len(identities))
            work = str(entry.get("work_description") or "")
            stated = _stated_site_amounts(str(entry.get("project") or entry.get("header_project") or ""), project_resolver)
            if stated.keys() == {key for _, _, key in identities} and sum(stated.values()) == cents:
                shares = [stated[key] for _, _, key in identities]
            elif cents > 0 and ("$" in work or "%" in work):
                allocated = classify_and_split("", work, "", [caption for _, caption, _ in identities],
                                               float(Decimal(cents).scaleb(-2)))
                amounts = [money_minor(item.amount) for item in allocated]
                if (len(amounts) == len(identities) and sum(amounts) == cents
                        and all(item.basis != BASIS_AVERAGE and not item.note for item in allocated)):
                    shares = amounts
        except ValueError:
            expanded.append((entry, "", "", ""))
            continue
        for (field, caption, key), cents in zip(identities, shares, strict=True):
            child = {**entry, "source_item_id": f"{entry['source_item_id']}:project:{key}",
                     "amount": str(Decimal(cents).scaleb(-2))}
            expanded.append((child, field, caption, key))
    details = []
    item_ids = set()
    for pos, (entry, project_field, project_caption, project_id) in enumerate(expanded):
        item_id = str(entry.get("source_item_id") or "")
        if not item_id or item_id in item_ids:
            reasons.append(f"item:{pos}:identity_missing_or_duplicate")
        item_ids.add(item_id)
        try:
            amount = money_minor(entry.get("amount"))
        except ValueError:
            reasons.append(f"item:{pos}:amount_missing_or_invalid")
            continue
        if entry.get("allocation_note") == "stated_project_amounts_conflict_equal_share":
            diagnostics.append(f"item:{pos}:stated_project_amounts_conflict_equal_share")
        if project_id.startswith("raw:"):
            bound = project_resolver.accounting_destination(
                ProjectResolution(project_caption, original_name=project_id.removeprefix("raw:")))
            project_id = bound.key
        if not project_id:
            diagnostics.append(f"item:{pos}:no_project_name")
        elif project_id.startswith("raw:"):
            diagnostics.append(f"item:{pos}:project_original_name")
        raw_supplier = entry.get("supplier") or vendor_raw
        # Verified approval suppliers and per-item observations must never be
        # replaced with a payment recipient. Otherwise use the complete source
        # (including Ramp accounting evidence), just like the supplier job.
        independent = bool(entry.get("supplier")) or contract_supplier is not None or raw_supplier != source.get("payee")
        evidence = {"payee": raw_supplier} if independent else source
        vendor = observed_vendor_resolution(evidence, vendor_resolver)
        vendor_id = vendor.vendor_id if vendor.state == "confirmed" else ""
        if not vendor_id:
            diagnostics.append(f"item:{pos}:supplier_unresolved")
        original_code = entry.get("code") or ""
        original_description = ""
        work = str(entry.get("work_description") or "")
        if source_has_code(original_code):
            code = flow_dictionary_cost_code(original_code, code_index, work)
            if not code:
                if len(source_cost_code_items(original_code)) > 1:
                    # The project-specific amount is observed. Only its code /
                    # contract allocation is unknown, so let the allocator use
                    # the eligible same-project/supplier candidates. This does
                    # not fill missing amounts in a contract's own ledger.
                    diagnostics.append(f"item:{pos}:multiple_codes_without_item_amounts")
                elif native_instance:
                    diagnostics.append(f"item:{pos}:source_code_outside_dictionary")
                else:
                    diagnostics.append(f"item:{pos}:code_unrecognized")
                code, original_description = original_expense_selection(original_code)
        else:
            # Only the item's own reason (or the sole original line's header)
            # can help it. A sibling's work and supplier are never evidence.
            evidence = entry.get("project_evidence") or {}
            reason = evidence.get("desc_reason") or ""
            if len(raw_entries) == 1 and not entry.get("amount_basis"):
                header = entry.get("header_text") or {}
                reason = reason or (header.get("Reason for payment") if isinstance(header, dict) else "")
                reason = reason or source.get("desc_reason") or ""
            reason = str(reason or "")
            code, _, _ = recognize_split_cost_code(original_code, work, code_index, expense_context={
                "supplier": vendor.vendor_name or raw_supplier, "reason": reason if reason not in work else "",
                "kinds": entry.get("expense_types") or (), "attachments": entry.get("attachment_names") or (),
            })
        details.append(
            FlowDetail(
                f"{channel}:{identity}:{item_id}",
                project_id,
                vendor_id,
                amount,
                code,
                work,
                project_evidence=(project_field, project_caption) if project_field else (),
                source_supplier_name=vendor.vendor_name if vendor.state == "unmatched" else "",
                selected_code=bool(code and source_has_code(original_code)),
                original_code_description=original_description,
                original_price_minor=entry.get("original_price_minor"),
                price_basis=entry.get("amount_basis") if "original_price_minor" in entry else "",
                item_supplier=bool(entry.get("supplier")) or (channel == "payment_lark" and contract_supplier == ""),
            )
        )
    if total is not None and sum(item.amount_minor for item in details) != total:
        difference = total - sum(item.amount_minor for item in details)
        # A verified form may state a larger total than its independent site
        # amounts. Keep each observed charge and leave only the excess unassigned.
        if (native_instance and not reasons and total and len(details) == len(entries) > 1
                and len({d.project_id for d in details if d.project_id}) == len(details)
                and all(d.amount_minor == total for d in details)):
            # Each distinct project's row repeats the full invoice. There is
            # no per-site price in these slots; split the authoritative total.
            details = [replace(d, amount_minor=amount) for d, amount in zip(
                details, cent_shares(total, len(details)), strict=True)]
            diagnostics.append("repeated_source_total_equal_share")
        elif (native_instance and not reasons and len(details) == len(entries) > 1
                and all(d.project_id for d in details) and len({d.project_id for d in details}) > 1
                and all(0 < difference < d.amount_minor for d in details)):
            details.append(FlowDetail(f"{channel}:{identity}:unallocated-total-difference",
                                      "", "", difference, work_description="Unallocated source total difference"))
            diagnostics.append("source_total_difference_unallocated")
        else:
            reasons.append("detail_total_mismatch")
    if not reasons:
        # Establish the relation only while all original items are present.
        # Generated leaves and manual amounts cannot supply missing siblings.
        groups = {}
        for item in details:
            key = (item.project_id, item.supplier_key or item.source_supplier_name, item.work_description)
            groups.setdefault(key, []).append(item)
        relations = {}
        relation_states = {}
        for key, items in groups.items():
            components = tuple((item.source_item_id, item.amount_minor) for item in items)
            if all(key) and any(base_invoice_component(item.source_item_id, key[2], components)
                                for item in items):
                relations.update((item.source_item_id, components) for item in items)
                relation_states.update((item.source_item_id, "bound") for item in items)
            elif len(items) > 1 and _declared_work_amounts(key[2], "contract", strict=False):
                changes = _declared_work_amounts(key[2], _CHANGE_AMOUNT_LABEL, strict=False)
                candidates = [item for item in items if item.amount_minor in changes]
                if candidates and (len(candidates) > 1 or len(set(changes)) > 1
                        or changes != _declared_work_amounts(key[2], _CHANGE_AMOUNT_LABEL)):
                    # Only actual candidate CO identities can conflict. No matching
                    # original item means these remain ordinary summary amounts.
                    relation_states.update((item.source_item_id, "mixed_unresolved") for item in items)
        details = [replace(item, invoice_components=relations.get(item.source_item_id, ()),
                           invoice_relation_state=relation_states.get(item.source_item_id, ""))
                   for item in details]
        details = [part for item in details for part in _priced_milestones(item)]
    return SourceFlowResult(
        (channel, identity),
        total,
        tuple(details),
        tuple(dict.fromkeys(reasons)),
        raw,
        raw_entries,
        tuple(diagnostics),
    )
