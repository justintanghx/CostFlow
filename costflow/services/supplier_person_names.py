"""Index personal payees and their documented trade names without merging joint payments."""

import re
import unicodedata
from collections import defaultdict

from costflow.project_map import _name_key


def _key(name):
    return " ".join(re.findall(r"[^\W_]+", _name_key(unicodedata.normalize("NFKC", name))))


def _variant(left, right):
    if left == right:
        return True
    if min(len(left), len(right)) < 4 or left[0] != right[0]:
        return False
    if len(left) == len(right):
        changes = [(a, b) for a, b in zip(left, right, strict=True) if a != b]
        return len(changes) == 1 and "".join(sorted(changes[0])) in {"mn", "sz"}
    if len(left) > len(right):
        left, right = right, left
    return (
        left + "s" == right
        or re.sub(r"(.)\1+", r"\1", right) == left
        or len(left) >= 5
        and re.sub(r"([aeiou])[ei]([a-z])", r"\1\2", right) == left
    )


class PersonNames:
    def __init__(self, rows):
        from .supplier_identity import _supplier_form

        self.targets = defaultdict(set)
        self.full_names = defaultdict(set)
        self.registered = defaultdict(set)
        self.spaced_supplements = defaultdict(set)
        self.official = defaultdict(set)
        self.first_names = defaultdict(set)
        self.aliases = defaultdict(set)
        for row in rows:
            name = unicodedata.normalize("NFKC", row.get("vendor_name") or "")
            uid = row["vendor_id"]
            if re.search(r"don['’]?t use|do not use|已停用", name, re.I):
                continue
            key = _key(name)
            self.registered[key].add(uid)
            if not row.get("is_supplemental"):
                self.official[key].add(uid)
            for alias in row.get("recognition_aliases") or ():
                self.aliases[_key(alias)].add(key)
            match = re.fullmatch(r"([^()/]+?)\s*\(([^()/]+)\)", name)
            person = match[1] if match else name
            parts = _key(person).split()
            if (
                len(parts) not in (2, 3)
                or not all(w.isalpha() for w in parts)
                or _supplier_form(person).business
                or re.search(r"[&,/]|(?:^|\s)and\s", person, re.I)
            ):
                continue
            self.first_names[parts[0]].add(parts[-1])
            if row.get("is_supplemental") and not match:
                if len(parts) == 2:
                    self.spaced_supplements["".join(parts)].add(key)
                continue
            if match:
                trade = match[2].strip()
                if not _supplier_form(trade).business or len(trade.split()) < 2:
                    continue
                self.targets[_key(name)].add(uid)
                self.targets[_key(trade)].add(uid)
                brand = trade.split()[0]
                if brand.isupper() and len(brand) >= 4:
                    self.targets[_key(brand)].add(uid)
                    self.targets[_key(person + " " + brand)].add(uid)
                    self.targets[parts[0]].add(uid)
            self.targets[_key(person)].add(uid)
            if len(parts) == 2:
                self.targets["".join(parts)].add(uid)
                # Short reversed payees require an observed two-word spelling
                # and one official owner. Do not reverse unlisted names.
                if min(map(len, parts)) >= 2 and 5 <= len("".join(parts)) < 7:
                    flipped = " ".join(reversed(parts))
                    self.targets[flipped].add(uid)
                    self.targets[flipped.replace(" ", "")].add(uid)
                if min(map(len, parts)) >= 2 and len("".join(parts)) >= 7:
                    self.targets["".join(reversed(parts))].add(uid)
                    if match:
                        self.targets[" ".join(reversed(parts))].add(uid)
            for anchor in (parts[0], parts[-1]):
                self.full_names[anchor].add((tuple(parts), uid, bool(match)))

    def target(self, raw):
        raw = re.sub(r"\s*\((?:we can )?zelle\b.*\)$", "", raw, flags=re.I)
        key = _key(raw)
        parts = key.split()
        if not parts or re.search(r"[,/&]|\band\b", raw, re.I):
            return ""
        # Removing a space from an attested payee cannot turn a weak reverse
        # spelling into a confirmed owner. Preserve direct and explicit aliases.
        if (len(parts) == 1 and key not in self.official and key not in self.aliases
                and key in self.spaced_supplements):
            names = self.spaced_supplements[key]
            return self.target(next(iter(names))) if len(names) == 1 else ""
        candidates = set(self.targets.get(key, ()))
        if (
            len(parts) == 2 and key not in self.official
            and len(self.registered.get(key, ())) == 1
            and min(map(len, parts)) >= 2 and max(map(len, parts)) >= 6
            and all(w.isalpha() for w in parts)
        ):
            reverse = " ".join(reversed(parts))
            candidates.update(self.targets.get(reverse, set()) & self.official.get(reverse, set()))
        if len(parts) == 2 and "".join(parts) in self.registered:
            candidates.update(self.targets.get("".join(parts), ()))
        if len(self.aliases.get(key, ())) == 1:
            for alias in self.aliases[key]:
                candidates.update(self.targets.get(alias, ()))
        if len(parts) == 1 and len(self.first_names.get(key, ())) > 1:
            return ""
        core = re.split(r"\s+(?:aka|[-–])\s+", raw, maxsplit=1, flags=re.I)[0]
        words = _key(core).split()
        if len(words) in (2, 3):
            for anchor in (words[0], words[-1]):
                for standard, uid, trade in self.full_names.get(anchor, ()):
                    actual = words[::-1] if trade and words[0] == standard[-1] else words
                    if len(actual) != len(standard):
                        continue
                    if len(actual) == 3 and actual[0] == standard[0] and actual[-1] == standard[-1]:
                        if len(standard[1]) == 1 and actual[1].startswith(standard[1]):
                            candidates.add(uid)
                    if (key in self.registered or trade or core != raw) and all(
                        _variant(a, b) for a, b in zip(actual, standard, strict=True)
                    ):
                        candidates.add(uid)
        return next(iter(candidates)) if len(candidates) == 1 else ""
