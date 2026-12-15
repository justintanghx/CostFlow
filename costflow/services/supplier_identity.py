"""Build one supplier resolver with unambiguous retained spelling aliases."""

import re
import unicodedata
from collections import Counter, defaultdict
from dataclasses import dataclass, replace
from functools import lru_cache

from costflow.project_map import (
    VendorIndex,
    VendorResolver,
    _name_key,
    _name_text,
    _vendor_profile,
    government_supplier_key,
    make_vendor,
    non_supplier_label,
)


def supplier_spelling_key(name):
    return _vendor_profile(name)["key"] or str(name).strip().casefold()


# Only complete trade words are inflected. Never derive identities by dropping
# arbitrary endings from names, surnames or place names.
_SUPPLIER_WORDS = {
    "contractors": "contractor",
    "consultants": "consultant",
    "engineers": "engineer",
    "specialists": "specialist",
    "doors": "door",
    "windows": "window",
    "builders": "builder",
    "cabinets": "cabinet",
    "imports": "import",
    "systems": "system",
    "solutions": "solution",
    "dumpsters": "dumpster",
    "offices": "office",
    "fireplaces": "fireplace",
    "services": "service",
    "rentals": "rental",
    "products": "product",
    "supplies": "supply",
    "elem": "elementary",
    "elec": "electrical",
    "plbg": "plumbing",
    "constr": "construction",
    "taxation": "tax",
    "calif": "california",
    "cal": "california",
    "assn": "association",
    "assoc": "association",
    "dept": "department",
    "bldg": "building",
    "arborists": "arborist",
}
_LEGAL = {
    "inc": "inc",
    "incorporated": "inc",
    "corp": "corp",
    "corporation": "corp",
    "llc": "llc",
    "llp": "llp",
    "lp": "lp",
    "pc": "pc",
    "ltd": "ltd",
    "limited": "ltd",
}
_TRADE = frozenset(
    """access appliance association automotive bakery bath bathroom board build builder building
    national international united american regional retail petrol business cabinet cabinetry clean cleaning coating collection company concrete construction consultant consulting
    contractor control council design direct distributing distributor door drywall dumpster electric electrical
    elementary energy engineer engineering environmental equipment fence fire fireplace flooring framing garage geotechnical
    glass glazing group hardware home homeowners inspection installer institute insulation irrigation kitchen
    landscape law lumber management material materials mechanical metal nursery office paint painting pest pipe
    plastering plumbing pool product program project protection real realty recycling remodeling renovation rental
    reprographics restaurant revenue roofing sanitation school service sign solution specialist stone studio supplier
    supply surveying system team termite tile trading truss water well utilities utility warehouse worker workers wholesale window wood""".split()
)
_BRANCH_WORDS = frozenset(
    "business system consultant contractor concrete direct door electric energy engineering fireplace glazing hvac import inspection irrigation material materials office plastering product protection renovation service specialist stone studio supply team termite tile trading window".split()
)
_PERSON_SUFFIX = frozenset(("jr", "sr", "ii", "iii", "iv"))
_GOV_TYPES = frozenset(
    "city county town district municipal sanitary government tax division university state".split()
)


@dataclass(frozen=True)
class _SupplierForm:
    words: tuple
    legal: str
    generation: str
    business: bool
    compound: bool


@lru_cache(maxsize=8192)
def _trade_word(word):
    known = _SUPPLIER_WORDS.get(word, word)
    if known != word or len(word) < 9 or word in _TRADE:
        return known
    # Allow a single interior substitution in long occupational terms only.
    stem = word.removesuffix("s")
    matches = [
        w for w in _TRADE
        if len(w) >= 9 and (
            _one_typo(word, w) and (len(word) != len(w) or sorted(word) == sorted(w))
            or len(w) >= 10 and stem[:3] == w[:3] and stem[-2:] == w[-2:]
            and (stem == word or w + "s" in _SUPPLIER_WORDS) and _one_typo(stem, w)
        )
    ]
    return matches[0] if len(matches) == 1 else word


def _association_words(words):
    if "association" in words and "of" in words:
        at = words.index("of")
        if at and words[at - 1] == "association" and at + 1 < len(words):
            return (*words[at + 1 :], *words[:at])
    return words


