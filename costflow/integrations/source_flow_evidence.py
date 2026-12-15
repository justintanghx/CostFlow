"""One original-form evidence adapter for server, client, and export recognition."""

import json
import re
from copy import deepcopy
from dataclasses import replace

from costflow.integrations.original_form_input_status import (
    ORIGINAL_FORM_SCHEMA,
    bind_original_form_input,
)
from costflow.integrations.original_form_input_status import (
    original_form_adapter as _adapter,
)
from costflow.integrations.payment_original_source import verified_payment_contract_supplier
from costflow.services.contract_source_allocation import money_minor
from costflow.services.source_flow_details import SourceFlowResult, adapt_source_transaction


def source_currency_blocking_reason(source):
    """Only a source-bound observed non-USD/ambiguous currency blocks USD.

    Missing evidence, project/code recognition failures and missing suppliers
    are not evidence of another currency. Never alter source or manual cells.
    """
    if source.get("source_key") != "speed_lark" or source.get("is_deleted", 0) not in (0, False, None):
        return ""
    raw = source.get("raw_json") or {}
    try:
        if isinstance(raw, str):
            raw = json.loads(raw)
        packet = source.get("original_form")
        if packet is None and isinstance(raw, dict):
            packet = raw.get("_original_form")
        identity = ["speed_lark", str(source.get("source_record_id") or "")]
        if (not identity[1] or not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA
                or packet.get("source_identity") != identity or packet.get("unique_request_match") is not True
                or packet.get("source_id") not in {"speed_1", "speed_2", "speed_3"}):
            return ""
        record = packet["record"]
        decoded = _adapter(packet["source_id"]).decode(record)
        if (decoded.request_no != str(source.get("request_no") or "").strip()
                or money_minor(decoded.normalized_fields.get("amount")) != money_minor(source.get("amount"))):
            return ""
        if "source_currency_unsupported_or_ambiguous" not in decoded.reasons:
            return ""
        if packet.get("currency_evidence") is not None:
            from costflow.integrations.speed_original_source import verified_speed_currency
            try:
                verified_speed_currency(packet["currency_evidence"], record=record,
                    table_id=decoded.source_table, request_no=decoded.request_no,
                    amount=decoded.normalized_fields.get("amount"))
                return ""
            except ValueError:
                pass
        return "source_currency_unsupported_or_ambiguous"
    except (ValueError, TypeError, KeyError, AttributeError):
        return ""


def source_supplier_name(source):
    """Return the observed supplier for shared recognition, not a new payee.

    Payment evidence is bound to the source identity and exact approval number.
    A present but invalid packet never falls back to a different recipient.
    """
    if source.get("source_key") != "payment_lark":
        return source.get("payee") or ""
    raw = source.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            raw = {}
    packet = source.get("original_form")
    if packet is None and isinstance(raw, dict):
        packet = raw.get("_original_form")
    if packet is None:
        return source.get("payee") or ""
    from .native_approval_source import SCHEMA
    if isinstance(packet, dict) and packet.get("schema") == SCHEMA:
        return bind_original_form_input(source).contract_supplier or ""
    if (not isinstance(packet, dict) or packet.get("schema") != ORIGINAL_FORM_SCHEMA
            or packet.get("source_id") != "payment" or packet.get("unique_request_match") is not True
            or packet.get("source_identity") != ["payment_lark", str(source.get("source_record_id") or "")]):
        return ""
    try:
        return verified_payment_contract_supplier(
            packet.get("supplier_evidence"), packet.get("index"), str(source.get("request_no") or "")
        )
    except (TypeError, ValueError, KeyError):
        return ""


_PAY_TO_LINE = re.compile(
    r"^(?:pay(?:ee| to)|to pay|supplier|vendor|sub(?:contractor)?|收款(?:人|单位)|供应商)\s*[:：]\s*(.+)$", re.I)
