"""Extract site evidence from one source field at a time."""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, replace
from difflib import SequenceMatcher

SUFFIXES = {
    "avenue": "ave",
    "av": "ave",
    "boulevard": "blvd",
    "blv": "blvd",
    "circle": "cir",
    "common": "cmn",
    "court": "ct",
    "drive": "dr",
    "drv": "dr",
    "lane": "ln",
    "parkway": "pkwy",
    "place": "pl",
    "road": "rd",
    "street": "st",
    "str": "st",
    "terrace": "ter",
    "loop": "loop",
    "expressway": "expy",
    "crossing": "xing",
    "ridge": "rdg",
    "trace": "trce",
    "terr": "ter",
    "plaza": "plz",
    "highlands": "hlds",
    "trail": "trl",
    "highway": "hwy",
    "way": "way",
    "wy": "way",
    "square": "sq",
}
SUFFIXES.update({short: short for short in tuple(SUFFIXES.values())})
DIRECTIONS = dict(
    zip(
        "north south east west northeast northwest southeast southwest".split(),
        "n s e w ne nw se sw".split(),
        strict=True,
    )
)
DIRECTIONS.update({short: short for short in tuple(DIRECTIONS.values())})
WORD = r"(?:[^\W\d_]+(?:['’-][^\W\d_]+)*|\d+(?:st|nd|rd|th))"
DOOR = r"\d{1,6}[a-z]?(?:[-/]\d{1,5}[a-z]?)?"
SUFFIX = "(?:" + "|".join(sorted(SUFFIXES, key=len, reverse=True)) + ")"
START = r"(?<![\w$#.,/:-])"
ADDRESS = re.compile(
    START + rf"(?P<door>{DOOR})\s+(?P<street>(?:{WORD}\.?\s+){{1,5}}?)(?P<suffix>{SUFFIX})\b", re.I
)
SHORT = re.compile(rf"^(?P<door>{DOOR})\s+(?P<street>{WORD}(?:\s+{WORD}){{0,5}})$", re.I)
WORK_INSTRUCTION = re.compile(r"\s+(?:fix|repair|replace|install|remove)\s+(?=[^\W\d_])", re.I)
UNIT = re.compile(
    r"^\s*[,;(]?\s*[-]?\s*(?P<kind>lots?|units?|suite|ste|apt|apartment|#)(?!s\b)\s*#?\s*(?P<number>[a-z]?\d+[a-z]?|[a-z])\b",
    re.I,
)
NEXT_PART = re.compile(
    r"^\s*(?:,|&|and|/)\s*(?:(lot|unit|suite|apt)\s*#?\s*)?([a-z]?\d+[a-z]?)\b(?=\s*(?:$|,|&|and\b|/|;))",
    re.I,
)
LOCALITY = re.compile(
    r"^\s*,?\s*([a-z]+(?:\s+[a-z]+){0,3}?)\s*,\s*([a-z]{2})\b(?:\s*,?\s*\d{5}\b)?|^\s*,?\s*([a-z]+(?:\s+[a-z]+){0,3}?)\s+(?:CA\s+)?\d{5}\b",
    re.I,
)
SITE = re.compile(
    rf"^(?:{WORD}\s+){{1,4}}(?:warehouse|showroom|campus|townhomes|subdivision|yard|mall|commons|plaza|apartments|estates)$",
    re.I,
)
LABELED = re.compile(
    r"(?:^|\b)(?:project(?: name)?|job\s*site|property(?: address)?|work\s*site|site address)\s*[:=]\s*",
    re.I,
)
WRONG_ADDRESS = re.compile(
    r"\b(?:check|cheque)\s+(?:payment|mailing|delivery)\s+(?:details|instructions|address)\b"
    r"|\b(?:payment|remittance)\s+(?:address|instructions)\s*[:#]"
    r"|"
    r"\b(?:supplier|vendor|billing|mailing|registered|remit(?:tance)?|payee|office)\s+(?:registered\s+)?address\b"
    r"|\b(?:bill|remit|mail|send)\s+(?:(?:the\s+)?(?:checks?|cheques?|payments?)\s+)?to\b"
    r"|\b(?:checks?|cheques?)\s+payable\s+to\b|\b(?:budget reference|reference budget)\s*[:#]",
    re.I,
)
NON_SITE = re.compile(
    r"\b(?:invoice|receipts?|rcpts?|budget|amount|payment|balance|salary|payroll|reimbursement|stipend|hours?|days?|dollars?|usd|sqft|sf|square feet|commission|bonus|mileage|per diem|tax|bathroom|kitchen|drywall|framing|refund|install(?:ation)?|repair|concrete|contractor|plumbing|delivery|story|stories|lumber|hours?|sides?|sheets?|sets?|sessions?|pieces?|pcs|inspection|install|build|approved|labor|materials?|work(?:ing)?|phase|months?|weeks?|years?|feet|ft|links?|report|rent|deposit|per|at|for|units?\s+of)\b",
    re.I,
)
DOC_NUMBER = re.compile(
    r"(?:\b(?:invoice|inv|order|receipt|rcpt|budget|po|check|amount|date)\s*(?:id|no\.?|number)?\s*[#:=-]?\s*|\$\s*)$",
    re.I,
)
SPLIT = re.compile(
    rf"[\n;|，；]+|\s+/\s+|\s+(?:and|&)\s+(?=\d+\s+\D)"
    rf"|(?:,(?=\s)|(?<!\d),)\s*(?={DOOR}\s+{WORD}\b)", re.I,
)
UNIT_AFTER_CITY = re.compile(r"^\s*[,;–—-]?\s*\(?\s*(?=(?:units?|lots?|suite|apt|apartment|j?adu)\b)", re.I)
UNIT_LETTER = re.compile(r"^\s+([a-z])(?=\s*(?:,|$))", re.I)