def _civic_supplier_key(text):
    # A merchant followed by its city is not the government of that merchant.
    words = _name_key(text).split()
    if (
        words[-1:] == ["city"]
        and any(_SUPPLIER_WORDS.get(w, w) in _TRADE for w in words[:-1])
        and words[:2] != ["city", "of"]
    ):
        return ""
    return government_supplier_key(text)


@lru_cache(maxsize=16384)
def _supplier_form(name):
    text = unicodedata.normalize("NFKD", _name_key(name))
    text = "".join(c for c in text if not unicodedata.combining(c))
    # In a catalog a comma explicitly marks the surname-first form. Bare
    # two-word names retain their order.
    person = re.fullmatch(r"([a-z]+),\s*([a-z]+)", text)
    if person and not set(person.groups()) & (
        _TRADE | _GOV_TYPES | set(_LEGAL) | {"co", "company"}
    ):
        text = f"{person[2]} {person[1]}"
    text = re.sub(r"\s*[-–]\s*1099(?:[- ]?(?:nec|misc))?\s*$", "", text)
    text = re.sub(r"\s*\((?:geotechnical|engineering|inspection|survey) report\)\s*$", "", text)
    text = (
        re.sub(r"\s*[-–]\s*i\s*$", "", text) if re.search(r"\b(?:llc|inc|corp)\b", text) else text
    )
    text = re.sub(r"\s+(?:temporary site services|team member|payment)$", "", text).strip()
    if re.match(r"^(?:city|county|town) of\b", text):
        text = re.sub(
            r"\s+(?:revenue division|building department|tax collector|permit department)$",
            "",
            text,
        )
    text = re.sub(r"^(.+) county tax collector$", r"county of \1", text)
    civic = _civic_supplier_key(text)
    if civic:
        text = civic

    text = re.sub(r"\b(?:home[ -]?owners'? association|hoa)\b", "homeowners association", text)
    text = re.sub(r"\b([a-z])\.\s*(?=[a-z]\.)", r"\1", text)
    text = re.sub(r"\b(l)\.\s*(l|p)\.?\s*(c|p)?\.?(?=\s|$)", r"\1\2\3", text)
    text = re.sub(r"(?<=\w)['’](?=s\b)", "", text)
    words = re.findall(r"[^\W_]+", text)
    legal = {_LEGAL[w] for w in words if w in _LEGAL}
    if "appliance" in words and "hm" in words:
        words = ["home" if w == "hm" else w for w in words]
        if words[-1].isdigit() and words[-1].startswith("0"):
            words.pop()
    if legal and words[-1:] == ["contractor"]:
        words.pop()
    if words[-1:] == ["ince"] and len(words) > 2:
        words.pop()
        legal.add("inc")
    generation = words[-1] if words and words[-1] in _PERSON_SUFFIX else ""
    if generation:
        words.pop()
    words = tuple(
        _trade_word(w)
        for w in words
        if w not in _LEGAL and w not in {"and", "co", "company", "the"}
    )
    compound = bool(person or re.search(r"[/|]", text) or text.count(",") >= 2 and not legal)
    return _SupplierForm(
        words,
        "|".join(sorted(legal)),
        generation,
        bool(legal or set(words) & (_TRADE | _GOV_TYPES)),
        compound,
    )


def _one_typo(a, b):
    if a == b or abs(len(a) - len(b)) > 1:
        return False
    if len(a) > len(b):
        a, b = b, a
    pos = next((i for i, pair in enumerate(zip(a, b, strict=False)) if pair[0] != pair[1]), len(a))
    if len(a) < len(b):
        return a[pos:] == b[pos + 1 :]
    return a[pos + 1 :] == b[pos + 1 :] or (
        pos + 1 < len(a)
        and a[pos : pos + 2] == b[pos : pos + 2][::-1]
        and a[pos + 2 :] == b[pos + 2 :]
    )