_OTHER_PARTY = re.compile(
    r"^(?:bill(?:ed)? to|ship to|customer|insured|beneficiary|remit to|owner|project(?: address)?|"
    r"contact|architect|prepared (?:by|for)|attention|address|email)\b", re.I)
_INVOICE_LINE = re.compile(
    r"^\s*(?:(?:invoice|contract|payment) (?:amount|price|no\.?|number)|contract|amount due|"
    r"scope of work(?:\s*(?:&|and)\s*contract)?|payment details)\s*[:：]", re.I)


def _numeric_merchant(source, name):
    """A processor's named merchant is distinct from an approval's numeric amount."""
    if source.get("source_key") != "ramp" or not str(name or "").strip().isdecimal():
        return False
    raw = source.get("raw_json") or {}
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except ValueError:
            return False
    metadata = (raw.get("canonical_fields") or raw.get("canonical") or {}) if isinstance(raw, dict) else {}
    values = raw.get("raw_values") if isinstance(raw, dict) else None
    return (isinstance(values, dict) and str(values.get("Merchant Name") or "").strip() == str(name).strip()
            and isinstance(metadata, dict) and str(metadata.get("merchant_name") or "").strip() == str(name).strip()
            and bool(str(metadata.get("ramp_category") or "").strip())
            and str(metadata.get("ramp_category")).strip().casefold() not in {"other", "uncategorized", "unknown"})


def _project_used_as_supplier(name, bound):
    """An abbreviated number/street needs independent project evidence."""
    from costflow.project_map import _PAYEE_ORGANIZATION, _name_key

    key = _name_key(name)
    if (not re.fullmatch(r"\d+[a-z]?\s+[a-z]+(?:\s+[a-z]+){0,3}", key)
            or _PAYEE_ORGANIZATION.search(key) or bound.reasons):
        return False
    return any(key == _name_key(line) for detail in bound.structured_details or ()
               if isinstance(detail, dict) for field in ("project", "header_project")
               for line in str(detail.get(field) or "").splitlines())


def _recorded_payee(line, resolver):
    """Accept a named merchant/recipient only in a complete payment statement."""
    match = re.fullmatch(
        r"(?:for records? only\.?\s*[-:–]+\s*(.+?)(?:\s+materials?)?"
        r"|(.+?)\s+record only\s*[-:–]+\s*material refund(?:\s*\(material paid by us\))?"
        r"|(?:gas |material )?reimbursement to (.+?))\.?", line, re.I)
    if not match:
        return ""
    name = next(v for v in match.groups() if v).strip()
    if (len(name) < 5 or re.search(r"[,/&+():$]|\b(?:and|or|gas|fuel|materials?|refund|labor|service|payment)\b",
                                   name, re.I)):
        return ""
    hit = resolver.resolve(name)
    if hit.state != "confirmed" or not hit.vendor_id:
        return ""
    # An abbreviated shop name may resolve to a longer catalog entry. An
    # exact spell-out must nevertheless exist in the supplier directory.
    from costflow.project_map import _name_key

    if (_name_key(name) in getattr(getattr(resolver, "index", None), "by_name_lower", {})
            or "".join(_name_words(name)) == "".join(_name_words(hit.vendor_name))):
        return hit.vendor_name
    return ""