@dataclass(frozen=True)
class Site:
    door: str
    street: str
    suffix: str = ""
    part: str = ""
    city: str = ""
    city_hint: bool = False
    postal_code: str = ""

    @property
    def caption(self):
        street = " ".join(
            v.upper() if v in DIRECTIONS else (v if v[0].isdigit() else re.sub(r"^Mc([a-z])", lambda m: "Mc" + m[1].upper(), v.title()))
            for v in self.street.split()
        )
        part = " ".join(word.upper() if word in {"adu", "jadu"} else word.title() for word in self.part.split())
        return " ".join(x for x in (self.door, street, self.suffix.title(), part) if x)

    @property
    def direction(self):
        return tuple(w for w in self.street.split() if w in DIRECTIONS)

    def same_street(self, other, *, approximate=False):
        if self.door != other.door or self.part != other.part:
            return False
        if self.city and other.city and self.city != other.city:
            return False
        if self.suffix and other.suffix and self.suffix != other.suffix:
            return False
        if self.direction and other.direction and self.direction != other.direction:
            return False
        a, b = (
            "".join(w for w in site.street.split() if w not in DIRECTIONS) for site in (self, other)
        )
        if not a or not b:
            return False
        if a == b:
            return True
        if not approximate:
            return False
        if (self.suffix and self.suffix == other.suffix and min(len(a), len(b)) >= 4
                and a.replace("rn", "m") == b.replace("rn", "m")):
            return True
        similarity = SequenceMatcher(None, a, b).ratio()
        return min(len(a), len(b)) >= 4 and similarity >= (
            0.76 if self.suffix and self.suffix == other.suffix else 0.84
        )


_EVIDENCE_LABELS = {
    "project details",
    "project address",
    "project location",
    "job site",
    "site address",
    "work description",
    "scope of work",
    "remarks",
    "remark",
    "memo",
    "notes",
    "payment reason",
    "reason for payment",
    "description of work",
}