def _evidence_score(a, b):
    x, y = a.words, b.words
    if not x or not y or a.legal and b.legal and a.legal != b.legal:
        return 0
    if a.generation and b.generation and a.generation != b.generation:
        return 0
    if x == y:
        if len(x) == 1 and a.generation != b.generation:
            return 0
        return 100
    if a.compound or b.compound:
        return 0
    if set(x) & _GOV_TYPES != set(y) & _GOV_TYPES:
        return 0
    if any(any(c.isdigit() for c in w) for w in x + y):
        return 0
    sx, sy = set(x), set(y)
    if "".join(x) == "".join(y):
        return 96 if len("".join(x)) >= 5 and (a.business or b.business or len(sx & sy) > 0) else 0
    if len(x) > len(y):
        x, y = y, x
    if len(x) == len(y):
        diffs = [
            (left_word, right_word)
            for left_word, right_word in zip(x, y, strict=True)
            if left_word != right_word
        ]
        if len(diffs) != 1:
            return 0
        left_word, right_word = diffs[0]
        anchor = {w for w in sx & sy if len(w) >= 3 and w not in {"and", "san", "city", "the"}}
        if (
            len(x) == 1
            and min(len(left_word), len(right_word)) >= 8
            and re.sub(r"(.)\1+", r"\1", left_word) == re.sub(r"(.)\1+", r"\1", right_word)
        ):
            return 94
        if (
            set(x) & {"city", "town", "county"}
            and min(len(left_word), len(right_word)) >= 3
            and len(anchor - _GOV_TYPES) >= 2
            and _one_typo(left_word, right_word)
        ):
            return 93
        if (
            (left_word == right_word + "s" or right_word == left_word + "s")
            and left_word not in _TRADE
            and right_word not in _TRADE
        ):
            # A surname or brand plural needs corroboration beyond spelling.
            if (
                (a.business or b.business)
                and max((len(w) for w in anchor & _TRADE), default=0) >= 10
                and min(len(left_word), len(right_word)) >= 8
            ):
                return 90
            return 85 if (a.business or b.business) and len(anchor & _TRADE) >= 2 else 0
        if not _one_typo(left_word, right_word) or not anchor:
            return 0
        # A small difference in a short surname can identify another person.
        if not (a.business or b.business):
            if min(len(left_word), len(right_word)) < 4 or max(map(len, anchor)) < 3:
                return 0
            if len(x) >= 3:
                return 90
            if len(left_word) != len(right_word):
                return 0
            if sorted(left_word) == sorted(right_word):
                return 91
            # A long surname mistyped at an adjacent keyboard key plus the
            # complete given name; a different given name alone cannot merge.
            if x[-1] not in {left_word, right_word} or min(len(left_word), len(right_word)) < 7:
                return 0
            letters = next(
                (pair for pair in zip(left_word, right_word, strict=True) if pair[0] != pair[1]),
                None,
            )
            if letters and any(
                "".join(letters) in keyboard or "".join(letters[::-1]) in keyboard
                for keyboard in ("qwertyuiop", "asdfghjkl", "zxcvbnm")
            ):
                return 91
            return 0
        if min(len(left_word), len(right_word)) >= 4 and (a.legal or b.legal or len(x) >= 4):
            return 91
        return 0
    if (
        len(x) == 1
        and len(y) >= 3
        and len(x[0]) >= 5
        and x[0] == "".join(y[:2])
        and all(w in _BRANCH_WORDS for w in y[2:])
    ):
        return 86
    if (
        len(x) == 1
        and len(y) > 1
        and len(x[0]) >= 5
        and x[0] + "s" == y[0]
        and all(w in _BRANCH_WORDS for w in y[1:])
    ):
        return 85
    if not set(x).issubset(set(y)):
        return 0
    if len(x) >= 2 and len(y) == len(x) + 1 and set(x) & _TRADE and (a.legal or b.legal):
        if any(len(y[i]) == 1 and x == y[:i] + y[i + 1 :] for i in range(1, len(y) - 1)):
            return 93
    if len(x) == 2 and len(y) == 3 and not (a.business or b.business):
        if x == (y[0], y[-1]) and len(y[1]) == 1:
            return 96
        if x == y[:2] and min(map(len, x)) >= 4 and len(y[-1]) >= 4:
            return 86
    if len(x) == 1 and len(x[0]) >= 4 and x[0] not in _TRADE | _GOV_TYPES and y[0] == x[0]:
        return 84 if all(w in _BRANCH_WORDS for w in y[1:]) else 0
    if len(x) >= 2 and len(y) == len(x) + 1 and y[: len(x)] == x:
        if x[-1] == "garage" and y[-1] == "door":
            return 89
        if y[-1] in {"contractor", "team", "direct", "specialist", "import", "trading"}:
            return 89
        if len(x) >= 3 and y[-1] == "service" and set(x) & _TRADE:
            return 88
    if y[: len(x)] == x and len(x) >= 2 and set(x) & _TRADE:
        if set(y[len(x) :]) <= {"plastering", "glazing", "product", "stone", "tile"}:
            return 88
    return 0