def _document_merchant(detail, resolver):
    """Only the named issuer position is evidence. Ignore free filenames and addresses."""
    from costflow.project_map import _name_key, non_supplier_label
    from costflow.services.supplier_identity import _LEGAL

    work = str(detail.get("work_description") or "")
    if re.search(r"\breimburs|报销|\bpay(?:ment)? to\b", work, re.I):
        return {}
    names = []
    for title in detail.get("attachment_names") or []:
        if not isinstance(title, str):
            return {}
        stem = title.rsplit(".", 1)[0]
        match = (re.search(r"(?:^|[_ ])subcontract agreement[- ][^_]+_([^_]+?)(?:_signed(?: \(\d+\))?)?$",
                           stem, re.I)
                 or re.match(r"^([A-Za-z][A-Za-z '&.-]{3,65}?)\s+(?:\d{1,2}[.-]\d{1,2}[.-]\d{2,4}|\d{8})\b", stem)
                 or re.search(r" - pre[- ]con - ([^_]+?) - [^-]+ - (?:rec[ei]{2}pt|invoice)\b", stem, re.I))
        if match:
            names.append(match[1].strip())
    statement = (re.fullmatch(r"(?:[A-Za-z]+ \d{4} )?([A-Za-z &'.-]+) usage (?:&|and) billing", work.strip(), re.I)
                 or re.fullmatch(r"(?:just )?for record(?: only)?[.\s-]+([a-z &'.-]+?)"
                                 r"(?: materials?(?:, \d+ receipts? (?:are )?missing\.?(?:\s*\([\d.]+\))?)?)?", work.strip(), re.I))
    if statement:
        names.append(statement[1].strip())
    found = {}
    for name in names:
        if len(name) < 5 or non_supplier_label(name):
            return {}
        match = resolver.resolve(name)
        if match.state != "confirmed" or not match.vendor_id:
            return {}
        core = re.sub(r"\s*\([^()]+\)\s*$", "", match.vendor_name)
        words = [w for w in _name_words(core) if w not in _LEGAL]
        literal = getattr(getattr(resolver, "index", None), "by_name_lower", {})
        if _name_key(name) not in literal and "".join(_name_words(name)) != "".join(words):
            return {}
        found[_name_key(match.vendor_name)] = match.vendor_name
    return found


def _invoice_suppliers(bound, resolver):
    """Read only role-bound or corroborated supplier lines from authenticated details."""
    if not bound.native_instance or bound.reasons or not bound.structured_details or resolver is None:
        return {}, False
    from costflow.project_map import _name_key, non_supplier_label

    observations = {}
    complete = True
    for detail in bound.structured_details:
        if not isinstance(detail, dict):
            return {}, False
        found = {}
        header = detail.get("header_text") or {}
        fields = [detail.get("project"), detail.get("work_description")]
        if isinstance(header, dict):
            fields.extend(value for key, value in header.items() if str(key).strip().casefold() == "reason for payment")
        for field in fields:
            lines = [line.strip() for line in str(field or "").splitlines() if line.strip()]
            if not lines:
                continue
            invoice_context = any(_INVOICE_LINE.match(line) for line in lines)
            for i, line in enumerate(lines):
                explicit = _PAY_TO_LINE.fullmatch(line)
                recorded = _recorded_payee(line, resolver) if i == 0 and field == detail.get("work_description") else ""
                label = explicit[1].strip() if explicit else recorded or line
                if (not label or len(label) > 150 or non_supplier_label(label) or _OTHER_PARTY.match(label)
                        or _INVOICE_LINE.match(label) or _project_used_as_supplier(label, bound)
                        or re.search(r"[:：@\n]|https?://", label, re.I)):
                    continue
                if not explicit and not recorded:
                    # Issuer at top, or directly below a job address/payment header.
                    after_context = (i == 1 and (non_supplier_label(lines[0]) or _project_used_as_supplier(lines[0], bound)
                                                  or re.match(r"^\d+(?:\.\d+)?\s*%", lines[0])))
                    named_crew = bool(after_context and re.fullmatch(r"[\u3400-\u9fff]{2,25}(?:工队|施工队)", label))
                    if not named_crew:
                        if not invoice_context or not (i == 0 or after_context):
                            continue
                        contact = re.sub(r"\s+\([^()]+\)$", "", label)
                        literal_names = getattr(getattr(resolver, "index", None), "by_name_lower", {})
                        match = resolver.resolve(label)
                        # Some invoices give a trade name followed by its named contact.
                        issuer, dash, person = label.partition(" - ")
                        issuer_contact = (dash and _name_key(person) in literal_names
                            and re.fullmatch(r"[^\W\d_]+(?:[ '-][^\W\d_]+){1,4}", person)
                            and re.search(r"\b(?:electrical|construction|builders?|plumbing|roofing|engineering)\b",
                                          issuer, re.I))
                        legal_name = re.fullmatch(r"[\w '&.,’()/-]+\b(?:inc\.?|llc\.?|corp\.?|ltd\.?|incorporated)", label, re.I)
                        if not (_name_key(label) in literal_names or _name_key(contact) in literal_names
                                or match.state == "confirmed" and match.method in {"exact_name", "normalized"}
                                or legal_name or issuer_contact):
                            continue
                found[_name_key(label)] = label
        if not found and len(bound.structured_details) == 1:
            found = _document_merchant(detail, resolver)
        if len(found) != 1:
            complete = False
        observations.update(found)
    return observations, complete