def form_project_text(controls, *, observed_work=None):
    """Keep each text control with its own label and detail row."""
    fields = {}
    for control in controls:
        if not isinstance(control, dict):
            continue
        label, value = control.get("name"), control.get("value")
        if (
            isinstance(label, str)
            and label.strip().casefold() in _EVIDENCE_LABELS
            and isinstance(value, str)
            and value.strip()
            and value != observed_work
        ):
            fields[label] = value
    return fields


def site_part(tail):
    parts = []
    while True:
        if dwelling := re.match(r"^\s*[-,;(]?\s*(j?adu)\b\)?", tail, re.I):
            parts.append(dwelling[1].lower())
            tail = tail[dwelling.end():]
            continue
        unit = UNIT.match(tail)
        if not unit:
            break
        kind = unit["kind"].casefold()
        kind = {"#": "unit", "lots": "lot", "units": "unit", "ste": "suite",
                "apt": "unit", "apartment": "unit"}.get(kind, kind)
        number = re.sub(r"\d+", lambda m: str(int(m[0])), unit["number"].upper())
        qualifier = f"{kind} {number}"
        if qualifier not in parts:
            parts.append(qualifier)
        tail = tail[unit.end():].removeprefix(")")
    return " ".join(parts), tail


def _site(match, tail):
    words = match["street"].lower().replace(".", "").split()
    if not match.groupdict().get("suffix"):
        # Ticket quantities and annual event or accounting labels are not doors.
        if words == ["x"]:
            return None
        if re.fullmatch(r"(?:19|20)\d\d", match["door"]) and set(words).intersection({
            "need", "needs", "pass", "planning", "luncheon", "mixer", "conference",
            "sponsorship", "annual", "gala", "seminar", "membership", "tickets",
        }):
            return None
    ordinals = ("first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth").split()
    words = [str(ordinals.index(word) + 1) + {"first": "st", "second": "nd", "third": "rd"}.get(word, "th")
             if word in ordinals else DIRECTIONS.get(word, word) for word in words]
    if len(words) >= 2 and words[0] in DIRECTIONS and words[0] == words[1]:
        words.pop(0)
    if len(words) > 2 and words[0] in DIRECTIONS and words[-1] == words[0]:
        words.pop()
    if words[:2] == ["cam", "de"]:
        words[0] = "camino"
    street = " ".join(words)
    if not words or (NON_SITE.search(street) and not (
            street == "story" and match.groupdict().get("suffix"))):
        return None
    tail = tail.lstrip(".")
    direction = re.match(
        r"^\s+(north(?:east|west)?|south(?:east|west)?|east|west|ne|nw|se|sw|n|s|e|w)\b\.?(?=\s|,|$)",
        tail,
        re.I,
    )
    # A city can follow the street without a comma. Preserve "East ..." as
    # part of a locality when the complete locality includes state and ZIP.
    if direction and not (len(direction[1]) > 2 and LOCALITY.match(tail)
                          and re.search(r"\b\d{5}(?:-\d{4})?\b", tail)):
        trailing = DIRECTIONS[direction[1].casefold()]
        if trailing not in words:
            words.append(trailing)
        tail = tail[direction.end() :]
    qualifier, remaining = site_part(tail)
    # A locality can appear between the road and the lot without a state or ZIP.
    locality_part = re.match(r"^\s*,?\s*([a-z]+(?: [a-z]+){0,2}?)\s*[,;-]?\s+(?=lots?\b|units?\b)", remaining, re.I)
    if not qualifier and locality_part and not NON_SITE.search(locality_part[1]):
        qualifier, remaining = site_part(remaining[locality_part.end():])
    remaining = re.sub(r"^\s*,?\s*area of\s+", " ", remaining, flags=re.I)
    city = LOCALITY.match(remaining)
    # In a transfer between two sites the destination door can look like
    # a ZIP after "to". Require a second street before rejecting the ZIP.
    if city and (link := re.match(r"^\s*,?\s*(?:to|and|from|via)\s+", remaining, re.I)):
        if ADDRESS.match(remaining, link.end()):
            city = None
    city_name = (city[1] or city[3]).lower() if city else (locality_part[1].lower() if locality_part else "")
    if city:
        after_city = remaining[city.end():]
        if separator := UNIT_AFTER_CITY.match(after_city):
            extra, _ = site_part(after_city[separator.end():])
            qualifier = " ".join(filter(None, (qualifier, extra)))
    else:
        plain_city = re.fullmatch(
            r"\s*,\s*([a-z]+(?:[ -][a-z]+){0,3})(?:\s+\((j?adu)\))?\s*", remaining, re.I)
        if plain_city and not NON_SITE.search(plain_city[1]):
            city_name = re.sub(r"\s+ca$", "", plain_city[1].casefold())
            if plain_city[2] and not qualifier:
                qualifier = plain_city[2].casefold()
    if not qualifier and (letter := UNIT_LETTER.match(tail)):
        qualifier = f"unit {letter[1].upper()}"
        if next_city := LOCALITY.match(tail[letter.end():]):
            city_name = (next_city[1] or next_city[3]).lower()
    city_name = re.sub(r"\b([a-z]+)(?:\s+\1)+\b", r"\1", " ".join(city_name.split()))
    city_name = re.sub(r"\s+(?:california|ca)$", "", city_name)
    # A state abbreviation can be duplicated or transposed immediately before a ZIP.
    if city and re.search(r"\b\d{5}\b", city[0]):
        city_name = re.sub(r"\s+(?:[a-z]ca|ac)$", "", city_name)
    if city_name in {"ca", "california"}:
        city_name = ""
    return Site(
        re.sub(r"^0+(?=\d)", "", match["door"].lower()),
        " ".join(words),
        SUFFIXES.get((match.groupdict().get("suffix") or "").lower(), ""),
        qualifier,
        city_name,
        city is None and bool(city_name),
        postal[0] if city and (postal := re.search(r"\b\d{5}\b", city[0])) else "",
    )