class _SupplierFamilies:
    """Look up complete observations against the currently available names."""

    def __init__(self, names):
        self.forms = {
            n: _supplier_form(n) for n in sorted(set(names)) if n and not non_supplier_label(n)
        }
        self.frequency = Counter(w for f in self.forms.values() for w in set(f.words))
        self.by_word = defaultdict(set)
        self.by_compact = defaultdict(set)
        self.by_brand = defaultdict(set)
        for n, f in self.forms.items():
            for token in set(f.words):
                self.by_word[token].add(n)
            if f.words:
                self.by_brand[f.words[0].removesuffix("s")].add(n)
                if len(f.words) >= 2:
                    self.by_brand["".join(f.words[:2])].add(n)
            compact = "".join(f.words)
            if compact:
                self.by_compact[re.sub(r"(.)\1+", r"\1", compact)].add(n)

    def matches(self, name):
        form = _supplier_form(name)
        compact = re.sub(r"(.)\1+", r"\1", "".join(form.words))
        names = set(self.by_compact.get(compact, ()))
        if len(form.words) == 1:
            names.update(self.by_brand.get(form.words[0].removesuffix("s"), ()))
        for w in form.words:
            names.update(self.by_word.get(w, ()))
        return {n: s for n in names if (s := _evidence_score(form, self.forms[n]))}

    def caption_rank(self, name):
        form = self.forms[name]
        evidence = sum(self.frequency[w] for w in set(form.words) if w not in _TRADE)
        # An observed spelling with independent support wins a typo tie. Stable
        # alphabetical order resolves an otherwise unobservable style decision.
        return (
            not bool(form.legal),
            not bool(form.generation),
            -len(form.words),
            -evidence,
            name.isupper(),
            name.casefold(),
            name,
        )


_CONTACT = r"(?:[^\s@]+@[^\s@]+\.[a-z]{2,}|(?:\+?1[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]?\d{3}[ .-]?\d{4})"
_PERSON = r"[^\W\d_][^\W\d_'.-]+(?:[.'-][^\W\d_]+)*(?:\s+[^\W\d_][^\W\d_'.-]+){1,3}"


@lru_cache(maxsize=8192)
def _payee_label(raw):
    """Remove payment instructions, keeping the actual recipient and joint names intact."""
    text = " ".join(unicodedata.normalize("NFKC", raw).split())
    if re.fullmatch(r"company card|公司卡|工地卡付款|见明细|zelle[: ]+" + _CONTACT, text, re.I):
        return ""
    named = re.fullmatch(r"zelle:\s*" + _CONTACT + r"\.?\s+name:\s*(.+)", text, re.I)
    if named:
        return named[1]
    text = re.sub(r"^(?:(?:for records? only|materials) +)?zelle[: ]+|^pay to:\s*", "", text, flags=re.I)
    text = re.sub(r"\.?\s+zelle[: ]+" + _CONTACT + "$", "", text, flags=re.I)
    text = re.sub(r"^" + _CONTACT + r"\s+|\s+" + _CONTACT + "$", "", text, flags=re.I)
    if text != " ".join(raw.split()) and re.fullmatch(_PERSON, text) and not re.search(r"\b(?:and|or)\b", text, re.I):
        return text
    alias = re.fullmatch(r"[A-Za-z]+ \((" + _PERSON + r")\)", text)
    if alias and "zelle" in raw.casefold():
        return alias[1]
    return re.sub(
        r"\s*\((?:payment (?:will be )?(?:through|by|via) (?:the )?(?:check|wire|ach)|no w-?9[-, ]+one time payment only)\)$"
        r"|(?:,\s*contractors? license number is\s*\d+|\s+- retainer payments|\s+invoices are)$"
        r"|^invoice\s+(?=.+\b(?:inc|llc|corp)\.?$)",
        "", raw, flags=re.I,
    ).strip()