def invoice_supplier_name(bound, resolver):
    observations, complete = _invoice_suppliers(bound, resolver)
    return next(iter(observations.values())) if complete and len(observations) == 1 else ""


def _declared_legacy_recipient(source, bound):
    """Read an explicitly labelled recipient in a verified single-item legacy form."""
    if (bound.reasons or bound.native_instance or source.get("source_key") not in {"payment_lark", "speed_lark"}
            or "|" in str(source.get("flow_split_amount") or "")):
        return ""
    from costflow.project_map import _name_key, non_supplier_label

    names = {}
    for field in ("desc_reason", "desc_details", "remark"):
        for line in str(source.get(field) or "").splitlines():
            if match := _PAY_TO_LINE.fullmatch(line.strip()):
                name = match[1].strip()
                if (not non_supplier_label(name) and not _project_used_as_supplier(name, bound)
                        and len(name) <= 150 and not re.search(r"[:：@|]|https?://", name, re.I)):
                    names[_name_key(name)] = name
    return next(iter(names.values())) if len(names) == 1 else ""


def observed_payment_recipient(source):
    """Recover a recipient's display name without asserting a contract supplier."""
    from costflow.project_map import non_supplier_label

    if source.get("source_key") != "payment_lark":
        return ""
    bound = bind_original_form_input(source)
    if not bound.native_instance or bound.reasons:
        return ""
    raw = source.get("raw_json") or {}
    if isinstance(raw, str):
        raw = json.loads(raw)
    packet = source.get("original_form") or raw.get("_original_form", {})
    name = str(source.get("observed_payment_recipient") or packet.get("observed_payment_recipient") or "").strip()
    if (len(name) > 150 or non_supplier_label(name) or _project_used_as_supplier(name, bound)
            or re.fullmatch(r"(?i)(?:see attached|[a-z]{0,8}test|x{2,})[.! ]*", name)):
        return ""
    return name


def _name_words(name):
    return re.findall(r"[^\W_]+", str(name or "").casefold())


_US_JURISDICTIONS = frozenset(
    "Alabama|Alaska|Arizona|Arkansas|California|Colorado|Connecticut|Delaware|District of Columbia|"
    "Florida|Georgia|Hawaii|Idaho|Illinois|Indiana|Iowa|Kansas|Kentucky|Louisiana|Maine|Maryland|"
    "Massachusetts|Michigan|Minnesota|Mississippi|Missouri|Montana|Nebraska|Nevada|New Hampshire|"
    "New Jersey|New Mexico|New York|North Carolina|North Dakota|Ohio|Oklahoma|Oregon|Pennsylvania|"
    "Rhode Island|South Carolina|South Dakota|Tennessee|Texas|Utah|Vermont|Virginia|Washington|"
    "West Virginia|Wisconsin|Wyoming".casefold().split("|")
)