def expense_site_text(text):
    """A mailing instruction can introduce a recipient and address on later lines."""
    excluded = WRONG_ADDRESS.search(text)
    if not excluded:
        return text
    parts = []
    start = 0
    while excluded:
        parts.append(text[start:excluded.start()])
        site = LABELED.search(text, excluded.end())
        if site is None:
            break
        start = site.start()
        excluded = WRONG_ADDRESS.search(text, site.end())
        if excluded is None:
            parts.append(text[start:])
    return "\n".join(parts)


def property_references(text):
    """Extract labelled parcel, surety and property-insurance references."""
    text = str(text or "")
    refs = set()
    for kind, series in re.findall(
            r"\b(APN|bond|policy)\s*(?:numbers?|no\.?|#)?\s*[:#]?\s*"
            r"([a-z]*\d[\da-z-]{5,}(?:\s*[/,&]\s*[a-z]*\d[\da-z-]{5,})*)\b", text, re.I):
        if kind.lower() == "policy" and not re.search(r"\b(?:builder.?s? risk|vacant (?:property|building))\b", text, re.I):
            continue
        refs.update(kind.lower() + ":" + n.strip().upper() for n in re.split(r"[/,&]", series))
    return refs


def join_site_qualifiers(text):
    """Join an address and its qualifier across a descriptive double bar."""
    return re.sub(r"\s*\|\|\s*(?=(?:lots?|units?|suite|apt|apartment|j?adu)\b)", " ", text, flags=re.I)


def _ordinal(number):
    value = int(number)
    ending = "th" if 10 < value % 100 < 14 else {1: "st", 2: "nd", 3: "rd"}.get(value % 10, "th")
    return str(value) + ending


