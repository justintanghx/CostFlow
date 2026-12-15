"""Construction subjects of one billed item, independent of the budget matcher."""

from __future__ import annotations

import re
from functools import lru_cache

from .cost_code_utils import _label, exact_cost_code_entry, mixed_expense_text, normalise_cost_code

# Retired expense selectors can have a different hierarchy from the budget.
# Require a matching trade, and use an active target only. No prefix fallback
# for arbitrary old codes (in particular asset and engineering selections).
_RETIRED = {
    "06-43": (r"stairs?|railings?", "06-43", False),
    "07-84": (r"firestopping|fire stopping|fire caulking", "07-84", False),
    "09-24": (r"stucco", "07-24", True),
    "22-41": (r"plumbing fixtures?", "22-01", True),
    "31-25": (r"erosion|swppp", "01-57", True),
    "31-23": (r"excavation and fill", "31-23", False),
    "32-17": (r"driveway approach", "32-17", False),
    "12-93": (r"outdoor furniture", "12-93", False),
}


def revised_selection(token, value, work, index):
    """Apply explicit migrations and narrow, verifiable exceptions to broad old selections."""
    if not re.fullmatch(r"\d\d-\d\d-\d{4}|0\d\d-\d{4}|04-1400", token):
        return ""
    code = normalise_cost_code(token)
    target = ""
    if code[:5] in _RETIRED:
        words, family, retain_kind = _RETIRED[code[:5]]
        if (code[-4:] in {"0000", "0010", "0020", "0030", "0013"}
                and re.search(rf"\b(?:{words})\b", _label(value))
                and (code[:5] != family or not exact_cost_code_entry(code, index))):
            target = family + "-" + (code[-4:] if retain_kind else "0000")
    elif code == "08-40-0000" and not exact_cost_code_entry(code, index):
        if re.search(r"\b(?:storefronts?|curtain walls?)\b", _label(value)):
            # A curtain wall is an opening assembly, not a fabric blind.
            target = "08-00-0000"
            if re.search(r"\b(?:blackout curtains?|curtain rods?|window blinds?)\b", _label(work)):
                target = "11-42-0020"
    elif code == "10-55-0016" and "mail collection boxes" in _label(value):
        target = "10-15-0000"
    elif code == "11-30-0014" and "washer" in _label(value):
        target = "11-31-0020"
    elif code in {"04-1400", "33-70-0000", "01-21-0018", "01-30-0030", "01-74-0019"}:
        subject = (_purchased_material(work, index) if token == "04-1400" else expense_subject(work, index))
        if (code == "04-1400" and subject.endswith("-0020")
                or code == "33-70-0000" and subject == "01-51-0013"
                or code in {"01-21-0018", "01-30-0030"} and subject == "01-45-0030"
                or code == "01-74-0019" and subject == "01-52-0019"):
            target = subject
    return target if target and exact_cost_code_entry(target, index) is not None else ""


def _purchased_material(work, index):
    """A product may precede its use and the company it was bought for."""
    item = re.sub(r"\s+for\s+[\w&. ]{2,86}\s+(?:llc|inc|corp)\.?\s*$", "", str(work or ""), flags=re.I)
    if re.search(r"\b(?:and|or|with|plus)\b|[&+]", item, re.I):
        # A purchase category is often prepended by the card provider.
        item = re.sub(r"^.*?\b(?:meal expense|construction cost|reimbursable expenses)\s+", "", item, flags=re.I)
    if re.search(r"\b(?:and|or|with|plus)\b|[&+]", item, re.I):
        return ""
    if re.search(r"\bjunction box(?:es)?\b", item, re.I):
        # A box feeding a cabinet light is a wiring component. Service
        # entrances, photovoltaic systems and EV charging have separate scopes.
        if re.search(r"\b(?:underground|utility|service|solar|pv|ev|charger|street)\b", item, re.I):
            return ""
        item = re.sub(r"\s+for\s+[\w ]+$", "", item, flags=re.I)
        item = re.sub(r"\bjunction box(?:es)?\b", "rough electrical", item, flags=re.I)
    return expense_subject(item, index, kinds=("Material",))