def _registered_name(name):
    # "Inc., a California corporation" repeats the legal form after the name.
    # The jurisdiction clause corroborates the name only with the same legal form.
    match = re.fullmatch(
        r"(.+?\b(inc(?:orporated)?|corp(?:oration)?|llc))\.?[,\s]+an?\s+([a-z ]+?)\s+"
        r"(corporation|limited liability company)\.?",
        str(name or "").strip(), re.I,
    )
    if (match and match[3].casefold() in _US_JURISDICTIONS
            and (match[2].casefold() == "llc") == (match[4].casefold() == "limited liability company")):
        return match[1]
    return name


def _equivalent_linked_organizations(short, full):
    from costflow.services.supplier_identity import _LEGAL, _SUPPLIER_WORDS, _supplier_form

    short, full = _registered_name(short), _registered_name(full)
    left, right = _supplier_form(short), _supplier_form(full)
    if (not (left.business and right.business) or left.compound or right.compound
            or left.legal and right.legal and left.legal != right.legal):
        return False

    def organization_words(name):
        return tuple(_SUPPLIER_WORDS.get(word, word) for word in _name_words(name) if word not in _LEGAL)

    return organization_words(short) == organization_words(full)


def _linked_expands_name(short, full):
    """The approved link supplies the missing words. The name itself cannot select a link."""
    from costflow.services.supplier_identity import _supplier_form

    a, b = _name_words(short), _name_words(full)
    if not a or not b:
        return False
    if a == b or _equivalent_linked_organizations(short, full):
        return True
    left, right = _supplier_form(short), _supplier_form(full)
    if left.legal and right.legal and left.legal != right.legal:
        return False
    if a[0] != b[0] or a[0] in {"a", "an", "the", "city", "county", "department", "inc", "llc"}:
        return False
    if len(a) <= len(b) and a == b[:len(a)]:
        return True
    if len(a) < 2 or len(a) > len(b) or a[-1] != b[-1]:
        return False
    middle = iter(b[1:-1])
    return all(any(token == word or len(token) == 1 and word.startswith(token) for word in middle)
               for token in a[1:-1])


def _short_merchant(name, linked, bound, resolver):
    """Require the full merchant on this form, or one corroborated onboarding typo."""
    from costflow.services.supplier_identity import _one_typo, _supplier_form

    words = _name_words(name)
    if not words or len(words) > 2 or len(words[0]) < 3 or not resolver:
        return ""
    registered = getattr(resolver, "standard_vendor_ids", ())
    if not registered:
        return ""
    candidates = set()
    if linked:
        full = _name_words(linked)
        if (len(words) == 1 and len(words[0]) >= 7 and len(full) >= 2
                and full[0] != words[0] and _one_typo(words[0], full[0])):
            candidates.add(" ".join([words[0], *full[1:]]))
    else:
        for item in bound.structured_details or ():
            if not isinstance(item, dict):
                continue
            for line in str(item.get("work_description") or "").splitlines():
                text = re.sub(r"\s+review\s*$", "", line.strip(), flags=re.I)
                tokens = _name_words(text)
                if len(tokens) > len(words) and tokens[:len(words)] == words:
                    candidates.add(text)
    if len(candidates) != 1:
        return ""
    candidate = candidates.pop()
    target = resolver.resolve(candidate)
    if (target.vendor_id not in registered or target.state != "confirmed" or not _supplier_form(candidate).business
            or _name_words(target.vendor_name) != _name_words(candidate)):
        return ""
    direct = resolver.resolve(name)
    if direct.vendor_id in registered and direct.vendor_id != target.vendor_id:
        return ""
    return target.vendor_name