def normalize_street_layout(text):
    road_type = rf"(?=\s+{SUFFIX}\b)"
    # Restrict ordinal repair to a street number after a house number. This
    # does not turn a standalone number or a bare direction into an address.
    prefix = r"(\b\d+[a-z]?\s+(?:(?:north|south|east|west|[nsew])\.?\s+){0,2})"
    text = re.sub(prefix + r"(\d{1,3})\s+(?:st|nd|rd|th)" + road_type,
                  lambda m: m[1] + _ordinal(m[2]), text, flags=re.I)
    text = re.sub(r"(\b\d+[a-z]?)\s+(\d{1,3})(?:st|nd|rd|th)?\s+"
                  r"(north|south|east|west|[nsew])\.?" + road_type,
                  lambda m: f"{m[1]} {m[3]} {_ordinal(m[2])}", text, flags=re.I)
    text = re.sub(prefix + r"(\d+)(?=\s+st(?:reet)?\b)",
                  lambda m: m[1] + _ordinal(m[2]), text, flags=re.I)
    # A dwelling letter before the street belongs to the same address.
    # Preserve both the ADU and its unit for separately accounted children.
    text = re.sub(
        START + rf"(?P<door>{DOOR})\s+(?P<unit>[a-z])\s*[-–—]\s*(?P<dwelling>j?adu)\s+"
        rf"(?P<road>(?:{WORD}\.?\s+){{1,5}}?{SUFFIX})\b\.?",
        lambda m: f"{m['door']} {m['road']} {m['dwelling']} Unit {m['unit']}",
        text, flags=re.I,
    )
    # A leading Unit belongs to the larger address, never to its own door.
    return re.sub(
        START + rf"(?P<door>{DOOR})\s+(?P<part>(?:unit|apt|apartment|suite|ste)\s*#?\s*[a-z]?\d+[a-z]?)"
        rf"\s+(?P<road>(?:{WORD}\.?\s+){{1,5}}?{SUFFIX})\b",
        lambda m: f"{m['door']} {m['road']} {m['part']}",
        text, flags=re.I,
    )


def separate_postal_address_list(text):
    """Normalize civic ranges and separate a state and ZIP from the next address."""
    text = re.sub(r"(?<=\d)[‐‑‒–—−](?=\d)", "-", text)
    return re.sub(r"\b((?:CA|SCA|California)\s+\d{5}(?:-\d{4})?)\s*(?:/|&|and)\s*(?=\d+[a-z]?\s+[a-z])",
                  r"\1; ", text, flags=re.I)