# These are object and service phrases, not supplier aliases. Where the object
# alone does not establish which type was billed, keep the trade-level choice.
_PHRASES = {
    "01-45-0030": r"(?:structural|rebar|field welding|shear wall(?: nailing)?|hold ?downs?|reinforcing steel|foundation bolt) inspections?",
    "01-45-0020": r"soils? testing",
    "01-45-0040": r"(?:roof|waterproofing) (?:leak )?testing",
    "01-45-0050": r"hers (?:rat(?:er|ing)|test(?:ing)?|verification|certification)",
    "01-45-0070": r"concrete (?:compression )?testing",
    "01-45-0080": r"civil inspection",
    "01-45-0060": r"landscape inspection",
    "01-45-0010": r"architectural inspection",
    "01-51-0013": r"temp(?:orary)? (?:electric )?(?:power(?: pole)?|poles?)(?: combo)?(?: rental| service| installation| connection)?",
    "01-52-0019": r"(?:portable|temp(?:orary)?|job ?site) toilets?|porta (?:potty|potties|john)|toilet (?:combo )?rental",
    "01-56-0000": r"temp(?:orary)? fenc(?:e|ing)|fence rental",
    "01-57-0000": r"swppp|erosion (?:and sediment(?:ation)? )?control(?:s)?",
    "01-71-0000": r"(?:construction|survey|building|foundation) staking",
    "01-74-0011": r"rough (?:cleaning|clean ?up)",
    "01-74-0012": r"(?:final|(?:post|after) construction) (?:deep )?(?:cleaning|clean ?up)",
    "01-74-0013": r"street (?:sweeping|cleaning)",
    "01-74-0019": (r"(?:waste|trash|garbage|debris|rubbish|junk) (?:management|removal|disposal|hauling|collection|pickup|dumping)"
                   r"|(?:haul(?:ing)? away|remov(?:e|al of)) (?:construction )?(?:debris|trash|garbage|junk)"
                   r"|(?:dumpster|debris box|roll off bin) (?:rental|delivery|pickup|swap|service|exchange|bin)"
                   r"|landfill (?:fees?|charges?|disposal)|dump(?:ing)? (?:fees?|charges?)"),
    "02-40-0000": r"demolition|demo work",
    "02-60-0000": r"asbestos (?:removal|abatement)",
    "03-31-0000": r"slab on grade",
    "04-42-0000": r"stone veneer",
    "04-43-0000": r"(?:natural|cut|exterior|building|stacked) stone|stone (?:slabs?|materials?|assemblies)",
    "05-12-0000": r"structural steel",
    "06-10-0000": r"rough carpentry",
    "06-11-0000": r"(?:wood |wall |house )?framing",
    "06-17-0000": r"(?:roof |wood )?truss(?:es)?",
    "06-20-0000": r"finish carpentry|baseboards?",
    "06-43-0000": r"(?:wood |wooden )?stairs?|stair (?:treads?|railings?|systems?|accessories)",
    "07-10-0000": r"water ?proofing",
    "07-21-0000": r"insulation",
    "07-24-0000": r"stucco",
    "07-40-0000": (r"roofing|roof (?:installation|replacement|repair|shingles?|tiles?|leak service)"
                   r"|repair(?:ed|ing)? (?:the )?roof leak"),
    "07-46-0000": r"siding",
    "07-84-0000": r"fire ?stopping|fire (?:barrier|caulking)",
    "08-10-0000": r"(?:(?:exterior|interior|front|entry|patio) )?doors?",
    "08-11-0000": r"garage doors?",
    "08-17-0000": r"sliding (?:glass )?doors?",
    "08-50-0000": r"windows?",
    "08-60-0000": r"skylights?",
    "08-70-0000": r"(?:window|door) (?:privacy )?(?:hardware|knobs?|locksets?|locks?|handles?|hinges?)",
    "08-80-0000": r"glazing|shower (?:glass|doors?|enclosures?)|glass shower doors?",
    "09-29-0000": r"drywall|sheet ?rock|gypsum board",
    "09-30-0000": r"tiles?|tiling",
    "09-60-0000": r"flooring|hardwood floors?|carpet(?:ing)?|vinyl plank",
    "09-90-0000": r"painting|(?:exterior|interior|wall) paint",
    "10-14-0000": r"job ?site signs?|(?:project|site|safety|construction) signage|construction signs?",
    "10-15-0000": r"mail ?boxes|mail ?box",
    "11-31-0000": r"appliances?|refrigerators?|dishwashers?|microwave(?: oven)?s?|ovens?|range hoods?",
    "11-42-0000": r"(?:window|blackout) (?:blinds?|coverings?|curtains?|shades?)|curtain rods?",
    "12-30-0000": r"(?:kitchen |bathroom )?cabinets?|cabinetry|bathroom vanit(?:y|ies)",
    "12-31-0000": r"closets?",
    "12-36-0000": r"counter ?tops?",
    "14-80-0000": r"scaffold(?:s|ing)?",
    "21-13-0000": r"fire sprinklers?",
    "21-14-0000": r"fire alarms?",
    "22-01-0000": r"(?:kitchen |bathroom )?faucets?|shower (?:systems?|heads?|faucets?)|plumbing fixtures?|finish plumbing|bath ?tubs?|(?:kitchen |bathroom )?sinks?",
    "22-05-0000": r"rough plumbing",
    "25-31-0000": r"smart home systems?",
    "26-05-0000": r"rough electrical",
    "26-08-0000": r"finish electrical|light fixtures?|pendant lights?|ceiling lights?|chandeliers?",
    "26-32-0000": r"solar panels?",
    "31-13-0013": r"tree (?:removal|stump removal)|(?:remov(?:e|ing|al of)|cut down) (?:the )?trees?(?= number|$)",
    "31-22-0000": r"(?:lot |site )?grading",
    "31-23-0000": r"excavation",
    "32-17-0000": r"driveway approach",
    "32-32-0000": r"retaining walls?",
    "32-80-0000": r"irrigation",
    "32-90-0000": r"planting|sod installation",
    "33-30-0000": r"(?:main |sanitary )?sewer lateral (?:replacement|repair)",
    "33-40-0000": r"storm drain(?:age)? (?:pipes?|systems?|utilities|installation)",
}
_TERMS = [(key, re.compile(rf"\b(?:{pattern})\b")) for key, pattern in _PHRASES.items()]
_EXCLUDED = re.compile(
    r"\b(?:no|not|without|exclud\w*|except|permit|quotation|estimate only|budget|settlement|insurance|"
    r"bank account|debit|credit account|accounts payable|loan|realtor|marketing|listing|advertising|"
    r"software|office cleaning|rent reimbursement|security deposit|franchise tax|legal fee)\b"
)
_BUSINESS = re.compile(r"\b(?:inc|llc|ltd|co|corp|company|supply|wholesale|distributors?|warehouse)\b")
_CONFLICT = re.compile(
    r"\b(?:transfer of|moving|clean(?:ing)? (?:windows?|glass)|(?:glass|window|door) cleaning|"
    r"carpet cleaning|yard cleaning|weed removal|wine rack|stairs glass|"
    r"(?:parts?|equipment) and labo[u]?r|heating repair|"
    r"forklift|mold|unclog\w*|water heater|exhaust fan|hardscape|demolition and|"
    r"combo (?:unit|package)|(?:temp|temporary) pole (?:and )?toilet|"
    r"(?:labor|labour) [\d ]+and materials?|(?:phone|laptop|computer|monitor) screen)\b"
)
_SERVICE = re.compile(r"\b(?:pay(?:ing|ment)?|installation|install|materials?|labor|labour|subcontractor|work|"
                      r"replacement|purchase|services?|rental|delivery|repair(?:ed|ing)?|invoice|deposit|refund|ordered|cost)\b")