class _DirectorySupplierResolver(VendorResolver):
    def __init__(self, *args, rows, **kwargs):
        super().__init__(*args, **kwargs)
        from .supplier_person_names import PersonNames
        from .supplier_variants import SupplierVariants

        self._people = PersonNames(rows)
        self._variants = SupplierVariants(rows)
        self._rows_by_name = defaultdict(list)
        for row in rows:
            self._rows_by_name[_name_text(row.get("vendor_name"))].append(row)
        self._families = _SupplierFamilies(self._rows_by_name)
        self._witnesses = defaultdict(set)
        self._trading_names = defaultdict(set)
        self._registered_pairs = defaultdict(set)
        for name, entries in self._rows_by_name.items():
            for row in entries:
                if row.get("is_supplemental"):
                    names = [name, *(row.get("recognition_aliases") or [])]
                    for observed in names:
                        self._witnesses[_name_key(observed)].update(names)
                else:
                    alias = re.search(r"\bd\.?b\.?a\.?\s+(.+?)\)?$", name, re.I)
                    if alias:
                        nickname = _supplier_form(alias[1]).words
                        self._trading_names[nickname].add(name)
                        official = _supplier_form(name[: alias.start()]).words
                        self._registered_pairs[tuple(sorted((nickname, official)))].add(name)
                    else:
                        paren = re.search(r"\(([^()]+)\)\s*$", unicodedata.normalize("NFKC", name))
                        if paren and _supplier_form(paren[1]).business:
                            self._trading_names[
                                _association_words(_supplier_form(paren[1]).words)
                            ].add(name)
        # Single-word brands need independent catalog spellings on both sides.
        # Collapse doubled letters, then index one interior insertion only.
        self._brand_typos = defaultdict(set)
        for spelling, names in self._families.by_compact.items():
            brands = [
                n
                for n in names
                if self._families.forms[n].words and len(self._families.forms[n].words) == 1
            ]
            if (
                len({self._families.forms[n].words for n in brands}) < 2
                or len(spelling) < 8
                or spelling in _TRADE
            ):
                continue
            standard = [
                n
                for n in brands
                if any(not r.get("is_supplemental") for r in self._rows_by_name[n])
            ]
            self._brand_typos[spelling].update(standard)

        self._places = defaultdict(set)
        for n in self._rows_by_name:
            place = re.fullmatch(r"(?:city|town|county) of ([a-z ]+)", _name_key(n))
            if place and len(place[1].split()) >= 2:
                self._places["".join(w[0] for w in place[1].split())].add(place[1])

        self._place_names = {place for places in self._places.values() for place in places}
        self._evidence_cache = {}

    def resolve(self, raw_name):
        raw = _name_text(raw_name)
        if raw not in self._evidence_cache:
            self._evidence_cache[raw] = self._resolve_observation(raw)
        return self._evidence_cache[raw]

    def _resolve_observation(self, raw):
        payee = _payee_label(raw)
        if payee != raw:
            result = self.resolve(payee)
            return replace(result, raw_name=raw, unlisted_name=result.unlisted_name or payee)
        label = re.fullmatch(r"VEN-?\d{3,}\s+([^|]+)", raw, re.I)
        if label:
            name = label[1].strip()
            result = self.resolve(name)
            return replace(result, raw_name=raw, unlisted_name=result.unlisted_name or name)
        base = super().resolve(raw)
        if not raw or non_supplier_label(raw):
            return base
        # Merchant suffix removal must not bypass a failed agency acronym check.
        agency = re.fullmatch(r"(.+?)\s*\([A-Za-z]{2,8}(?: [A-Za-z]{2,8})?\)", raw)
        if agency and _civic_supplier_key(agency[1]) and not _civic_supplier_key(raw):
            return base
        # Membership plans use the merchant where both entries exist.
        plan = re.fullmatch(r"([A-Za-z]{5,}) (?:business )?prime", raw, re.I)
        if plan:
            owner = self._variants.literal.get(_name_key(plan[1]), set()) & self.standard_vendor_ids
            if len(owner) == 1:
                vendor = self.index.by_id[next(iter(owner)).upper()]
                return VendorIndex._wrap(raw, vendor, "supplier_name_evidence", 1.0, "confirmed")
        if base.vendor_id and any(
            not r.get("is_supplemental") and r["vendor_id"] == base.vendor_id
            for r in self._rows_by_name.get(base.vendor_name, ())
        ):
            return base
        target = self._people.target(raw) or self._variants.target(raw)
        if target and target.upper() in self.index.by_id:
            vendor = self.index.by_id[target.upper()]
            return VendorIndex._wrap(raw, vendor, "supplier_name_evidence", 1.0, "confirmed")
        form = _supplier_form(raw)
        if " ".join(form.words) in self._place_names:
            return base
        matches = self._families.matches(raw)
        listed = raw in self._families.forms or _name_key(raw) in self._witnesses
        annotated = re.fullmatch(
            r"(.+?\b(?:llc|inc|corp|llp|ltd)\.?)\s*(?:[-–]\s*1099(?:[- ]?(?:nec|misc))?|\([^()]+\))",
            raw,
            re.I,
        )
        if annotated:
            core = _supplier_form(annotated[1])
            for name in self._families.matches(annotated[1]):
                if self._families.forms[name] == core:
                    matches[name] = 99
        if len(form.words) == 1 and listed:
            compact = re.sub(r"(.)\1+", r"\1", form.words[0])
            if len(compact) >= 8:
                for i in range(1, len(compact)):
                    for name in self._brand_typos.get(compact[:i] + compact[i + 1 :], ()):
                        other = re.sub(r"(.)\1+", r"\1", self._families.forms[name].words[0])
                        if abs(len(compact) - len(other)) == 1 and _one_typo(compact, other):
                            matches[name] = 95
        for name in self._trading_names.get(_association_words(form.words), ()):
            if "association" in form.words:
                matches[name] = 98
        parts = re.split(r"\s+(?:/|[-–])\s+", raw)
        if len(parts) == 2:
            pair = tuple(sorted(_supplier_form(part).words for part in parts))
            for n in self._registered_pairs.get(pair, ()):
                matches[n] = 99
        if listed:
            for name in self._trading_names.get(form.words, ()):
                matches[name] = 98
        # A retained alias can corroborate a small error in the complete
        # standard spelling. Do not propagate a weak hint through another alias.
        witnesses = self._witnesses.get(_name_key(raw), ())
        for witness in witnesses:
            if witness != raw and _evidence_score(form, _supplier_form(witness)) >= 84:
                for name, score in self._families.matches(witness).items():
                    if score >= 91 and not all(
                        r.get("is_supplemental") for r in self._rows_by_name[name]
                    ):
                        matches[name] = max(matches.get(name, 0), score)
        # Store-location qualifiers apply only to a complete merchant name.
        # Keep civic bodies, contractors and region-specific legal entities intact.
        words = form.words
        if len(words) >= 3 and set(words) & {"rental", "supply"}:
            suffix = (
                2 if words[-1] == "city" else 1 if len(self._places.get(words[-1], ())) == 1 else 0
            )
            if suffix:
                for n in self._families.by_word.get(words[0], ()):
                    if (
                        self._families.forms[n].words == words[:-suffix]
                        and not self._families.forms[n].legal
                    ):
                        matches[n] = max(matches.get(n, 0), 93)
        # An explicitly listed standard brand plus the complete plan/service
        # identifies its single catalog variant, even with the descriptor omitted.
        if len(words) >= 2 and not listed:
            brand = [
                row
                for n in self._families.by_word.get(words[0], ())
                if self._families.forms[n].words == (words[0],)
                for row in self._rows_by_name[n]
            ]
            if any(not r.get("is_supplemental") for r in brand):
                for n in self._families.by_word.get(words[0], ()):
                    other = self._families.forms[n].words
                    if other == (words[0], "business", *words[1:]):
                        matches[n] = 93
        # A short merchant core can omit Home only with independent evidence
        # of both the abbreviated and expanded spellings in the catalog.
        if listed and len(words) >= 2 and "appliance" in words:
            for n in self._families.by_word.get(words[0], ()):
                f = self._families.forms[n]
                if f.words != words and tuple(w for w in f.words if w != "home") == words:
                    others = [
                        o
                        for o in self._families.by_word.get(words[0], ())
                        if self._families.forms[o].words == f.words
                    ]
                    if any("hm" in _name_key(o).split() for o in others):
                        matches[n] = 93
        standard = [
            (score, r)
            for name, score in matches.items()
            for r in self._rows_by_name[name]
            if not r.get("is_supplemental")
        ]
        best = max((s for s, _ in standard), default=0)
        leaders = [r for s, r in standard if s == best]
        if len(leaders) == 1:
            row = leaders[0]
            if best < 95 and words:
                extensions = {
                    self._families.forms[n].words[len(words) :]
                    for n in self._families.by_word.get(words[0], ())
                    if self._families.forms[n].words[: len(words)] == words
                    and len(self._families.forms[n].words) > len(words)
                }
                if len(extensions) > 1:
                    return base
            if len(words) == 1 and best < 90:
                neighbors = self._families.by_word.get(words[0], ())
                if any(
                    self._families.forms[n].words[0] == words[0] and n not in matches
                    for n in neighbors
                ):
                    return base
            # A spelling suggestion needs independent directory or lexical evidence.
            # A bare fragment alone cannot claim a standard supplier.
            if (
                best == 100
                and not listed
                and not set(words) & _GOV_TYPES
                and base.state == "suggested"
            ):
                return base
            if best >= 90 or best >= 84 and listed:
                return replace(
                    base,
                    vendor_id=row["vendor_id"],
                    vendor_name=row["vendor_name"],
                    state="confirmed",
                    method="supplier_name_evidence",
                    score=best / 100,
                )
        if leaders or not matches:
            return base
        if (
            len(words) == 1
            and base.state in {"suggested", "ambiguous"}
            and self._standard_resolver
            and self._standard_resolver.resolve(raw).state != "unmatched"
        ):
            return base
        names = [
            n
            for n, s in matches.items()
            if s >= 90 or s >= 84 and listed or s == 86 and len(matches) == 1
        ]
        if not names or names == [raw]:
            return base
        if not all(
            _evidence_score(self._families.forms[n], self._families.forms[m]) >= 84
            for i, n in enumerate(names)
            for m in names[i + 1 :]
        ):
            return base
        target = min(names, key=self._families.caption_rank)
        rows = self._rows_by_name[target]
        if len(rows) != 1 or target == raw and len(names) == 1:
            return base
        canonical = super().resolve(target)
        if canonical.vendor_id == rows[0]["vendor_id"] and canonical.state == "confirmed":
            return replace(canonical, raw_name=raw, method="supplier_name_evidence")
        state = canonical.state if base.vendor_id else base.state
        return replace(
            base,
            vendor_id="",
            unlisted_name=target,
            state="suggested" if state == "confirmed" else state,
        )


