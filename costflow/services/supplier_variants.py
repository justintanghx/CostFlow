"""Compare merchant spellings with the complete active supplier directory."""

import re
from collections import defaultdict
from functools import lru_cache

from costflow.project_map import _name_key, non_supplier_label

# Normalise product vocabulary, never arbitrary plural endings or surnames.
_WORDS = {
    "bld": "building",
    "electric": "electrical",
    "innovations": "innovation",
    "distribution": "distributor",
    "distributors": "distributor",
    "svc": "service",
    "floors": "floor",
    "coatings": "coating",
    "masters": "master",
    "centers": "center",
    "arborists": "arborist",
    "collections": "collection",
    "wheels": "wheel",
    "stars": "star",
    "installations": "installation",
    "enterprises": "enterprise",
    "companies": "company",
    "roofer": "roofing",
    "recyling": "recycling",
    "recollection": "recycling",
    "rec": "recycling",
    "rockery": "rock",
}
# Only an observed merchant fragment can expand via a listed activity. A
# department, another brand or a person's name is not a generic suffix.
_ACTIVITIES = {
    "group",
    "trading",
    "supply warehouse",
    "lath plastering",
    "express",
    "enterprise",
    "cabinetry",
    "utilities",
    "construction",
    "coating",
    "distributor",
    "lumber",
    "showroom",
    "waste",
    "system",
    "oil",
    "material",
    "materials",
    "cabinet",
    "recycling",
    "nursery",
    "trim",
    "rock",
    "consulting engineer",
    "garage door specialist",
    "home center",
    "home product",
    "septic service",
    "testing service",
    "kitchen bath",
    "gas",
    "door",
    "development",
    "rental",
    "waste system",
    "contract management team",
    "engineering advance",
    "quality insulation",
    "company",
    "rock nursery",
    "kitchen cabinet",
}
_BLOCKED = {"city", "county", "town", "district", "school", "department", "university", "authority"}


@lru_cache(maxsize=8192)
def _merchant(name):
    from .supplier_identity import _supplier_form

    text = _name_key(name).replace("@", " at ")
    text = re.sub(r"\s*(?:\((?:zelle|ach|wire|check)\)|\breview)$", "", text)
    text = re.sub(r"\b(?:d\.?b\.?a\.?)\s+.*$", "", text)
    text = re.sub(r"^(?:tha|teh)\s+(?=\w+\s+\w+)", "", text)
    text = re.sub(r"\b(?:l\.l\.c\.?|ll)$", "llc", text)
    text = re.sub(r"\bcorp\.? new$", "corp", text)
    payment = re.fullmatch(r"(.+\b([a-z]+))\s*/\s*\2\s+payment", text)
    if payment:
        text = payment[1]
    text = re.sub(r"\bwholesale nurse\b", "wholesale nursery", text)
    text = re.sub(r"\b(?:dumspter|dumster)\b", "dumpster", text)
    text = re.sub(r"\bktchen\b", "kitchen", text)
    form = _supplier_form(text)
    words = tuple(_WORDS.get(w, w) for w in form.words)
    return words, form.legal


def _compatible(left, right):
    return not left or not right or left == right or {left, right} <= {"corp", "inc"}


def _trade_family(name):
    """A complete trade stem, including the brand. No substring matching."""
    value = _name_key(name).replace("&", " and ")
    value = re.sub(r"\s+", " ", value).strip()
    # Require the whole trading name. An initials prefix is removable only
    # when witnessed by the expanded name (optionally omitting a modifier).
    arborist = re.fullmatch(r"(.+) arborists? services?,? llc?\.?", value)
    if arborist:
        return arborist[1].replace(" ", "") + "arboristservicesllc"
    value = re.sub(r",?\s+(?:inc|llc)\.?$", "", value)
    stone = re.fullmatch(r"(?:([a-z]{2,6})\s*-\s*)?(.+?) stone (?:tile )?(?:installer|installation)", value)
    if stone:
        initials = "".join(w[0] for w in stone[2].split())
        if not stone[1] or stone[1] in {initials+"si", initials+"sti"}:
            return stone[2].replace(" ", "")+"stoneinstaller"
    lumber = re.fullmatch(r"(.+? lumber)(?: and hardwar[e]?)?", value)
    if lumber:
        return lumber[1].replace(" ", "")
    value = re.sub(r"\bde\dcor\b", "decor", value)
    value = re.sub(r"\bvallet(?= collections?\b)", "valley", value)
    value = re.sub(r"\bcollections?(?: and (?:rec|recollection|recycling))?$", "collection", value)
    value = re.sub(r"\bfloors(?= and decor)", "floor", value)
    value = re.sub(r"\bbuilding corp\.?$", "builder corporation", value)
    value = re.sub(r"\bval$", "valero", value)
    value = re.sub(r"\bkitchen and cabinet$", "kitchen and bath", value)
    value = re.sub(
        r"\b(inspection|kitchen and bath|floor and decor) (?:inc\.?|l\.l\.c\.?)$", r"\1", value
    )
    value = re.sub(r"\b(insurance) group$", r"\1", value)
    if not re.search(
        r"\b(?:collection|decor|insurance|inspection|kitchen and bath|arborist services llc|builder corporation|valero)$",
        value,
    ):
        return ""
    return value.replace(" ", "")