def site_mentions(value, *, project_field):
    text = unicodedata.normalize("NFKC", str(value or "")).strip()
    text = normalize_street_layout(join_site_qualifiers(separate_postal_address_list(text)))
    text = expense_site_text(text).replace("_", " - ")
    text = re.sub(r"\ball\s+(?:lots|units)\b(?:\s*,)?", " ", text, flags=re.I)
    text = re.sub(r"[,;；\s]*[;；]\s*(?=(?:lots?|units?|suite|apt|j?adu)\b)", " ", text, flags=re.I)
    # A comma immediately before the road type is punctuation within the street.
    text = re.sub(rf"(\b\d+\s+(?:[a-z]+\s+){{0,3}}[a-z]+),\s*(?={SUFFIX}\b)", r"\1 ", text, flags=re.I)
    mentions = []
    for segment in SPLIT.split(text):
        segment = segment.strip()
        if not segment:
            continue
        labeled = LABELED.search(segment)
        if labeled:
            segment = segment[labeled.end() :].strip()
        elif WRONG_ADDRESS.search(segment):
            continue
        series = re.fullmatch(
            r"(.+?)\s*[-,]?\s+\b(lots?|units?)\s*#?\s*([a-z]?\d+[a-z]?(?:\s*(?:,|&|and|/)\s*(?:(?:lot|unit)\s*)?#?\s*[a-z]?\d+[a-z]?)+)",
            segment,
            re.I,
        )
        if series:
            street, kind, numbers = series.groups()
            for number in re.findall(r"[a-z]?\d+[a-z]?", numbers, re.I):
                mentions.extend(
                    site_mentions(
                        f"{street} {kind.rstrip('sS')} {number}", project_field=project_field
                    )
                )
            continue
        if project_field and re.fullmatch(
            rf"[a-z][a-z '-]{{1,40}}\s+@\s+(?:[a-z0-9]+\s+){{1,3}}{SUFFIX}(?:\s*[-–—]\s*phase\s+\d+[a-z]?)?",
            segment, re.I,
        ):
            mentions.append(Site("", " ".join(segment.casefold().split())))
            continue
        matches = list(ADDRESS.finditer(segment))
        for match in matches:
            if DOC_NUMBER.search(segment[: match.start()]):
                continue
            tail = segment[match.end() :]
            site = _site(match, tail)
            if site:
                mentions.append(site)
                if site.part:
                    first = UNIT.match(tail.lstrip("."))
                    rest = tail.lstrip(".")[first.end() :] if first else ""
                    while more := NEXT_PART.match(rest):
                        kind, number = more.groups()
                        kind = (kind or site.part.split()[0]).lower()
                        qualifier, _ = site_part(f"{kind} {number}")
                        if qualifier:
                            mentions.append(replace(site, part=qualifier))
                        rest = rest[more.end() :]
        if matches:
            continue
        # A work order can start with a short address followed by an instruction.
        # Parse complete street names above before considering that boundary.
        if segment[:1].isdigit() and (instruction := WORK_INSTRUCTION.search(segment)):
            prefix = segment[:instruction.start()].rstrip()
            # A quantity followed by a unit or quantity modifier is a work item.
            # An instruction in a later comma-delimited clause belongs to that clause.
            if not re.search(r"[,;:()]", prefix):
                if re.match(rf"^{DOOR}\s+(?:units?|lots?|pieces?|sets?|extra|additional|spare)\b", prefix, re.I):
                    continue
                segment = prefix
        label = re.split(r"\s*[,;:]\s*|\s+-\s+|[()]", segment, maxsplit=1)[0].strip(" .-")
        # Keep a site qualifier after the common "street - Lot #3" notation.
        if re.search(r"\s+-\s+(?:lot|unit|suite|apt)\b", segment, re.I):
            label = re.split(r"[,;(]", segment, maxsplit=1)[0].strip()
        part = re.search(r"\s*[-,]?\s+(?:j?adu\b|(?:lot|unit|suite|apt)\s*#?\s*[\w]+\b)", label, re.I)
        short = SHORT.fullmatch(label[: part.start()] if part else label)
        if short and (project_field or labeled or label == segment) and not NON_SITE.search(label):
            site = _site(short, segment[short.end() :])
            if site:
                mentions.append(site)
        elif street := re.fullmatch(
            rf"(?P<street>(?:{WORD}\.?\s+){{1,4}})(?P<suffix>{SUFFIX})\.?",
            label[: part.start()].strip(" .-") if part else label,
            re.I,
        ):
            bare = " ".join(
                DIRECTIONS.get(w, w) for w in street["street"].lower().replace(".", "").split()
            )
            qualifier, _ = site_part(segment[street.end() :].lstrip("."))
            if qualifier or project_field:
                ordinals = "first second third fourth fifth sixth seventh eighth ninth tenth eleventh twelfth".split()
                words = bare.split()
                if words[-1] in ordinals:
                    words[-1] = _ordinal(ordinals.index(words[-1]) + 1)
                bare = " ".join(words)
                mentions.append(
                    Site(
                        "",
                        bare,
                        SUFFIXES[street["suffix"].lower()],
                        qualifier,
                    )
                )
        elif SITE.fullmatch(label) or (
            project_field
            and re.fullmatch(
                r"(?:project|job site|campus) [a-z][\w-]*(?: [a-z][\w-]*){0,2}", label, re.I
            )
            and not re.search(
                r"\b(?:unknown|none|na|address|name|id|multiple|pending|not|tbd|details)\b",
                label,
                re.I,
            )
            and not NON_SITE.search(label)
        ):
            mentions.append(Site("", label.casefold()))
    return list(dict.fromkeys(mentions))