def excludes_expense_inference(work, reason="", supplier=""):
    """A rejected item must not get another guess from the general text matcher."""
    words = _label(str(work or "") + "\n" + str(reason or ""))
    words = re.sub(r"\b(?:inv|invoice|order|po|ref) no \d+\b", " ", words)
    if _CONFLICT.search(words) or re.search(
        r"\b(?:no(?! \d)|not|without|excluding|except|debit account|accounts payable|bank account)\b", words
    ):
        return True
    if supplier and words and words == _label(supplier):
        return True
    return False


@lru_cache(maxsize=8192)
def _subjects(words):
    # Containment matters: "garage door" and "door" refer to one object.
    found = [(m.start(), m.end(), code) for code, term in _TERMS for m in term.finditer(words)]
    return frozenset(code for start, end, code in found
                     if not any(a <= start and b >= end and (a, b) != (start, end) for a, b, _ in found))


def _kind_code(subject, kinds, index):
    if not subject.endswith("-0000") or not kinds:
        return subject
    if len(kinds) != 1:
        return ""
    kind = next(iter(kinds))
    # A materials suffix cannot be synthesized for sections that do not have it.
    expected = {"material": "0020", "labor": "0010", "subcontractor": "0030"}[kind]
    child = subject[:6] + expected
    entry = exact_cost_code_entry(child, index)
    description = _label(getattr(entry, "description", ""))
    return child if entry and kind in description.split() else subject