def supplier_resolver(rows, *, prefer_standard=False, _standard_subset=False):
    """Use conservative recognition; priority does not change confidence rules.

    Identity imports retain the full index (``prefer_standard=False``), so an
    existing literal UID cannot be replaced by a standard's similar name.
    """
    rows = list(rows)
    standard_rows = [row for row in rows if not row.get("is_supplemental")]
    standard_resolver = None
    if prefer_standard and standard_rows and len(standard_rows) < len(rows):
        standard_resolver = supplier_resolver(
            standard_rows, prefer_standard=True, _standard_subset=True
        )
    names = defaultdict(set)
    aliases = defaultdict(set)
    vendors = []
    for row in rows:
        identity = _name_text(row.get("vendor_id"))
        name = _name_text(row.get("vendor_name"))
        vendors.append(make_vendor(identity, name, vendor_number=row.get("vendor_number") or ""))
        if name:
            names[_name_key(name)].add(identity)
        for alias in row.get("recognition_aliases") or ():
            key = _name_key(alias)
            if key:
                aliases[key].add(identity)
    unique = {
        key: next(iter(ids))
        for key, ids in aliases.items()
        if len(ids) == 1 and (not names.get(key) or names[key] == ids)
    }
    index = VendorIndex(vendors, strict_contains=True)
    if prefer_standard and not _standard_subset:
        resolver = _DirectorySupplierResolver(index, aliases=unique, standard_resolver=standard_resolver, rows=rows)
    else:
        resolver = VendorResolver(index, aliases=unique, standard_resolver=standard_resolver)
    resolver.standard_vendor_ids = frozenset(row["vendor_id"] for row in standard_rows if row.get("vendor_id"))
    return resolver