def _bound_supplier_fallback(source, bound, resolver, name=""):
    from costflow.project_map import non_supplier_label

    linked = str(source.get("linked_supplier_name") or "").strip()
    if (bound.reasons or not bound.native_instance or source.get("source_key") not in {"speed_lark", "payment_lark"}
            or linked and (non_supplier_label(linked) or _project_used_as_supplier(linked, bound))):
        return name or invoice_supplier_name(bound, resolver)
    if name:
        linked = _short_merchant(name, linked, bound, resolver) or linked
    if not linked:
        return name or invoice_supplier_name(bound, resolver)
    if (name and not _linked_expands_name(name, linked)
            or any(re.search(r"\breimburs(?:e|ed|ement|ements|ing)\b|报销", str(value or ""), re.I)
                   for row in bound.structured_details if isinstance(row, dict)
                   for value in (row.get("project"), row.get("work_description"), row.get("header_text")))):
        return name
    observations, _ = _invoice_suppliers(bound, resolver)
    if any(not _linked_expands_name(issuer, linked) for issuer in observations.values()):
        return name
    if name != linked and resolver is not None and name and _equivalent_linked_organizations(name, linked):
        source_match = resolver.resolve(name)
        linked_match = resolver.resolve(linked)
        standard_ids = getattr(resolver, "standard_vendor_ids", None)
        if (source_match.state == "confirmed" and source_match.vendor_id
                and (standard_ids is None or source_match.vendor_id in standard_ids)
                and source_match.vendor_id != linked_match.vendor_id):
            return name
    return linked


def observed_supplier_name(source, resolver):
    """Prefer the actual recipient and consult native evidence for an invalid entry."""
    from costflow.project_map import non_supplier_label

    name = source_supplier_name(source)
    if source.get("source_key") in {"payment_lark", "speed_lark"}:
        # Recover an invalid field, disambiguate a short address, or validate a linked abbreviation.
        if (source.get("linked_supplier_name") or non_supplier_label(name)
                or re.match(r"^\s*\d+\s+", str(name or "")) or len(_name_words(name)) <= 2):
            bound = bind_original_form_input(source)
            if non_supplier_label(name) or _project_used_as_supplier(name, bound):
                supplier = bound.contract_supplier
                if supplier and not non_supplier_label(supplier) and not _project_used_as_supplier(supplier, bound):
                    return _bound_supplier_fallback(source, bound, resolver, supplier)
                return _bound_supplier_fallback(source, bound, resolver) or _declared_legacy_recipient(source, bound)
            return _bound_supplier_fallback(source, bound, resolver, name)
    if non_supplier_label(name) and not _numeric_merchant(source, name):
        return ""
    if source.get("source_key") == "ramp" and resolver is not None:
        from .ramp_supplier_evidence import ramp_observed_supplier

        return ramp_observed_supplier(source, resolver, name)
    return name


def source_form_flow_result(source, *, project_resolver, vendor_resolver, code_index):
    """Use original observations, never old generated split rows or manual totals.

    A Lark cache is accepted only for its exact source identity and a unique
    request binding established over the complete source capture. API-only rows
    do not create new flows. Invalid evidence retains a pending original total.
    """
    original = deepcopy(source)
    bound = bind_original_form_input(source)
    if bound.reasons:
        return SourceFlowResult(bound.source_identity, bound.total_minor, (), bound.reasons, original, ())
    supplier = bound.contract_supplier
    if bound.native_instance:
        from costflow.project_map import non_supplier_label

        if non_supplier_label(supplier) or _project_used_as_supplier(supplier, bound):
            supplier = _bound_supplier_fallback(source, bound, vendor_resolver)
        elif source.get("linked_supplier_name") or len(_name_words(supplier)) <= 2:
            supplier = _bound_supplier_fallback(source, bound, vendor_resolver, supplier)
    result = adapt_source_transaction(
        bound.normalized_source,
        project_resolver=project_resolver,
        vendor_resolver=vendor_resolver,
        code_index=code_index,
        structured_details=bound.structured_details,
        contract_supplier=supplier,
        native_instance=bound.native_instance,
    )
    return replace(
        result,
        raw_source=original,
        diagnostics=tuple(dict.fromkeys((*result.diagnostics, *bound.diagnostics))),
    )