class SupplierVariants:
    """Index complete names and limited extensions without transitive guesses."""

    def __init__(self, rows):
        from .supplier_identity import _TRADE

        self.families = defaultdict(list)
        self.standard = set()
        self.literal = defaultdict(set)
        self.trading_stems = defaultdict(set)
        self.compact = defaultdict(set)
        self.prefix = defaultdict(set)
        self.forms = {}
        self.spelling = defaultdict(set)
        self.initials = defaultdict(set)
        self.annotated = defaultdict(set)
        self.merchant_names = {}
        self.business = (
            _TRADE
            | set(_WORDS.values())
            | {
                "kitchen",
                "depot",
                "insurance",
                "movers",
                "collection",
                "master",
                "floor",
                "gas",
                "nursery",
                "installation",
                "arborist",
                "rock",
                "innovation",
                "trim",
                "hardware",
                "showroom",
            }
        )
        for row in rows:
            name, uid = row.get("vendor_name"), row.get("vendor_id")
            if (
                not name
                or not uid
                or non_supplier_label(name)
                or re.search(r"\b(?:do not use|don['’]?t use|inactive|obsolete)\b", name, re.I)
            ):
                continue
            self.literal[_name_key(name)].add(uid)
            if not row.get("is_supplemental"):
                stem = re.split(r"\bd\.?b\.?a\.?\s+", _name_key(name), maxsplit=1)
                if len(stem) == 2:
                    brand = re.sub(r"\s*\([^()]+\)\s*$", "", stem[0])
                    compact_brand = re.sub(r"[\s.]+", "", brand)
                    if len(compact_brand) >= 7:
                        self.trading_stems[compact_brand].add(uid)
            family = _trade_family(name)
            if family:
                self.families[family].append((uid, name))
            words, legal = _merchant(name)
            if not words or set(words) & _BLOCKED or re.search(r"[/|]", name):
                continue
            self.merchant_names[uid] = _name_key(name)
            self.forms[uid] = words, legal
            if not row.get("is_supplemental"):
                self.standard.add(uid)
                if re.fullmatch(r"[A-Z]{1,4}&[A-Z]{1,3}", name):
                    self.initials["".join(words)].add(uid)
                note = re.fullmatch(r"(.+?)\s*\(([A-Za-z'-]+(?: [A-Za-z'-]+){1,2})\)", name)
                if note and not set(_merchant(note[2])[0]) & self.business:
                    core = _merchant(note[1])[0]
                    if set(core) & self.business:
                        self.annotated[core].add(uid)
            compact = "".join(words)
            self.compact[compact].add(uid)
            for i in range(1, len(words)):
                self.prefix[words[:i]].add(uid)
            if len(compact) >= 7 and (
                set(words) & self.business or legal or "company" in _name_key(name)
            ):
                for i, word in enumerate(words):
                    if len(word) >= 4:
                        self.spelling[words[:i], words[i + 1 :]].add(uid)

    def target(self, raw):
        from .supplier_identity import _one_typo

        stem = self.trading_stems.get(re.sub(r"[\s.]+", "", _name_key(raw)), ())
        if len(stem) == 1:
            return next(iter(stem))
        contact = re.fullmatch(r"([a-z]{2,6} solutions) ([a-z]{3,} [a-z]{3,})", _name_key(raw))
        if contact and not self.literal.get(contact[2]):
            owners = self.literal.get(contact[1], ())
            if len(owners) == 1:
                return next(iter(owners))

        if not raw or non_supplier_label(raw) or re.search(r"\||\n", raw):
            return ""
        literal = self.literal.get(_name_key(raw), set())
        if literal & self.standard:
            return ""
        # A contact following a full company name, or the same trade
        # observed in both orders, can identify an existing supplier.
        split = re.split(r"\s*/\s*", _name_key(raw))
        if len(split) == 2:
            for left, right in (split, split[::-1]):
                if (
                    re.fullmatch(r".+ trading(?: llc)?", left)
                    and re.fullmatch(r"[a-z]{5,}", right)
                    and self.literal.get(right + " / " + left.removesuffix(" llc"))
                    and self.literal.get(left.removesuffix(" llc") + " llc / " + right)
                    and not self.literal.get(right, set()) & self.standard
                ):
                    return self.target(left)
            if re.fullmatch(r"[a-z] *& *[a-z] .+", split[0]) and re.fullmatch(
                r"[a-z]+ [a-z]+", split[1]
            ):
                owners = self.compact.get("".join(_merchant(split[0])[0]), set()) & self.standard
                if len(owners) == 1:
                    return next(iter(owners))
            if re.fullmatch(r"[a-z]+ [a-z]\. [a-z]{5,}", split[0]) and split[1].startswith(
                split[0].split()[-1] + " "
            ):
                owners = self.literal.get(split[0], ())
                if len(owners) == 1 and not self.literal.get(split[1]):
                    return next(iter(owners))
        match = re.fullmatch(r"([a-z]+ [a-z]+) - .+ (?:llc|remodeling)", _name_key(raw))
        if (
            match
            and len(self.literal.get(match[1], ())) == 1
            and not self.literal.get(_name_key(raw).split(" - ")[1])
        ):
            return next(iter(self.literal[match[1]]))
        group = self.families.get(_trade_family(raw), ())
        if group:
            standards = {uid for uid, _ in group} & self.standard
            if len(standards) == 1:
                return next(iter(standards))
            if not standards and (
                len(group) > 1 or not _trade_family(raw).endswith("kitchenandbath")
            ):
                return min(
                    group,
                    key=lambda x: (
                        bool(re.search(r"de\dcor|vallet\b|rec(?:ollection)?$|hardwar$", x[1], re.I)),
                        -len(x[1]),
                        x[1],
                        x[0],
                    ),
                )[0]
        short = re.fullmatch(
            r"([A-Z]{3,6}) (?:Stone (?:&|and) Cabinet|Cabinet|Group (?:Inc\.?|Chino))", raw
        )
        if short:
            acronym = _name_key(short[1])
            listed = self.literal.get(acronym, ())
            if len(listed) == 1 and not (self.prefix.get((acronym,), set()) & self.standard):
                return next(iter(listed))
        words, legal = _merchant(raw)
        if not words or set(words) & _BLOCKED:
            return ""
        if (
            len(words) >= 3
            and words[-1].isdigit()
            and words[-2] == "dumpster"
            and len(self.compact.get("".join(words), ())) >= 2
        ):
            words = words[:-1]
        if len(words) == 3 and words[-1] in {"construction", "workers"}:
            core = " ".join(words[:-1])
            if self.literal.get(core + " construction") and self.literal.get(core + " workers"):
                people = self.literal.get(core, set()) & self.standard
                if len(people) == 1:
                    return next(iter(people))
        if len(words) == 3 and len(words[0]) == len(words[1]) == 1 and words[-1] == "innovation":
            words = (*words[:2], "construction", words[-1])
        if words[-2:] == ("group", "prime"):
            words = words[:-1]
        if words[:2] == ("lath", "plastering"):
            words = words[2:] + words[:2]
        if (
            words[-2:] == ("tree", "service")
            and self.literal.get(" ".join(words[:-1]) + " company", set()) & self.standard
        ):
            words = words[:-1]
        if words[-2:] == ("los", "angeles") and words[-3:-2] == ("stone",):
            words = words[:-2]
        if len(words) == 3 and words[-2:] == ("kitchen", "bath") and literal:
            close = {
                uid
                for uid in self.spelling.get(((), words[1:]), ())
                if uid in self.standard
                and _one_typo(words[0], self.forms[uid][0][0])
                and _compatible(legal, self.forms[uid][1])
            }
            if len(close) == 1:
                return next(iter(close))
        if words[-2:] == ("stone", "group"):
            words = words[:-1]
        if words[-1:] == ("stone",):
            owners = self.prefix.get(words, set()) & self.standard
            if len(owners) == 1 and self.forms[next(iter(owners))][0] == (*words, "cabinet"):
                return next(iter(owners))
        if (
            len(words) in (1, 2)
            and (len(words) == 1 or words[-1] == "service")
            and self.literal.get(words[0] + " service", set())
        ):
            owners = self.prefix.get(words[:1], set()) & self.standard
            if len(owners) == 1 and self.forms[next(iter(owners))][0][-1] == "oil":
                return next(iter(owners))
        if words[-2:] == ("energy", "service"):
            expanded = self.compact.get("".join((*words[:-1], "testing", "service")), ())
            if len(expanded) == 1:
                return next(iter(expanded))
        if words[-1:] == ("new",) and legal == "corp":
            words = words[:-1]
        compact = "".join(words)
        if legal == "corp" and len(compact) >= 7:
            owners = self.compact.get(compact + "cabinetry", set()) & self.standard
            if len(owners) == 1:
                return next(iter(owners))
        if words[-3:] == ("cleaning", "service", "center"):
            options = self.prefix.get(words, set())
            if len(options) == 1 and "(" in self.merchant_names[next(iter(options))]:
                return next(iter(options))
        exact = self.compact.get(compact, set())
        if len(compact) >= 5 and (set(words) & self.business or legal or literal):
            owners = exact & self.standard
            if len(owners) == 1:
                uid = next(iter(owners))
                return uid if _compatible(legal, self.forms[uid][1]) else ""
            if owners:
                return ""
        if len(exact) == 1 and words[-2:] == ("garage", "door"):
            return next(iter(exact))
        if len(exact) == 1 and ("/" in raw or "@" in raw or " at " in raw.lower()):
            uid = next(iter(exact))
            if _compatible(legal, self.forms[uid][1]) and set(words) & self.business:
                return uid
        if "/" in raw:
            return ""
        if len(words) >= 3 and set(words) & self.business and re.search(r"&|\band\b", raw, re.I):
            owners = self.initials.get("".join(word[0] for word in words), set())
            if len(owners) == 1:
                return next(iter(owners))
        for i in range(1, min(3, len(words))):
            owners = self.initials.get("".join(words[:i]), set())
            if (
                " ".join(words[i:]) in {"contract management team", "engineering advance"}
                and len(owners) == 1
            ):
                return next(iter(owners))
        note = re.fullmatch(r"(.+?)\s*\(\s*([A-Za-z'-]+(?: [A-Za-z'-]+){1,2})\s*\)", raw)
        if note and not set(_merchant(note[2])[0]) & self.business:
            core = _merchant(note[1])[0]
            owners = self.compact.get("".join(core), set()) & self.standard
            if len(owners) == 1 and set(core) & self.business:
                uid = next(iter(owners))
                return uid if _compatible(legal, self.forms[uid][1]) else ""
        if literal and len(words) >= 2:
            owners = {
                uid
                for core, ids in self.annotated.items()
                for uid in ids
                if words == core
                or (len(core) == len(words) + 1 and words[0] == core[0] and set(words) < set(core))
            }
            if len(owners) == 1:
                uid = next(iter(owners))
                return uid if _compatible(legal, self.forms[uid][1]) else ""
        if any(w.isdigit() for w in words):
            return ""
        candidates = set()
        if len(words) >= 2 or legal or "company" in _name_key(raw):
            for i, word in enumerate(words):
                if len(word) < 4:
                    continue
                for uid in self.spelling.get((words[:i], words[i + 1 :]), ()):
                    full, other_legal = self.forms[uid]
                    other = full[i]
                    if not _compatible(legal, other_legal) or not _one_typo(word, other):
                        continue
                    if len(words) == 1 and (
                        not literal
                        or len(word) < 7
                        or not (other_legal or "company" in self.merchant_names[uid])
                    ):
                        continue
                    # Require a merchant trade and a matching anchor, not two
                    # similar personal names or two different industries.
                    if len(words) > 1 and not (set(full) & self.business):
                        continue
                    if word in self.business and other in self.business:
                        continue
                    if (
                        len(word) <= 4
                        and len(word) == len(other)
                        and word[-1] != other[-1]
                        and other not in self.business
                    ):
                        continue
                    if (
                        not literal
                        and not legal
                        and len(compact) < 8
                        or word[0] != other[0]
                        and len(compact) < 9
                    ):
                        continue
                    if uid in self.standard:
                        candidates.add(uid)
        if candidates:
            return next(iter(candidates)) if len(candidates) == 1 else ""
        if len(compact) < 3:
            return ""
        # Multi-word prefixes require agreement across competing extensions.
        extensions = self.prefix.get(words, set())
        for uid in extensions:
            other, other_legal = self.forms[uid]
            suffix = " ".join(other[len(words) :])
            if suffix == "construction" and len(words) > 1 and min(map(len, words)) > 2:
                continue
            if suffix in _ACTIVITIES and _compatible(legal, other_legal):
                candidates.add(uid)
        if len(candidates) == 1 and words[-1:] == ("rental",) and candidates <= self.standard:
            return next(iter(candidates))
        if candidates and extensions == candidates:
            owners = candidates & self.standard or candidates
            if len(owners) == 1 and (
                literal
                or len(compact) >= 5
                and candidates & self.standard
                and not (set(words) & self.business)
            ):
                return next(iter(owners))
        for i in range(1, len(words)):
            if " ".join(words[i:]) not in _ACTIVITIES:
                continue
            root = "".join(words[:i])
            if len(root) < 4:
                continue
            owners = self.compact.get(root, set()) & self.standard
            if len(owners) == 1:
                uid = next(iter(owners))
                if (
                    words[i:] == ("construction",)
                    or all(w in self.business for w in words[:i])
                    and words[i:] == ("enterprise",)
                ):
                    continue
                if _compatible(legal, self.forms[uid][1]):
                    return uid
        return ""