def _unlisted_spelling_key(name: str) -> tuple[str, str]:
    from .supplier_variants import _trade_family

    family = _trade_family(name)
    if family:
        return "trade", family
    joint = re.fullmatch(r"([a-z]+ [a-z]+) and ([a-z]+ [a-z]+)", _name_key(name))
    if joint and joint[1].split()[-1] == joint[2].split()[-1]:
        return "joint", " and ".join(sorted(joint.groups()))
    name = re.sub(r"\s+- I$", "", name)
    name = re.sub(r"(?i)(\b(?:cleaning|repair|consulting) services?)/[a-z]+ [a-z]+$", r"\1", name)
    name = re.sub(r"(?i)^([a-z]{8,})\s*\([^()]+ company\)$", r"\1", name)
    name = re.sub(r"(?i)^(\w\.? \w+ \w+) landscape$", r"\1", name)
    pair = re.fullmatch(r"([^/]+?)\s+/\s+([^/]+)", name)
    if pair and all(
        len(part.split()) >= 2 and _supplier_form(part).business for part in pair.groups()
    ):
        parts = sorted(" ".join(_name_key(part).split()) for part in pair.groups())
        return "co-payees", " / ".join(parts)
    agency = _civic_supplier_key(name.rstrip(".,"))
    if agency:
        return "government", " ".join(_SUPPLIER_WORDS.get(w, w) for w in agency.split())
    # Retain legal structures, numbers, DBA/branch qualifiers and meaningful
    # internal punctuation (including decimals, domains, hyphens and slashes).
    text = unicodedata.normalize("NFKC", name).casefold().replace("’", "'").replace("‘", "'")
    text = re.sub(r"\bbuilding sup\.?$", "building supply", text)
    text = re.sub(r"\s*([/|])\s*", r" \1 ", text)
    text = re.sub(r",+(?=[^\W\d_])", " ", text)
    text = re.sub(r"[.,]+(?=\s|$)", "", text)
    # Short numeric trade names can use a separator between number and word.
    # Keep account codes, branch designations, ranges and alphanumeric IDs.
    if re.fullmatch(r"[0-9]{1,2}-[a-z]{3,}", text):
        text = text.replace("-", " ")
    text = re.sub(r"\s*[-–]\s*1099(?:[- ]?(?:nec|misc))?\s*$", "", text)
    text = re.sub(r"\b(?:home[ -]?owners'? association|hoa)\b", "homeowners association", text)
    text = re.sub(r"\b[^\W\d_]+\b", lambda match: _trade_word(match[0]), text)
    # Bare surnames and embedded apostrophes remain literal. A possessive
    # before a trade description admits both punctuated and unpunctuated forms.
    text = re.sub(
        r"(?<=[^\W\d_])'s\b(?=.+\b(?:studio|florist|supply|supplies|services?|"
        r"builders?|construction|engineering|plumbing|electric|restaurant|bakery|cleaning)\b)",
        "s",
        text,
    )
    return "spelling", " ".join(text.replace("&", " and ").split())