def expense_subject(work, index, *, kinds=(), supplier="", reason="", attachments=()):
    """Return only an unambiguous subject in this item's scope and live dictionary."""
    if not index:
        return ""
    text = "\n".join(dict.fromkeys(v.strip() for v in (str(work or ""), str(reason or "")) if v.strip()))
    if not text or len(text) > 6000 or excludes_expense_inference(text, supplier=supplier):
        return ""
    # A quoted total and a payment against it are not two trades. Remove
    # only standalone summary lines, never amounts next to actual work.
    text = re.sub(r"(?im)^[ \t]*(?:(?:contract|invoice) amount|total|half payment)[ \t:]*"
                  r"\$?[ \t]*(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d{2})?[ \t\r]*$", "", text)
    if re.fullmatch(r"(?:purpose )?shared fence replacement (?:cost shared with the neighbor )?total [\d ]+"
                    r"neighbor (?:already )?paid (?:half|[\d ]+) (?:remaining|balance) [\d ]+", _label(text)):
        text = "shared fence replacement"
    if mixed_expense_text(text):
        return ""
    merchant = _label(supplier).replace("_", " ")
    found = set()
    kinds = {_label(v) for v in kinds if isinstance(v, str)} & {"labor", "material", "subcontractor"}
    unclassified_work = False
    # A line break in a trade name or after a site label is common on
    # payment forms. Do not concatenate unrelated invoice lines.
    text = re.sub(r"(?i)\b(asbestos|hers|concrete|soil|soils|roof|final)[ \t]*[\r\n]+[ \t]*"
                  r"(?=abatement\b|testing\b|test\b|repair\b|cleaning\b|replacement\b)", r"\1 ", text)
    for part in text.splitlines():
        # Strip only a leading job address with an explicit separator.
        part = re.sub(r"(?i)^\s*\d{1,6}\s+[a-z0-9 .'-]{2,52}\s+"
                      r"(?:dr|ct|rd|st|ave|blvd|ln|way|pl|street|avenue|drive|road)\.?\s+[-–:]\s+", "", part)
        line = _label(part.replace("_", " ")).strip()
        if not line or line in {"n a", "na"}:
            continue
        if _EXCLUDED.search(line):
            return ""
        if merchant and len(merchant) > 2:
            line = re.sub(rf"\b{re.escape(merchant)}\b", " ", line).strip()
        if not line or _BUSINESS.search(line):
            continue
        if re.fullmatch(r"remove trees? (?:number )?\d+(?: (?:and )?\d+)*", line):
            line = "tree removal"
        line = re.sub(r"\b(?:for records? only|for payment|add on|purpose|review)\b", " ", line)
        line = re.sub(r"\b(?:inv|est|s|in|so|po|svc?inv|wo|invoice number)?\s*\d+\b", " ", line)
        line = " ".join(line.split())
        if re.fullmatch(r"(?:to )?replace (?:the )?main sewer lateral from (?:the )?(?:left |right )?"
                        r"side of the house (?:all the way )?to the property line", line):
            line = "sewer lateral replacement"
        if not line or re.search(r"\b(?:st|ave|avenue|drive|road|ln|rd|ct|dr|blvd|way|street)\b", line):
            continue
        if re.fullmatch(r"(?:purpose )?concrete haul away and dump fees?", line):
            line = "dump fee"
        if re.fullmatch(r"(?:hvac|air conditioning|ac) repair(?: service)?", line):
            found.add("23-00-0000")
            continue
        if re.fullmatch(r"(?:shared )?fence replacement(?: cost shared with the neighbor)?", line):
            found.add("32-36-0000")
            continue
        if re.search(r"\b(?:demo|plumbing|electrical|concrete(?! (?:compression )?testing)|landscaping|hvac|toilets?|fence)\b", line):
            if not re.search(r"\b(?:rough|finish) (?:electrical|plumbing)|plumbing fixtures?"
                             r"|\b(?:temporary|temp|portable|job site) toilets?|\btoilet rental|\bfence rental\b", line):
                return ""
        hits = _subjects(line)
        if not hits and line in {"stone", "stone purchase", "purchase of stone"} and kinds == {"material"}:
            hits = {"04-43-0000"}
        if not hits:
            if re.search(r"\b(?:install|excavate|haul away|remove|repair|replace)\b", line):
                unclassified_work = True
            continue
        if len(hits) > 1:
            return ""
        code = next(iter(hits))
        if code.endswith("-0000") and (len(line.split()) > 14 or not _SERVICE.search(line) and len(line.split()) > 4):
            continue
        if (re.search(r"\b(?:design|inspection|engineering|consulting|estimate|rent|fee|payment processing)\b", line)
                and code.endswith("-0000") and not re.fullmatch("roof leak service call fee", line)):
            continue
        found.add(code)
        kinds.update(set(line.split()) & {"labor", "material", "subcontractor"})
        if re.search(r"\b(?:purchase|purchased|ordered|bought)\b", line) and not re.search(
                r"\b(?:install\w*|repair|labor|subcontractor|service|rental)\b", line):
            kinds.add("material")
    if unclassified_work:
        return ""
    if not found:
        # File names may corroborate a specialty only for a real billing line.
        # A generic merchant, invoice number or file name alone is insufficient.
        words = _label(text)
        if not re.search(r"\b(?:payment|invoice|inv|review|rental|reimbursement|fees?)\b", words):
            return ""
        filenames = [_label(re.sub(r"[_\-]", " ", str(v))) for v in attachments or ()]
        vendor_terms = _subjects(merchant)
        file_terms = {c for name in filenames if not _EXCLUDED.search(name)
                      for c in _subjects(name.replace(merchant, " ") if merchant else name)}
        if len(file_terms) == 1 and file_terms == vendor_terms:
            found.update(file_terms)
        elif (re.search(r"\b(?:landfill|recycling|dumpsters?|refuse|waste disposal)\b", merchant)
              and re.search(r"\b(?:dumpsters?|recycling|landfill|trash|debris|waste disposal)\b",
                            " ".join([words, *filenames]))
              and not re.search(r"\b(?:toilets?|fence|rental equipment|portable|combo|scrap|buyback)\b", words)):
            found.add("01-74-0019")
    if len(found) != 1 or len(kinds) > 1:
        return ""
    code = _kind_code(found.pop(), kinds, index)
    return code if exact_cost_code_entry(code, index) is not None else ""