def unlisted_supplier_captions(names, retained=()):
    """Choose an attested caption for safe variants and reuse prior choices."""
    counts_by_key = defaultdict(Counter)
    for name in names:
        if name:
            counts_by_key[_unlisted_spelling_key(name)][name] += 1
    preferred = {
        key: min(
            counts,
            key=lambda name: (
                -counts[name],
                not any(c.islower() for c in name),
                name.casefold(),
                name,
            ),
        )
        for key, counts in counts_by_key.items()
    }
    retained_by_key = defaultdict(set)
    for name in retained:
        key = _unlisted_spelling_key(name)
        if key in preferred:
            retained_by_key[key].add(name)
    for key, existing in retained_by_key.items():
        if len(existing) == 1:
            preferred[key] = next(iter(existing))
    return {name: preferred[key] for key, counts in counts_by_key.items() for name in counts}


def observed_vendor_resolution(row, resolver):
    """Resolve trusted supplier evidence and keep its spelling when unbound."""
    from costflow.integrations.source_flow_evidence import (
        observed_payment_recipient,
        observed_supplier_name,
    )

    observed = _name_text(observed_supplier_name(row, resolver))
    payee = _payee_label(observed)
    if not payee and (recipient := _payee_label(_name_text(observed_payment_recipient(row)))):
        found = resolver.resolve(recipient)
        return replace(resolver.resolve(""), raw_name=recipient,
                       vendor_name=found.vendor_name if found.vendor_id else recipient,
                       state="suggested", method="verified_payment_recipient")
    result = resolver.resolve(observed)
    if observed.isdecimal():
        # Only the bound processor merchant field can retain a numeric name.
        # Do not treat an invoice amount or a source project number as a vendor.
        exact = {v.vendor_id: v for v in resolver.index.all if v.name == observed}
        if len(exact) == 1:
            vendor = next(iter(exact.values()))
            return replace(result, vendor_id=vendor.vendor_id, vendor_name=vendor.name,
                           state="confirmed", method="exact_merchant_name", score=1.0)
    if result.vendor_id and result.vendor_name:
        return result
    return replace(result, vendor_name=getattr(result, "unlisted_name", "") or payee)
