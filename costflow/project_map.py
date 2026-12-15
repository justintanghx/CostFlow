"""Project sheet loader + fuzzy address-to-Name resolver.

Source: the shared Master Data workbook, with a legacy fallback to a selected
workbook's ``Project`` sheet. Columns we look for: ``Project ID`` and ``Name``.
Other columns are read but ignored.

Resolution pipeline for an arbitrary text token (item 5):
    1. Split input on ``|`` (multi-project separator).
    2. For each token, try:
        a) Exact ``Name`` match (case-insensitive; uniqueness required).
        b) Exact ``Name`` substring match (case-insensitive).
        c) Door-number-only fuzzy: if token is digits ⇒ match against leading
           number in each Name; uniqueness required, else ambiguous.
        d) Street-token fuzzy: rapidfuzz ``WRatio`` ≥ 75 wins.
    3. Multiple name candidates remain ambiguous; project numbers never choose
       a project or rewrite the matched identity.
    4. Unmatched tokens recorded so the filter panel can show them.

`rapidfuzz` is preferred; if not installed we fall back to
``difflib.SequenceMatcher``.

Recognition retains the acbea800 identity boundaries: normalized spelling is
distinct from a substring or fuzzy candidate. Project candidates keep their
actual score and require confirmation except for the established unique-door
rule. Strict supplier recognition does not give a suggestion an effective owner
UID. Explicit unique aliases can confirm an identity; string similarity cannot
prove a company merge. Master-import lookup keeps its separate full index.
"""

from __future__ import annotations

import os
import re
import threading
import unicodedata
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pandas as pd

from costflow.project_addresses import (
    DIRECTIONS,
    DOC_NUMBER,
    SUFFIXES,
    WRONG_ADDRESS,
    expense_site_text,
    join_site_qualifiers,
    normalize_street_layout,
    separate_postal_address_list,
    site_mentions,
    site_part,
)

try:
    from rapidfuzz import fuzz
    from rapidfuzz import process as _rf_process

    _HAS_RAPIDFUZZ = True
except ImportError:  # pragma: no cover - fallback
    _rf_process = None  # type: ignore
    fuzz = None  # type: ignore
    _HAS_RAPIDFUZZ = False


PROJECT_SHEET_NAME = "Project"
VENDOR_SHEET_NAME = "Vendor"
MASTER_DATA_FILENAME = "Master Data in Speed Sage.xlsx"
ID_PARENT_SUFFIX = "-00"

# Street-type tokens normalized to a single canonical suffix for matching.
_STREET_SUFFIX_MAP = {
    "drive": "dr",
    "drv": "dr",
    "dr": "dr",
    "street": "st",
    "str": "st",
    "st": "st",
    "avenue": "ave",
    "av": "ave",
    "ave": "ave",
    "road": "rd",
    "rd": "rd",
    "boulevard": "blvd",
    "blvd": "blvd",
    "lane": "ln",
    "ln": "ln",
    "court": "ct",
    "ct": "ct",
    "place": "pl",
    "pl": "pl",
    "way": "way",
    "circle": "cir",
    "cir": "cir",
    "terrace": "ter",
    "ter": "ter",
    "parkway": "pkwy",
    "pkwy": "pkwy",
}
_STREET_SUFFIX_VALUES = frozenset(_STREET_SUFFIX_MAP.values())
_DESCRIPTION_ADDRESS_LABEL_RE = re.compile(
    r"\d+[a-z]? (?:[^\W\d_]+|\d+(?:st|nd|rd|th))(?: (?:[^\W\d_]+|\d+(?:st|nd|rd|th))){0,7}"
)
_LOCATED_DOOR_RE = re.compile(
    r"\b(?:at|for)\s+(?P<place>[1-9]\d{0,4})\s+(?:job ?site|work ?site|office|property|building)\b"
    r"|\b(?:job ?site|work ?site|property address|project address)\s*[:=]\s*(?P<label>[1-9]\d{0,4})(?=\s*(?:$|[;,]))",
    re.I,
)
_ADDRESS_DOOR_RE = re.compile(
    r"(?<!\w)(\d+[a-z]?)\s+(?:(?:[^\W\d_]+|\d+(?:st|nd|rd|th))\.?\s+){1,8}(?:"
    + "|".join(sorted(_STREET_SUFFIX_MAP, key=len, reverse=True)) + r")\b"
)
_DOOR_RE = re.compile(r"^(\d+[a-z]?)\b", re.IGNORECASE)


def is_project_placeholder(value: str) -> bool:
    """A multi-project heading is not a fuzzy alias for a directory entry."""
    return _name_key(value) in {"multiple projects", "multiple project"}


def project_label_address(value, resolver):
    """Recognize a source's address || annotation without discarding a project.

    Neither an empty positional cell nor a second address/name is annotation.
    Raw source and detail labels remain unchanged for evidence/display.
    """
    parts = re.split(r"\s+\|\|\s+", value)
    if len(parts) != 2 or not all(part.strip() for part in parts):
        return value
    if resolver.resolve_token(value).method in {"alias", "user_ignore"}:
        return value
    address, annotation = parts
    mentions = explicit_description_addresses(address)
    resolved = resolver.resolve_token(address)
    other = resolver.resolve_token(annotation)
    catalog_street = resolved.project_id and _name_key(address) == _name_key(resolved.project_name.split(",")[0])
    if ((len(mentions) != 1 and not catalog_street) or re.search(r"\d|[|]", annotation) or is_project_placeholder(annotation)
            or resolved.state not in {"confirmed", "suggested"}
            or not resolved.project_id or resolved.method == "fuzzy"
            or other.state != "unmatched"):
        return value
    return address


_PROJECT_NUMBER_LABEL = re.compile(r"^\s*([PS]\d+(?:-\d+)?)\s*\|(?!\|)\s*([^|]+?)\s*$", re.IGNORECASE)
_STREET_WITH_LOT_LIST = re.compile(r"(\d+)\s+([a-z][a-z .'-]+?)\s+(\d+(?:\s*&\s*\d+)+)", re.I)


def retained_project_evidence(label, original):
    """Recover a formerly split lot number only from its own explicit street label."""
    lot_list = _STREET_WITH_LOT_LIST.fullmatch(_name_key(original))
    if lot_list and _name_key(label) in [n.strip() for n in lot_list[3].split("&")]:
        return original
    return label
_VENDOR_NUMBER_LABEL = re.compile(r"^\s*(VEN\d+)\s*\|(?!\|)\s*([^|]+?)\s*$", re.IGNORECASE)
def _site_part_key(label):
    label = re.sub(r"(?<=\d)_[^|\r\n]+_\d+\s*$", "", label)
    if not re.search(r"\b(?:lots?|units?|suite|apt|j?adu)\b", label, re.I):
        return None
    sites = site_mentions(label, project_field=True)
    if len(sites) == 1 and sites[0].part:
        site = sites[0]
        return site.door, site.street, site.suffix, site.part
    short = re.fullmatch(r"([a-z][a-z .'-]+?)\s+((?:lots?|units?)\s*#?\d.*)", label.strip(), re.I)
    if short:
        part, rest = site_part(short[2])
        if part and not rest.strip():
            return "", _name_key(short[1]), "", part
    return None


def numbered_address_parts(label):
    """Expand explicit house numbers with one shared street, preserving unit labels."""
    # A bare numeric parenthesis after the door lists its alternate doors.
    # Keep other parentheses (units, APNs and annotations) on the original label.
    alternate = re.fullmatch(
        r"\s*(\d+[a-z]?)\s*\(\s*(\d+[a-z]?(?:\s*[/&,]\s*\d+[a-z]?)*(?:\s*/\s*ADU)?)\s*\)\s*([a-z].*)",
        label, re.I,
    )
    if alternate:
        doors = [alternate[1], *re.findall(r"\d+[a-z]?", alternate[2], re.I)]
        return [f"{door} {alternate[3]}" for door in dict.fromkeys(doors)]
    ranges = re.split(r"\s+(?:&|and)\s+(?=\d+-\d+\s+[a-z])", label, flags=re.I)
    if len(ranges) > 1 and all(re.match(r"^\s*\d+-\d+\s+", r) for r in ranges):
        return ranges
    match = re.fullmatch(r"\s*(\d+[a-z]?(?:\s*(?:&|and)\s*\d+[a-z]?)+)\s+(.+?)\s*", label, re.I)
    if not match:
        # Three or more enumerated doors are a list. Preserve a two-door
        # range as written; its interior addresses cannot be inferred.
        match = re.fullmatch(r"\s*(\d+(?:\s*[-/]\s*\d+){2,})\s+(.+?)\s*", label)
    if not match:
        return [label]
    numbers, street = match.groups()
    if not re.fullmatch(r"[\w .'’,-]+", street) or not re.match(r"[^\W\d_]", street):
        return [label]
    return [f"{door.strip()} {street}" for door in re.split(r"\s*(?:&|and|-|/)\s*", numbers, flags=re.I)]


def project_label_positions(value, resolver, count=None):
    if isinstance(value, str) and _PROJECT_NUMBER_LABEL.fullmatch(value):
        return [value]
    if (isinstance(value, str) and count in (None, 1)
            and (qualified_child := getattr(resolver, "_qualified_child", None))
            and qualified_child(value)):
        # A witnessed address plus child number describes one monetary slot.
        # Leave positional multi-amount forms to the ordinary alignment rules.
        return [value]
    ordinary = list(value) if isinstance(value, (list, tuple)) else str(value or "").split("|")
    if isinstance(value, str) and "||" not in value:
        grouped = []
        index = 0
        while index < len(ordinary):
            if index + 1 < len(ordinary):
                pair = "|".join(ordinary[index:index + 2])
                if _PROJECT_NUMBER_LABEL.fullmatch(pair):
                    grouped.append(pair)
                    index += 2
                    continue
            grouped.append(ordinary[index])
            index += 1
        return grouped
    if not isinstance(value, str) or (count is not None and len(ordinary) in (0, 1, count)):
        # Exact positional alignment wins, including an empty middle item.
        return ordinary
    normalized = join_site_qualifiers(value)
    if normalized != value:
        return project_label_positions(normalized, resolver, count=count)
    labels = re.split(r"(?<!\|)\|(?!\|)", value)
    if count is not None and len(labels) not in (1, count):
        return ordinary
    if all("||" not in label or project_label_address(label, resolver) != label
           or resolver.resolve_token(label).method in {"alias", "user_ignore"}
           for label in labels):
        return labels
    return ordinary


def _spaced_address_door(value: str) -> str:
    """Repair a joined numeric door/street only for a complete street address.

    A single letter remains a possible door suffix, not a guessed street. The
    resolver accepts repaired input only through an exact unique street core.
    """
    match = re.match(r"^(\d+)([^\W\d_]{2,})(?=\s)", value, re.UNICODE)
    if not match or match[2].casefold() in {"st", "nd", "rd", "th", "adu", "unit", "lot", "suite"}:
        return value
    candidate = match[1] + " " + value[len(match[1]):]
    return candidate if _ADDRESS_DOOR_RE.match(candidate.casefold()) else value


def explicit_description_addresses(value: str, resolver=None) -> list[str]:
    """Extract address mentions, never invoice numbers or bare door guesses.

    A source may abbreviate a named address as '123 Oak project'. Its street
    prefix still has to uniquely resolve at the caller; no fuzzy-only match is
    sufficient. Keep every mention so an unknown/conflicting one blocks use.
    """
    lines = str(value or "").splitlines()
    if resolver is not None and len(lines) > 1:
        mentions = []
        for line in lines:
            found = explicit_description_addresses(line, resolver)
            if not found and _DESCRIPTION_ADDRESS_LABEL_RE.fullmatch(_name_key(line)):
                # An unknown standalone address cannot disappear beside a known
                # one, including an ambiguous name or an incorrect street suffix.
                return []
            mentions.extend(found)
        return mentions
    text = _name_key(value)
    if resolver is not None and _site_part_key(text):
        return [text]
    # The complete description, or a complete address before the observed
    # "Gas for <person>" annotation, must resolve as one exact name. Never
    # truncate an unknown street suffix or select one address out of a list.
    candidate = text
    if resolver is not None and " gas for " in text:
        annotation = re.fullmatch(r"(.+?)\s+(?:-\s+)?gas for ([^\W\d_]+(?: [^\W\d_]+)*)", text)
        if not annotation:
            return []
        candidate = annotation[1]
    if resolver is not None and _DESCRIPTION_ADDRESS_LABEL_RE.fullmatch(candidate):
        resolved = resolver.resolve_token(candidate)
        if (resolved.project_id and resolved.method == "exact_name"
                and resolved.state in {"confirmed", "suggested"}):
            return [candidate]
    if candidate != text:
        # A complete suffix-bearing address can use the established core path,
        # but only when the whole pre-annotation value is a single address.
        if not _ADDRESS_DOOR_RE.fullmatch(candidate):
            return []
        return [candidate]
    matches = [(match.start(), match.end(), match.group(0))
               for match in _ADDRESS_DOOR_RE.finditer(text)]
    for match in re.finditer(
        r"(?<!\w)\d+[a-z]?\s+(?:[^\W\d_]+\s+){1,5}project\b", text
    ):
        if not any(start <= match.start() < end for start, end, _ in matches):
            matches.append((match.start(), match.end(), match.group(0)))
    return [address for _, _, address in sorted(matches)]

# 卡顿·修#13(2026-06-24): _normalized_core_hits 原对每个 token 全量扫 _norm_core_choices(真库 469 条)
# 各调 _doors_compatible(门牌号正则×2)。绝大多数候选门牌号不同被丢=纯浪费。按门牌号预分桶后, 有门牌号的
# token 只扫「同门牌号桶 + 无门牌号桶」(真库 469→~14)。算法等价(_doors_compatible 语义: 双方门牌号都非空
# 且不等才 False → 通过的候选恰=同门牌号∪无门牌号), 真库 oracle 证 0 diff。=0 退回全量扫。
_PERF_DOOR_BUCKET = os.environ.get("PERF_NORM_CORE_DOOR_BUCKET", "1") != "0"


# ---------------------------------------------------------------------------
# Data classes
# ---------------------------------------------------------------------------


@dataclass
class Project:
    project_id: str
    name: str
    door_number: str = ""  # leading numeric token in Name
    street_tokens: List[str] = field(default_factory=list)
    is_parent: bool = True  # False only when an explicit parent_id is stored
    parent_id: str | None = None  # explicit hidden parent UID for children
    project_number: str = ""  # display-only number; recognition uses name
    participates_in_cost: bool = False
    default_project_id: str = ""

    @property
    def display(self) -> str:
        number = str(self.project_number or "").strip()
        return f"{number}  {self.name}".strip() if number else self.name


@dataclass
class ProjectMatch:
    token: str  # original input token
    matched: Project | None  # exact project selected by name authority
    raw_match: Project | None = None  # same project before presentation
    method: str = ""  # exact_name / door / fuzzy / none
    score: float = 0.0
    ambiguous: List[Project] = field(default_factory=list)

    @property
    def is_matched(self) -> bool:
        return self.matched is not None and not self.ambiguous


@dataclass
class ProjectResolution:
    raw_token: str
    project_id: str = ""
    project_name: str = ""
    state: str = "unmatched"  # confirmed / suggested / unmatched / ambiguous / ignored
    method: str = ""
    score: float = 0.0
    candidates: List[Project] = field(default_factory=list)
    original_name: str = ""

    @property
    def key(self) -> str:
        if self.project_id:
            return self.project_id
        return f"raw:{self.original_name or self.raw_token}".strip()


@dataclass
class Vendor:
    vendor_id: str
    name: str
    vendor_number: str = ""  # display-only number; recognition uses name

    @property
    def display(self) -> str:
        number = str(self.vendor_number or "").strip()
        return f"{number}  {self.name}".strip() if number else self.name


@dataclass
class VendorResolution:
    raw_name: str
    vendor_id: str = ""
    vendor_name: str = ""
    state: str = "unmatched"
    method: str = ""
    score: float = 0.0
    # Attested equivalent fallback spelling when a master candidate is unbound.
    unlisted_name: str = ""

    @property
    def key(self) -> str:
        return self.vendor_id or f"raw:{self.raw_name}".strip()


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def _name_text(value) -> str:
    """Keep literal names (including 'nan'); only actual missing scalars are empty."""
    if value is None:
        return ""
    if not isinstance(value, str):
        try:
            if bool(pd.isna(value)):
                return ""
        except (TypeError, ValueError):
            pass
    return str(value).strip()

def _name_key(value) -> str:
    return " ".join(unicodedata.normalize("NFKC", _name_text(value)).casefold().split())

def _name_fragment_in(text: str, fragment: str) -> bool:
    return bool(fragment and fragment in text
                and re.search(r"(?<!\w)" + re.escape(fragment) + r"(?!\w)", text))

def _name_aliases(aliases):
    candidates = {}
    for label, identity in (aliases or {}).items():
        key, target = _name_key(label), _name_text(identity).upper()
        if key and target:
            candidates.setdefault(key, set()).add(target)
    return ({key: next(iter(values)) for key, values in candidates.items() if len(values) == 1},
            frozenset(key for key, values in candidates.items() if len(values) > 1))

def _street_suffix_compatible(first: str, second: str) -> bool:
    left = normalize_address_core(first).rsplit(" ", 1)[-1]
    right = normalize_address_core(second).rsplit(" ", 1)[-1]
    return left not in _STREET_SUFFIX_VALUES or right not in _STREET_SUFFIX_VALUES or left == right

def _streets_compatible(first: str, second: str) -> bool:
    if not _street_suffix_compatible(first, second):
        return False
    ignored = _STREET_SUFFIX_VALUES | {"n", "s", "e", "w", "ne", "nw", "se", "sw",
        "north", "south", "east", "west", "san", "santa", "saint", "mt", "mount", "&"}

    def words(value):
        return [token for token in _address_tokens(normalize_address_core(value))
                if token not in ignored and not re.fullmatch(r"\d+[a-z]?", token)]

    left, right = words(first), words(second)
    if not left or not right:
        return False

    if set(left) & set(right):
        return True

    def compound_head(head, parts):
        # Only the street's opening words can form a compound. Do not search
        # a city tail, build all word spans, or accept a partial-word prefix.
        if len(head) < 6 or len(parts) < 2:
            return False
        joined = ""
        for index, part in enumerate(parts[:4]):
            joined += part
            if not head.startswith(joined):
                return False
            if joined == head:
                return index > 0
        return False

    return (compound_head(left[0], right) or compound_head(right[0], left)
            or SequenceMatcher(None, "".join(left), "".join(right)).ratio() >= 0.86)

def _directory_address_cores(name: str) -> list[str]:
    """A parenthesis in a directory caption can explicitly name another address."""
    cores = expanded_address_cores(name)
    for alternate in re.findall(r"\(([^()]+)\)", name):
        if re.fullmatch(r"\d+[a-z]?\s+[\w .'-]+", alternate.strip(), re.I):
            cores.extend(expanded_address_cores(alternate))
    return list(dict.fromkeys(cores))


def _project_name_doors(name: str) -> set[str]:
    doors = {_door_number(core) for core in _directory_address_cores(name)} - {""}
    doors.update(match.group(1) for label in numbered_address_parts(name)
                 for match in _ADDRESS_DOOR_RE.finditer(_name_key(label)))
    return doors


def _leading_number(text: str) -> str:
    m = re.match(r"^\s*(\d+[A-Za-z]?)\b", _name_key(text))
    return m.group(1) if m else ""


def _tokenize_address(text: str) -> List[str]:
    if not text:
        return []
    tokens = re.split(r"[\s,，\.;/\\\-_#]+", _name_key(text))
    return [t for t in tokens if t and t not in {"st", "ave", "rd", "blvd", "ln", "dr"}]


def _normalize_token(tok: str) -> str:
    tok = (tok or "").strip().lower().rstrip(".")
    return _STREET_SUFFIX_MAP.get(tok, tok)


def _address_tokens(text: str) -> List[str]:
    """Split an address string into normalized tokens."""
    if not text:
        return []
    cleaned = re.sub(r"[,，\.;#/\\\-_#]+", " ", _spaced_address_door(_name_key(text))).replace("&", " & ")
    raw = re.split(r"\s+", cleaned.strip())
    return [_normalize_token(t) for t in raw if t]


def _original_caption_key(text: str) -> tuple[str, ...]:
    # Numeric ranges, fractional doors and standalone suite numbers carry
    # identity even when ordinary address punctuation is interchangeable.
    text = re.sub(r"(?<=\d)\s*-\s*(?=\d)", " addressrange ", text)
    text = re.sub(r"(?<=\d)\s*/\s*(?=\d)", " addressfraction ", text)
    text = re.sub(r"\b(unit|lot|suite|apt)\s*#\s*", r"\1 ", text, flags=re.I)
    return tuple(_address_tokens(text.replace("#", " unit ")))


def _door_number(text: str) -> str:
    m = _DOOR_RE.match(_spaced_address_door(_name_key(text)))
    return m.group(1).lower() if m else ""


def normalize_address_core(text: str) -> str:
    """Compact address key: door number + street name, suffix normalized.

    Examples:
        ``2 Lowery Drive, Atherton CA 94027`` → ``2 lowery dr``
        ``2 Lowey Dr.`` → ``2 lowey dr``
    """
    tokens = _address_tokens(text)
    if not tokens:
        return ""
    stop_tokens = {
        "apt",
        "apartment",
        "unit",
        "suite",
        "ste",
        "lot",
        "lots",
        "building",
        "bldg",
        "phase",
        "labor",
        "material",
        "materials",
        "fee",
    }
    core: List[str] = []
    for tok in tokens:
        if tok in stop_tokens:
            break
        core.append(tok)
        if tok in _STREET_SUFFIX_VALUES or tok in {"way", "cir", "ter", "pkwy"}:
            break
    return " ".join(core).strip()


def expanded_address_cores(text: str) -> List[str]:
    """Return canonical address cores plus split-door variants.

    Project parent names sometimes combine multiple lots/doors in one label,
    e.g. ``1152 & 1172 Pierce St``. Data rows may then contain only
    ``1152 Pierce St`` or ``1172 Pierce St``. For matching, both should point
    back to the same parent project.
    """
    label = _PROJECT_NUMBER_LABEL.fullmatch(text or "")
    if label:
        # A directory number and caption are one identity. The caller resolves
        # the complete label, preserving Unit/Lot and number/name conflicts.
        return [normalize_address_core(label[2])]
    core = normalize_address_core(text)
    embedded = [normalize_address_core(match.group(0)) for match in _ADDRESS_DOOR_RE.finditer(_name_key(text))]
    if not core:
        return list(dict.fromkeys(embedded))
    out: List[str] = [core]
    tokens = core.split()
    if len(tokens) < 3:
        return list(dict.fromkeys(out + embedded))
    suffix_idx = next(
        (
            i
            for i, tok in enumerate(tokens)
            if tok in _STREET_SUFFIX_VALUES or tok in {"way", "cir", "ter", "pkwy"}
        ),
        -1,
    )
    if suffix_idx < 1:
        return list(dict.fromkeys(out + embedded))
    street_tail = tokens[suffix_idx - 1 : suffix_idx + 1]
    leading = tokens[: suffix_idx - 1]
    doors = [tok for tok in leading if re.fullmatch(r"\d+[a-z]?", tok, re.IGNORECASE)]
    for door in doors:
        variant = " ".join([door] + street_tail).strip()
        if variant and variant not in out:
            out.append(variant)
    return list(dict.fromkeys(out + embedded))


def address_prefix_core(text: str) -> str:
    """Door + first street word, used for weak city/suffix tolerant matching."""
    tokens = _address_tokens(text)
    if len(tokens) < 2:
        return ""
    if not re.fullmatch(r"\d+[a-z]?", tokens[0], re.IGNORECASE):
        return ""
    return " ".join(tokens[:2]).strip()


def _doors_compatible(a: str, b: str) -> bool:
    da, db = _door_number(a), _door_number(b)
    if da and db:
        return da == db
    return True


def _doors_compatible_multi(input_str: str, project: "Project") -> bool:
    """★Owner 2026-06-24 铁律(项目名称识别·门牌号严格匹配): 多门牌号项目版门牌号闸。

    ``input`` 的门牌号必须**等于**项目所有 expanded address cores 提取出的门牌号集合中的**任一**;
    input 无门牌号或项目无可解析门牌号 → 放行(同 ``_doors_compatible`` 哲学)。

    覆盖单门牌号版的局限: ``_door_number("1334 & 1348 Miller Ave")`` 只返 ``"1334"``, 漏掉 ``"1348"``;
    owner 铁律要求 input ``"1348 Miller"`` 也能匹配上(1348 确实在项目里)。本 helper 通过既有
    ``expanded_address_cores()``(每个门牌号变体 1 个 core)枚举项目全部门牌号; input 门牌号在集合内
    即放行, 否则严拒(11893 与 11891 各自项目, 不许被模糊串成同一个)。
    """
    input_door = _door_number(input_str)
    if not input_door:
        return True
    project_doors = _project_name_doors(project.name)
    if not project_doors:
        return True
    return input_door in project_doors


class ProjectIndex:
    """Search structure over the Project sheet."""

    def __init__(
        self,
        projects: Sequence[Project],
        *,
        legacy_fuzzy_identity_labels: bool = False,
        original_names: Iterable[str] = (),
        source_aliases: dict[str, str] | None = None,
        reference_captions: Iterable[tuple[str, str]] = (),
        original_scopes: Iterable[str] = (),
        door_evidence_names: Iterable[str] | None = None,
    ):
        self.source_aliases = source_aliases or {}
        self.reference_captions = {}
        self.resubmissions = {}
        self.observe_reference_captions(reference_captions)
        # Ordered financial captions are fallback scopes only. They never
        # become fuzzy master candidates or acquire a standard project ID.
        self.original_sites = {}
        self.site_observations = {}
        self.observed_captions = set()
        self.campus_tenders = set()
        self.original_scopes = {}
        self.all: List[Project] = list(projects)
        self.legacy_fuzzy_identity_labels = bool(legacy_fuzzy_identity_labels)
        self.by_id: Dict[str, Project] = {p.project_id.upper(): p for p in self.all if p.project_id}
        self.by_number: Dict[str, Project] = {
            p.project_number.upper(): p for p in self.all if p.project_number
        }
        self.by_name_lower: dict[str, Project] = {_name_key(p.name): p for p in self.all if p.name}
        self.by_name_lower_all: Dict[str, List[Project]] = {}
        for project in self.all:
            if project.name:
                self.by_name_lower_all.setdefault(_name_key(project.name), []).append(project)
        # Door-number -> every project name sharing that leading number.
        self.by_door: Dict[str, List[Project]] = {}
        self._project_doors: dict[int, frozenset[str]] = {}
        for p in self.all:
            doors = _project_name_doors(p.name)
            if p.door_number:
                doors.add(_name_key(p.door_number))
            self._project_doors[id(p)] = frozenset(doors)
            for door in doors:
                self.by_door.setdefault(door, []).append(p)
        # Explicit hierarchy is presentation metadata only.  It may never
        # rewrite the project selected by name recognition.
        self.child_to_parent: Dict[str, Project] = {}
        for p in self.all:
            if p.parent_id and p.parent_id.upper() in self.by_id:
                self.child_to_parent[p.project_id.upper()] = self.by_id[p.parent_id.upper()]
        # Cache the fuzzy choice list once (full label + normalized street core).
        self._fuzzy_choices: List[Tuple[str, Project]] = [
            (_name_key(p.name), p)
            for p in self.all
            if sum(character.isalnum() for character in _name_key(p.name)) >= 3
        ]
        self._fuzzy_choice_labels = [choice for choice, _project in self._fuzzy_choices]
        self._norm_core_choices: List[Tuple[str, Project]] = [
            (core, p) for p in self.all if sum(character.isalnum() for character in _name_key(p.name)) >= 3
            for core in _directory_address_cores(p.name)
        ]
        self._norm_core_choice_labels = [choice for choice, _project in self._norm_core_choices]
        self._exact_core_projects: dict[str, list[Project]] = {}
        for core, project in self._norm_core_choices:
            hits = self._exact_core_projects.setdefault(core, [])
            if not any(existing is project for existing in hits):
                hits.append(project)
        self._prefix_core_choices: List[Tuple[str, Project]] = [
            (address_prefix_core(core), p)
            for core, p in self._norm_core_choices
            if address_prefix_core(core)
        ]
        # 修#13: 按门牌号预分桶(只在构建时一次), 供 _normalized_core_hits 收窄扫描范围。
        self._norm_core_by_door: Dict[str, List[Tuple[str, Project]]] = {}
        self._norm_core_doorless: List[Tuple[str, Project]] = []
        for _core, _p in self._norm_core_choices:
            _d = _door_number(_core)
            if _d:
                self._norm_core_by_door.setdefault(_d, []).append((_core, _p))
            else:
                self._norm_core_doorless.append((_core, _p))
        self._lock = threading.RLock()
        self.catalog_sites = {}
        for project in self.all:
            # Directory evidence may include an alternate door in parentheses.
            full_sites = [s for label in numbered_address_parts(project.name)
                          for s in site_mentions(label, project_field=True)]
            endpoints = [replace(s, door=door) for s in full_sites
                         if re.fullmatch(r"\d+-\d+", s.door) for door in s.door.split("-")]
            full_sites.extend(endpoints)
            alternatives = (site for label in _directory_address_cores(project.name)
                            for site in site_mentions(label, project_field=True)
                            if not any(site.door == end.door for end in endpoints)
                            and not any(replace(site, part=full.part).same_street(full)
                                       for full in full_sites))
            for site in (*full_sites, *alternatives):
                if site.door:
                    self.catalog_sites.setdefault(site.door, {}).setdefault(project.project_id, set()).add(site)
        # A directory child may be named only "Lot 12". Its explicit parent
        # supplies the address; _wrap selects the configured accounting owner.
        for project in self.all:
            parent = self.child_to_parent.get(project.project_id.upper())
            qualifier, remainder = site_part(project.name.strip())
            if parent and qualifier and not remainder.strip():
                for owners in self.catalog_sites.values():
                    base = owners.get(parent.project_id, ())
                    if base:
                        owners.setdefault(project.project_id, set()).update(
                            replace(site, part=qualifier) for site in base if not site.part)
        # A directory can label the same lot by its new street address and
        # its original development door. Only inherit an unambiguous base road.
        for project in self.all:
            for door, qualifier in re.findall(r"[（(]\s*(\d+)\s+(lot\s+\d+[a-z]?)\s*[）)]", project.name, re.I):
                owners = self.catalog_sites.get(door, {})
                bases = {s for uid, sites in list(owners.items())
                         if self.by_id[uid.upper()].default_project_id
                         for s in sites if not s.part}
                if len({s.street for s in bases}) == 1:
                    part, _ = site_part(qualifier)
                    owners.setdefault(project.project_id, set()).update(replace(s, part=part) for s in bases)
        self.street_sites = {}
        for owners in self.catalog_sites.values():
            for sites in owners.values():
                for site in sites:
                    self.street_sites.setdefault(site.street, set()).add(site)
        self.directory_streets = {site.street for owners in self.catalog_sites.values()
                                  for sites in owners.values() for site in sites}
        self.directory_cities = {site.city for owners in self.catalog_sites.values()
                                 for sites in owners.values() for site in sites if site.city}
        # A development can use a street range as its alternative address.
        # A city-qualified range caption identifies the development, not any
        # individual numbered lot on the same road.
        self.development_ranges = {}
        for project in self.all:
            for alternate in re.findall(r"\((\d+[-–]\d+\s+[^()]+)\)", project.name):
                streets = site_mentions(alternate, project_field=True)
                primary = site_mentions(project.name.split("(")[0], project_field=True)
                if len(streets) == len(primary) == 1 and primary[0].city and streets[0].suffix:
                    city = primary[0].city
                    key = ("".join(streets[0].street.split()), city)
                    self.development_ranges.setdefault(key, set()).add(project.project_id)
        self.city_cache = {}
        self.door_evidence = {}
        self.declared_streets = {}
        self.observed_street_lots = {}
        self.declared_sites_by_street = {}
        self.observe_original_names(original_names, door_evidence_names=door_evidence_names)
        self.bind_original_scopes(original_scopes)
        self.parcel_lots = {}
        self.separate_parcels = set()
        self._site_parts = {}
        for project in self.all:
            for component in re.split(r"\s*/\s*|\s*\(", project.name):
                key = _site_part_key(component)
                if key and project not in self._site_parts.get(key, ()):
                    self._site_parts.setdefault(key, []).append(project)
                    if not key[0] and key[2]:
                        abbreviated = (key[0], key[1], "", key[3])
                        if project not in self._site_parts.get(abbreviated, ()):
                            self._site_parts.setdefault(abbreviated, []).append(project)

        # A cadastral lot recorded with its own civic address and parcel number
        # identifies a physical destination even without a display profile.
        parcel_refs = {}
        for project in self.all:
            street, separator, address = project.name.partition("/")
            parcel = re.search(r"\bAPN\s*:\s*([\d-]+)", address, re.I)
            key = _site_part_key(street.strip())
            if (project.parent_id and separator and parcel and key and not key[0]
                    and re.fullmatch(r"lot \d+[a-z]?", key[3], re.I)
                    and re.match(r"\s*\d+\s*[-\w ]*", address)):
                parcel_refs.setdefault((project.parent_id, parcel[1]), []).append((key, project))
        for records in parcel_refs.values():
            if len(records) == 1:
                key, project = records[0]
                self.separate_parcels.add(project.project_id)
                self.parcel_lots.setdefault(key[1], {}).setdefault(key[3], []).append(project)

    def _located_site(self, site):
        if not site.city:
            return site
        key = (site.city, site.city_hint)
        if key not in self.city_cache:
            city = re.sub(r"\s+(?:j?adu|main house)$", "", site.city)
            if city not in self.directory_cities:
                near = [known for known in self.directory_cities
                        if len(city) >= 5 and SequenceMatcher(None, city, known).ratio() >= 0.90]
                if len(near) == 1:
                    city = near[0]
                elif site.city_hint:
                    # A trailing note is a city only when corroborated by the directory.
                    city = ""
            self.city_cache[key] = city
        return replace(site, city=self.city_cache[key], city_hint=False)

    def _reviewed_lot(self, site):
        # A reviewed former lot address takes precedence over its base road.
        # Preserve a more specific independently registered unit if present.
        if site.part and not self._site_parts.get((site.door, site.street, site.suffix, site.part)):
            lot = re.fullmatch(r"(lot \w+)(?: (?:j?adu))?", site.part)
            if lot:
                uid = self.source_aliases.get(_name_key(replace(site, part=lot[1]).caption))
                if uid and uid.upper() in self.by_id:
                    return self._wrap(site.caption, self.by_id[uid.upper()], "alias", 1.0)
        return None

    def _complete_street_label(self, site):
        """Complete a short street only from full addresses that agree at this door."""
        if not site.door or site.suffix or not site.street:
            return site
        attested = set(self.door_evidence.get(site.door, ()))
        for labels in self.catalog_sites.get(site.door, {}).values():
            attested.update(labels)
        if not site.part and not site.city and len(site.street) >= 5:
            # Some official streets have no road type. Require a complete
            # word prefix, one local witness with ZIP, and no rival street.
            completions = {s.street for s in attested if s.street.startswith(site.street + " ")}
            if len(completions) == 1 and not any(
                    s.street == site.street and (s.suffix or s.city) for s in attested):
                complete = next(iter(completions))
                if any(s.street == complete and s.city and s.postal_code and not s.part and not s.suffix
                       for labels in self.catalog_sites.get(site.door, {}).values() for s in labels):
                    return replace(site, street=complete)
        candidates = []
        for label in attested:
            if not label.suffix or (site.part and label.part and label.part != site.part):
                continue
            road = re.sub(r"\s+(?:ca|california)$", "", site.street)
            if label.city and road.endswith(" " + label.city):
                road = road[:-(len(label.city) + 1)]
            elif (not site.city and not label.city and road.startswith(label.street + " ")
                  and road[len(label.street)+1:] in self.directory_cities
                  and not any(s.street == road and s.suffix for s in attested)):
                road = label.street
            elif site.city and label.city and site.city != label.city:
                continue
            if road in DIRECTIONS and road not in label.direction:
                continue
            if (road == label.street
                    or road == label.street + " city" and not site.city
                    or (len(road) >= 5 and label.street.startswith(road) and any(
                        witness.street.startswith(road + " ")
                        and witness.street.replace(" ", "") == label.street
                        for witness in self.original_sites.get(site.door, ())))
                    or len(road) >= 4 and label.street.startswith(road + " ")
                    or len(road) == 1 and label.street.startswith(road)
                    or len(road) >= 6 and sorted(road) == sorted(label.street)):
                candidates.append(label)
        roads = {(row.street, row.suffix) for row in candidates}
        cities = {row.city for row in candidates if row.city}
        if len(roads) == 1 and len(cities) <= 1:
            street, suffix = next(iter(roads))
            return replace(site, street=street, suffix=suffix,
                           city=site.city or next(iter(cities), ""))
        return site

    def match_site(self, site):
        site = self._complete_street_label(self._located_site(site))
        owners = self.catalog_sites.get(site.door, {})
        reviewed = self._reviewed_lot(site)
        if reviewed:
            return reviewed
        if not owners:
            # A copied development range can lose the first digit. Require
            # an exact directory range sharing both the other endpoint and road.
            if (not site.part and site.suffix and (span := re.fullmatch(r"(\d{4,5})-(\d{5,6})", site.door))
                    and len(span[1]) + 1 == len(span[2]) and int(span[2]) - int(span[1]) > 1000):
                full = span[2][0] + site.door
                if 0 < int(span[2]) - int(span[2][0] + span[1]) < 100:
                    candidates = [uid for uid, sites in self.catalog_sites.get(full, {}).items()
                                  if any(s.suffix == site.suffix and replace(site, door=full).same_street(s)
                                         for s in sites)]
                    if len(candidates) == 1:
                        return self._wrap(site.caption, self.by_id[candidates[0].upper()], "address_evidence", 0.9)
            suffixed = re.fullmatch(r"(\d+)([a-z])", site.door)
            if suffixed and self.catalog_sites.get(suffixed[1]):
                if suffixed[2] in DIRECTIONS:
                    direction = suffixed[2]
                    base = replace(site, door=suffixed[1], street=direction + " " + site.street)
                else:
                    base = replace(site, door=suffixed[1])
                return self.match_site(base)
            return None
        if site.part:
            specific = [self.by_id[uid.upper()] for uid, labels in owners.items()
                        if any(label.part == site.part and site.same_street(label) for label in labels)]
            if len(specific) == 1:
                return self._wrap(site.caption, specific[0], "site_part", 1.0)
            # A source explicitly naming both "ADU" and its unit links that
            # unit to a listed ADU only when no other unit or lot competes.
            if not specific and re.fullmatch(r"(?:adu )?unit \w+", site.part):
                unit = site.part.removeprefix("adu ")
                related = [s for s in self.door_evidence.get(site.door, ())
                           if s.part and site.same_street(replace(s, part=site.part))]
                units = {s.part for s in related if s.part.startswith("adu unit ")}
                subprojects = {uid for uid, labels in owners.items()
                               if any(s.part and site.same_street(replace(s, part=site.part)) for s in labels)}
                if (units == {"adu " + unit} and len(subprojects) == 1
                        and len({s.city for s in related if s.city}) <= 1):
                    uid = next(iter(subprojects))
                    if any(s.part == "adu" and site.same_street(replace(s, part=site.part))
                           and not (s.postal_code and site.postal_code and s.postal_code != site.postal_code)
                           for s in owners[uid]):
                        return self._wrap(site.caption, self.by_id[uid.upper()], "site_part", 1.0)
            defaults = [self.by_id[uid.upper()] for uid, labels in owners.items()
                        if self.by_id[uid.upper()].default_project_id
                        and any(self._compatible_stem(site, label) for label in labels)]
            if len(defaults) == 1 and not specific and not any(
                    label.part == site.part for labels in owners.values() for label in labels):
                if self.source_aliases.get(_name_key(site.caption)) == defaults[0].default_project_id:
                    return self._wrap(site.caption, defaults[0], "address_evidence", 1.0)
                return ProjectMatch(token=site.caption, matched=None, method="unlisted_part")
        if site.city:
            cities = {label.city for labels in owners.values() for label in labels
                      if label.city and site.same_street(replace(label, city=site.city))}
            completions = {city for city in cities if
                           (len(site.city) >= 5 and city.startswith(site.city)
                            and city[len(site.city):].isalpha())
                           or (len(site.city) >= 2 and site.city == "".join(w[0] for w in city.split()))}
            if site.postal_code and site.city not in cities:
                # The same door, street, unit and ZIP can corroborate the
                # directory locality when the stated city has no catalog match.
                corroborated = {label.city for labels in owners.values() for label in labels
                    if label.city and label.postal_code == site.postal_code
                    and site.same_street(replace(label, city=site.city))}
                if len(corroborated) == 1:
                    site = replace(site, city=corroborated.pop())
            if site.city not in cities and len(completions) == 1:
                site = replace(site, city=next(iter(completions)))
        for approximate in (False, True):
            matches = []
            for uid, labels in owners.items():
                if site.city and any(label.city for label in labels) and not any(
                        label.city == site.city for label in labels):
                    continue
                if any(label.part for label in labels) and not site.part:
                    # A bare base address does not select a specific accounting unit.
                    continue
                if any(site.same_street(label, approximate=approximate) for label in labels):
                    matches.append(self.by_id[uid.upper()])
            if len(matches) > 1 and not site.part:
                # An individually listed address takes precedence over a
                # combined development that also contains that same address.
                individual = [p for p in matches if len(numbered_address_parts(p.name)) == 1
                              and not re.match(r"^\s*\d+\s*-\s*\d+\b", p.name)]
                if len(individual) == 1:
                    matches = individual
                # A directory child may repeat its parent's street and add a
                # work-package label. Select the common parent only if it also
                # matched the actual address.
                roots = {project.parent_id or project.project_id for project in matches}
                if len(roots) == 1:
                    matches = [project for project in matches if project.project_id in roots] or matches
            if len(matches) == 1:
                return self._wrap(site.caption, matches[0], "address_evidence", 1.0 if not approximate else 0.85)
            if matches:
                return ProjectMatch(token=site.caption, matched=None, method="address_evidence", ambiguous=matches)
        # A misspelled road type is recoverable only with corroborating city,
        # door, street and subaddress. Never alter an explicit conflicting type.
        stem, _, tail = site.street.rpartition(" ")
        if stem and site.city and not site.suffix and len(tail) >= 3:
            recovered = [self.by_id[uid.upper()] for uid, labels in owners.items() if any(
                label.city == site.city and len(tail) == len(label.suffix)
                and sum(a != b for a,b in zip(tail, label.suffix, strict=True)) == 1
                and replace(site, street=stem, suffix=label.suffix).same_street(label)
                for label in labels)]
            if len(recovered) == 1:
                return self._wrap(site.caption, recovered[0], "address_evidence", 0.85)
        # Resolve incomplete street forms to an accounting owner only when the
        # directory supplies a unique compatible destination at this door.
        prefix = (not site.suffix and not site.part and any(
            site.street.startswith(label.street + " ") and len(label.street) >= 4
            for labels in owners.values() for label in labels))
        # Narrative-only street evidence can arrive before a projected caption
        # exists. A sole office suite at the exact street is already supported
        # by the directory. Do not depend on whether another batch ran first.
        sole_suite = (not site.part and site.suffix and len(owners) == 1 and any(
            label.part.startswith("suite ") and label.suffix == site.suffix
            and label.street == site.street and site.same_street(replace(label, part=""))
            and not (site.postal_code and label.postal_code and site.postal_code != label.postal_code)
            for label in next(iter(owners.values()))))
        if not prefix and not sole_suite and not any(
                self._compatible_stem(site, known) for known in self.door_evidence.get(site.door, ())):
            return None
        owners_by_street = {}
        for uid, labels in owners.items():
            project = self.by_id[uid.upper()]
            owner = self._wrap(site.caption, project, "address_evidence", 0.86)
            for label in labels:
                if not owner.is_matched or not self._compatible_stem(site, label):
                    continue
                owners_by_street.setdefault(owner.matched.project_id, []).append((label, owner))
        if len(owners_by_street) == 1:
            entries = next(iter(owners_by_street.values()))
            # An explicitly different unit does not identify a directory unit.
            if any(not label.part or not site.part or label.part == site.part for label, _ in entries):
                return entries[0][1]
        return None

    def _compatible_stem(self, site, label):
        if site.direction and label.direction and site.direction != label.direction:
            return False
        if site.city and label.city and site.city != label.city:
            return False
        street = site.street
        if label.city and street.endswith(" " + label.city):
            street = street[:-(len(label.city) + 1)]
        a = " ".join(w for w in street.split() if w not in DIRECTIONS)
        b = " ".join(w for w in label.street.split() if w not in DIRECTIONS)
        if not a or not b:
            return False
        if a == b:
            return True
        if (site.suffix and site.suffix == label.suffix and not site.city and not site.postal_code
                and min(len(a), len(b)) >= 3 and a.isalpha() and b.isalpha()):
            if (len(a) == len(b) and len(a) >= 4 and a[0] == b[0] and a[-1] == b[-1]
                    and sum(x != y for x, y in zip(a, b, strict=True)) == 1):
                return True
            if re.sub(r"(.)\1+", r"\1", a) == re.sub(r"(.)\1+", r"\1", b):
                return True
        # Vowel substitutions or transpositions preserve the consonant sequence.
        # Require the same house, road type, word length and initial letters.
        consonants = re.sub("[aeiou]", "", a)
        if (site.suffix and site.suffix == label.suffix and len(a) == len(b) and len(a) >= 6
                and a[:2] == b[:2] and len(consonants) >= 4 and consonants == re.sub("[aeiou]", "", b)):
            return True
        if a.startswith("suite ") and label.direction == ("s",) and a.removeprefix("suite ") == b:
            return True
        if re.search(r"\d", a + b) and re.findall(r"\d+", a) != re.findall(r"\d+", b):
            return False
        if (site.suffix == label.suffix and len(a) >= 6 and a[:3] == b[:3]
                and SequenceMatcher(None, a, b).ratio() >= 0.70):
            return True
        if (site.part and min(len(a),len(b)) >= 5 and a[:2] == b[:2]
                and SequenceMatcher(None, sorted(a), sorted(b)).ratio() >= 0.82):
            return True
        if a.startswith(b + " ") or b.startswith(a + " "):
            return min(len(a), len(b)) >= 4
        if label.suffix and a == b + label.suffix:
            return True
        return min(len(a), len(b)) >= 4 and SequenceMatcher(None, a, b).ratio() >= 0.84

    def observe_reference_captions(self, pairs):
        for reference, caption in pairs:
            if reference.startswith("resubmit:"):
                _, key, request, amount, status, invoice = reference.split(":")
                self.resubmissions.setdefault(key, set()).add((request, amount, status, invoice, caption))
                continue
            if caption and re.search(r"\d", caption):
                self.reference_captions.setdefault(reference, set()).add(caption)

    def observe_original_names(self, names, *, door_evidence_names=None):
        names = set(names)
        # Only original project fields (never a generated leaf or budget label)
        # can link a bare job-site number to an unlisted street.
        for caption in names if door_evidence_names is None else set(door_evidence_names):
            for component in re.split(r"[|\n]", str(caption)):
                if not re.match(r"^\s*\d+[a-z]?(?:[-/]\d+)?\s+", component, re.I):
                    if re.search(r"\blots?\s*#?\s*\d+", component, re.I):
                        for site in site_mentions(component, project_field=True):
                            if not site.door and site.suffix and site.part:
                                self.observed_street_lots.setdefault((site.street, site.suffix), set()).add(site.part)
                    continue
                for site in site_mentions(component, project_field=True):
                    if site.door and site.street:
                        self.declared_sites_by_street.setdefault(site.street, set()).add(site)
                    if site.door and not site.suffix and re.fullmatch(r"[a-z]{4,}", site.street):
                        self.declared_streets.setdefault(site.door, set()).add(site)
                    if site.door and (site.suffix or (site.city and not site.city_hint
                                                     and (site.postal_code or site.city in self.directory_cities))):
                        located = self._located_site(site)
                        # A bare door cannot dismiss a conflicting trailing city
                        # just because the city is absent from the standard directory.
                        self.door_evidence.setdefault(site.door, set()).add(located if located.city else site)
        for caption in sorted(names - self.observed_captions):
            self.observed_captions.add(caption)
            if re.fullmatch(r"[a-z][\w /&'-]{3,65} campus (?:rfi|rfp)", caption, re.I):
                self.campus_tenders.add(caption)
            for site in site_mentions(caption, project_field=True):
                site = self._located_site(site)
                self.original_sites.setdefault(site.door, set()).add(site)
                self.site_observations[site] = self.site_observations.get(site, 0) + 1

    def bind_original_scopes(self, names):
        for name in names:
            sites = site_mentions(name, project_field=True)
            if len(sites) != 1:
                continue
            site = self._located_site(sites[0])
            # An established financial key may retain historical punctuation.
            # Do not adopt a whole invoice narrative as a project's display name.
            if _original_caption_key(name) != _original_caption_key(site.caption):
                continue
            self.original_scopes.setdefault(site.door, {}).setdefault(site, name)
            self.original_sites.setdefault(site.door, set()).add(site)

    def original_caption(self, site):
        # Resolve against the whole source vocabulary, independent of row order.
        site = self._complete_street_label(self._located_site(site))
        neighbors = self.original_sites.get(site.door, ())
        # A payroll label may append a tenant, facility and city initials.
        # Keep the address only if another original form actually names it.
        if site.door and not site.suffix and not site.part and not site.city:
            facility = re.fullmatch(r"([a-z]{4,}) [a-z]+ (?:warehouse|showroom|office)(?: [a-z]{2})?", site.street)
            if facility:
                witnessed = {s for s in self.declared_streets.get(site.door, ())
                             if s.street == facility[1] and not s.part}
                if len(witnessed) == 1:
                    site = next(iter(witnessed))

        def stem(street):
            street = re.sub(r"^the ", "", street)
            street = re.sub(r"^mac(?=[a-z])", "mc", street)
            return re.sub(r"^cam(?= de )", "camino", street)
        spellings = [s for s in neighbors if (s.suffix or s.city and s.postal_code) and (
            stem(s.street) == stem(site.street) or (
                len(site.street) >= 6 and s.street[:2] == site.street[:2]
                and sorted(s.street) == sorted(site.street)))
            and (not s.city or not site.city or s.city == site.city)]
        located = {s.street for s in spellings if s.city}
        if len(located) == 1 or len({s.street for s in spellings}) == 1:
            chosen = min(spellings, key=lambda s: (not s.city, s.street, s.suffix))
            if site.street != chosen.street:
                site = replace(site, street=chosen.street, suffix=chosen.suffix)
        if site.part and not site.suffix:
            # For an unlisted unit, use the directory street as spelling
            # evidence only. Keep the complete qualifier on the raw identity.
            road_types = {label.suffix for labels in self.catalog_sites.get(site.door, {}).values()
                          for label in labels if label.suffix and site.same_street(replace(label, part=site.part))}
            if len(road_types) == 1:
                site = replace(site, suffix=next(iter(road_types)))
        if site.door and not site.suffix and not site.part:
            def consonants(street):
                return re.sub(r"[aeiouy]", "", street.casefold())
            sounds = {s.street for s in neighbors if s.suffix
                      and s.direction == site.direction and len(s.street) >= 6
                      and (not site.city or not s.city or site.city == s.city)
                      and consonants(s.street) == consonants(site.street)}
            if len(sounds) == 1:
                site = replace(site, street=sounds.pop())
        # For an unlisted property a short base caption and one observed unit
        # describe a single candidate. Two different qualifiers remain distinct.
        related = [s for s in neighbors if s.street == site.street
                   and (not s.city or not site.city or s.city == site.city)]
        parts = {s.part for s in related if s.part}
        cities = {s.city for s in related if s.city}
        if site.door and site.street and len(cities) <= 1 and not any(
                self._compatible_stem(site, label) for labels in self.catalog_sites.get(site.door, {}).values()
                for label in labels):
            attested = {s.suffix for s in self.door_evidence.get(site.door, ())
                        if s.street == site.street and s.suffix and (not site.city or not s.city or site.city == s.city)}
            if len(attested) > 1:
                located_types = {s.suffix for s in related if s.city and s.suffix}
                if len(located_types) == 1 and len(cities) == 1:
                    attested = located_types
            if len(attested) == 1:
                site = replace(site, suffix=next(iter(attested)))
            if len(parts) == 1 and (not site.part or site.part in parts and any(not s.part for s in related)):
                qualified = [s for s in related if s.part and s.suffix]
                if not qualified and next(iter(parts)) in {"adu", "jadu"} and len(attested) == 1:
                    return replace(site, part="").caption
                if qualified:
                    return min(qualified, key=lambda s: (not s.city, s.caption)).caption
        # A development label may append a housing descriptor to a known street.
        # Require a complete observed road at this door and a unique compatible spelling.
        if site.door and not site.suffix and site.street.endswith(" homes"):
            base = replace(site, street=site.street.removesuffix(" homes"))
            roads = {other.suffix for other in neighbors if other.suffix and base.same_street(other)}
            if len(roads) == 1 and not any(other.suffix and site.same_street(other) for other in neighbors):
                site = replace(base, suffix=next(iter(roads)))
        conflicting_cities = {other.city for other in neighbors if other.city and
                              site.same_street(replace(other, city=site.city), approximate=bool(site.door))}
        city_suffix = ""
        if len(conflicting_cities) > 1:
            if not site.city:
                return site.caption
            city_suffix = ", " + site.city.title()
            neighbors = [other for other in neighbors if other.city == site.city]
        candidates = [other for other in neighbors
                      if site.same_street(other, approximate=bool(site.door))]
        if not candidates:
            return site.caption
        qualifiers = [{getattr(other, field) for other in candidates if getattr(other, field)}
                      for field in ("suffix", "city", "direction")]
        if any(len(values) > 1 for values in qualifiers):
            return site.caption + (", " + site.city.title() if site.city else "")
        # A spelling must be compatible with every member; an ambiguous bridge
        # between distinct streets cannot make them aliases of each other.
        if any(not left.same_street(right, approximate=bool(site.door))
               for i, left in enumerate(candidates) for right in candidates[i+1:]):
            exact = [other for other in candidates if site.same_street(other)]
            if not any(other.suffix for other in exact):
                return site.caption
            candidates = exact
        winner = min([site, *candidates],
                     key=lambda row: (not row.suffix, not row.direction,
                         -sum(self.site_observations.get(c, 0) for c in candidates if c.street == row.street),
                         not row.city, row.caption))
        bound = self.original_scopes.get(site.door, {})
        if city_suffix:
            return winner.caption + city_suffix
        return next((bound[c] for c in sorted(candidates, key=lambda c: (c != winner, c.caption, c.city))
                     if c in bound), winner.caption)

    # ---- single-token resolution ---------------------------------------
    def resolve_one(self, token: str) -> ProjectMatch:
        token = _name_text(token)
        if not token:
            return ProjectMatch(token="", matched=None, method="none")
        label = _PROJECT_NUMBER_LABEL.fullmatch(token)
        if label:
            number, name = label.groups()
            named = self.resolve_one(name)
            numbered = self.by_number.get(number.upper())
            identified = named.raw_match or named.matched
            if numbered and identified and numbered.project_id != identified.project_id:
                return ProjectMatch(token=token, matched=None, method="number_name_conflict", ambiguous=[numbered, named.matched])
            if numbered and named.is_matched and numbered.project_id == identified.project_id:
                return self._wrap(token, numbered, "number_and_name", 1.0)
            return replace(named, token=token)
        # 2) exact Name (case insensitive) — direct dict, then substring
        low = _name_key(token)
        if low in self.by_name_lower:
            exact_name_hits = self.by_name_lower_all.get(low, [])
            if len(exact_name_hits) > 1:
                match = ProjectMatch(token=token, matched=None, method="exact_name", score=1.0)
                match.ambiguous = exact_name_hits
                return match
            return self._wrap(token, self.by_name_lower[low], "exact_name", 1.0)
        part_key = _site_part_key(token)
        if part_key:
            options = self._site_parts.get(part_key, [])
            if not options and not part_key[0] and re.fullmatch(r"lot \w+ unit \w+", part_key[3]):
                lot = part_key[3].split(" unit ")[0]
                parents = self._site_parts.get((*part_key[:3], lot), ())
                options = [p for p in parents if p.project_id in self.separate_parcels]
            if not options and part_key[0]:
                sites = site_mentions(token, project_field=True)
                if len(sites) == 1 and (reviewed := self._reviewed_lot(sites[0])):
                    return reviewed
            if len(options) == 1:
                return self._wrap(token, options[0], "site_part", 1.0)
            return ProjectMatch(token=token, matched=None, method="site_part", ambiguous=list(options))
        if _spaced_address_door(_name_key(token)) != _name_key(token):
            # A missing lexical boundary is not permission to use fuzzy names.
            hits = self._exact_core_projects.get(normalize_address_core(token), [])
            if len(hits) > 1:
                sites = site_mentions(_spaced_address_door(token), project_field=True)
                if len(sites) == 1 and sites[0].city:
                    located = self.match_site(sites[0])
                    if located and located.is_matched and located.matched in hits:
                        return located
            if len(hits) == 1:
                return self._wrap(token, hits[0], "norm_core", 0.92)
            match = ProjectMatch(token=token, matched=None, method="norm_core")
            match.ambiguous = hits
            return match

        if is_project_placeholder(token):
            return ProjectMatch(token=token, matched=None, method="project_placeholder")
        label = re.split(r"\s+\|\|\s+", token)
        if (len(label) == 2 and all(part.strip() for part in label)
                and len(explicit_description_addresses(label[0])) == 1
                and not re.search(r"\d|[|]", label[1])
                and not is_project_placeholder(label[1])):
            address_match = self.resolve_one(label[0])
            annotation_match = self.resolve_one(label[1])
            if (address_match.is_matched and address_match.method != "fuzzy"
                    and not annotation_match.is_matched and not annotation_match.ambiguous):
                return replace(address_match, token=token)
        if len({_name_key(part) for part in token.split("|") if part.strip()}) > 1:
            return ProjectMatch(token=token, matched=None, method="multiple_names")
        door_token = re.fullmatch(r"\d+[a-z]?", low) is not None
        if door_token:
            candidates = self.by_door.get(low, [])
            if len(candidates) == 1:
                return self._wrap(token, candidates[0], "door", 0.95)
            if len(candidates) > 1:
                match = ProjectMatch(token=token, matched=None, method="door")
                match.ambiguous = candidates
                return match
            return ProjectMatch(token=token, matched=None, method="none")
        if not door_token and sum(character.isalnum() for character in low) < 3:
            return ProjectMatch(token=token, matched=None, method="none")
        if _door_number(token):
            exact_cores = self._exact_core_projects.get(normalize_address_core(token), [])
            if len(exact_cores) == 1:
                return self._wrap(token, exact_cores[0], "norm_core", 0.92)
            if len(exact_cores) > 1:
                match = ProjectMatch(token=token, matched=None, method="norm_core", score=0.92)
                match.ambiguous = exact_cores
                return match
        substring_hits = [] if door_token else [p for name, p in self._fuzzy_choices if _name_fragment_in(name, low)]
        # ★Owner 2026-06-24 铁律(项目名称识别·门牌号严格匹配): substring 路径也扛门牌号闸。
        # input "1234 X St" 不能因为它是 "12345 X St"/"X1234 St" 的子串就匹配上(门牌号 1234≠12345)。
        # a67de51 D5 只修了 fuzzy 路径, 漏了 substring。多门牌号项目 "1334 & 1348 Miller Ave" 用
        # expanded_cores 检查后, input "1348 Miller" 仍可命中(1348 在 {1334, 1348} 内)。
        substring_hits = [p for p in substring_hits if _doors_compatible_multi(token, p)]
        if len(substring_hits) == 1:
            return self._wrap(token, substring_hits[0], "exact_name", 0.95)
        if len(substring_hits) > 1:
            match = ProjectMatch(token=token, matched=None, method="exact_name", score=0.9)
            match.ambiguous = substring_hits
            return match

        # 2.5) normalized street-core match (Drive↔Dr, strip city/state/zip)
        norm_hits = self._normalized_core_hits(token)
        if len(norm_hits) == 1:
            return self._wrap(token, norm_hits[0], "norm_core", 0.92)
        if len(norm_hits) > 1:
            match = ProjectMatch(token=token, matched=None, method="norm_core", score=0.88)
            match.ambiguous = norm_hits
            return match
        prefix_hits = self._prefix_core_hits(token)
        if len(prefix_hits) == 1:
            return self._wrap(token, prefix_hits[0], "prefix_core", 0.86)
        if len(prefix_hits) > 1:
            m = ProjectMatch(token=token, matched=None, method="prefix_core", score=0.86)
            m.ambiguous = prefix_hits
            return m

        # 4) street-token fuzzy
        match = self._fuzzy_lookup(token)
        if match:
            projects, score = match
            # bug D5(owner 2026-06-23): 门牌号是首要条件。模糊匹配只比街道名相近度, 会把门牌号不同的
            # 项目误判为同一个(如 "1381 Hampton" → "1374 Hampton Dr. Sunnyvale")。双方门牌号都解析得出
            # 且不同 → 绝非同一项目 → 拒绝该模糊匹配, 留作未识别(黄)交用户确认, 不擅自归错(财务: 错配
            # = 金额落到错误项目)。门牌号缺失(命名项目等)→ _doors_compatible 放行, 模糊匹配照常。
            candidates = [project for project in projects if _doors_compatible(token, project.name)]
            if len(candidates) == 1:
                return self._wrap(token, candidates[0], "fuzzy", score / 100.0)
            if len(candidates) > 1:
                ambiguous = ProjectMatch(
                    token=token,
                    matched=None,
                    method="fuzzy",
                    score=score / 100.0,
                )
                ambiguous.ambiguous = candidates
                return ambiguous

        return ProjectMatch(token=token, matched=None, method="none")

    def _normalized_core_hits(self, token: str) -> List[Project]:
        core = normalize_address_core(token)
        if not core:
            return []
        hits: List[Project] = []
        seen: Set[str] = set()
        # 修#13: token 有门牌号 d → 只需扫「同门牌号桶 + 无门牌号桶」(其余候选必被 _doors_compatible 丢);
        # token 无门牌号 → _doors_compatible 对所有候选放行, 必须扫全量。循环体内 _doors_compatible 保留
        # (桶已保证兼容, 冗余但零风险)。fuzzy 兜底仍用全量 _norm_core_choices(不变)。
        if _PERF_DOOR_BUCKET:
            _d = _door_number(core)
            candidates = (
                self._norm_core_by_door.get(_d, []) + self._norm_core_doorless
                if _d
                else self._norm_core_choices
            )
        else:
            candidates = self._norm_core_choices
        for norm_name, project in candidates:
            if not _street_suffix_compatible(core, norm_name):
                continue
            project_doors = self._project_doors[id(project)]
            if project_doors and _door_number(core) and _door_number(core) not in project_doors:
                continue
            if _door_number(core) and not _streets_compatible(core, norm_name):
                continue
            if not norm_name or not _doors_compatible(core, norm_name):
                continue
            if core == norm_name or _name_fragment_in(norm_name, core) or _name_fragment_in(core, norm_name):
                pid = project.project_id.upper()
                if pid not in seen:
                    seen.add(pid)
                    hits.append(project)
        if len(hits) == 1:
            return hits
        if len(hits) > 1:
            return hits
        return []

    def _prefix_core_hits(self, token: str) -> List[Project]:
        prefix = address_prefix_core(token)
        if not prefix:
            return []
        hits: List[Project] = []
        seen: Set[str] = set()
        for candidate_prefix, project in self._prefix_core_choices:
            if not candidate_prefix or candidate_prefix != prefix:
                continue
            if not any(_streets_compatible(token, core) for core in expanded_address_cores(project.name)):
                continue
            pid = project.project_id.upper()
            if pid not in seen:
                seen.add(pid)
                hits.append(project)
        return hits

    def _fuzzy_lookup(
        self,
        token: str,
        threshold: float = 75.0,
        choices: Optional[Sequence[Tuple[str, Project]]] = None,
    ) -> tuple[list[Project], float] | None:
        door = _door_number(token)
        pool = (self._norm_core_choices if door else self._fuzzy_choices) if choices is None else choices
        if door:
            pool = [(label, project) for label, project in pool
                    if door in self._project_doors[id(project)] and _streets_compatible(token, label)]
        else:
            pool = [(label, project) for label, project in pool if _street_suffix_compatible(token, label)]
        if not pool:
            return None
        query = normalize_address_core(token) if door else _name_key(token)
        if _HAS_RAPIDFUZZ:
            labels = (
                self._norm_core_choice_labels
                if pool is self._norm_core_choices
                else self._fuzzy_choice_labels
                if pool is self._fuzzy_choices
                else [choice for choice, _project in pool]
            )
            matches = _rf_process.extract(
                query,
                labels,
                scorer=fuzz.WRatio,
                score_cutoff=threshold,
                limit=None,
            )
            if not matches:
                return None
            best_score = float(matches[0][1])
            projects: list[Project] = []
            seen: set[str] = set()
            for _label, score, idx in matches:
                if abs(float(score) - best_score) > 1e-9:
                    break
                project = pool[idx][1]
                identity = project.project_id.upper()
                if identity not in seen:
                    seen.add(identity)
                    projects.append(project)
            return projects, best_score
        # Fallback: difflib
        best_score = 0.0
        best_projects: list[Project] = []
        for label, proj in pool:
            s = SequenceMatcher(None, query, label).ratio() * 100.0
            if s > best_score + 1e-9:
                best_score = s
                best_projects = [proj]
            elif abs(s - best_score) <= 1e-9:
                best_projects.append(proj)
        if best_projects and best_score >= threshold:
            deduplicated = list({project.project_id: project for project in best_projects}.values())
            return deduplicated, best_score
        return None

    def accounting_project(self, project: Project) -> Project:
        parent = self.child_to_parent.get(project.project_id.upper())
        accounting_project = parent if parent and parent.participates_in_cost and not project.participates_in_cost and project.project_id not in self.separate_parcels else project
        accounting_project = self.by_id.get(accounting_project.default_project_id.upper(), accounting_project)
        return accounting_project

    def _wrap(self, token: str, project: Project, method: str, score: float) -> ProjectMatch:
        # A global bucket is not an approximate address/name. Explicit manual
        # aliases are handled separately by ProjectResolver before this index.
        global_labels = {"all project", "all projects"}
        if _name_key(project.name) in global_labels and _name_key(token) not in global_labels:
            return ProjectMatch(token=token, matched=None, method="global_label_requires_literal")
        accounting_project = self.accounting_project(project)
        return ProjectMatch(
            token=token,
            matched=accounting_project,
            raw_match=project,
            method=method,
            score=score,
        )

    # ---- multi-token (pipe-delimited) ----------------------------------
    def resolve(self, addr_text: str) -> List[ProjectMatch]:
        resolver = ProjectResolver(self)
        tokens = [t.strip() for t in project_label_positions(addr_text or "", resolver) if t.strip()]
        return [self.resolve_one(t) for t in tokens]

    # ---- conveniences for the UI --------------------------------------
    def dropdown_options(self) -> List[str]:
        """Strings shown in the project filter dropdown."""
        return [p.display for p in self.all if p.is_parent]

    def parent_projects(self) -> List[Project]:
        seen: Set[str] = set()
        out: List[Project] = []
        for p in self.all:
            if not p.is_parent:
                continue
            key = (p.project_id or p.name).casefold()
            if key in seen:
                continue
            seen.add(key)
            out.append(p)
        return out


class ProjectResolver:
    """Resolve messy project tokens into Project-sheet canonical keys.

    The resolver deliberately distinguishes confirmed matches from suggested
    matches so short door-only data like "1231" can be rolled up while still
    asking users to confirm the mapping.
    """

    def __init__(
        self,
        index: Optional[ProjectIndex],
        *,
        aliases: Optional[Dict[str, str]] = None,
        ignores: Optional[Iterable[str]] = None,
    ):
        self.index = index or ProjectIndex([])
        self.aliases, self._alias_conflicts = _name_aliases({**self.index.source_aliases, **(aliases or {})})
        self.ignores = {_name_key(v) for v in (ignores or [])}
        named = {name for name in (*self.index.by_name_lower, *self.aliases)
                 if not re.search(r"\d", name) and len(name) >= 4
                 and name not in {"all project", "all projects", "multiple projects"}
                 and name not in self.ignores and name not in self._alias_conflicts}
        self.named_mentions = (re.compile(r"(?<!\w)(?:" + "|".join(map(re.escape, sorted(named, key=lambda name: (-len(name), name)))) + r")(?!\w)", re.I)
                               if named else None)
        self._cache: Dict[str, ProjectResolution] = {}

    def resolve_token(self, token: str) -> ProjectResolution:
        raw = _name_text(token)
        cache_key = _name_key(raw)
        if not raw:
            return ProjectResolution(raw_token="")
        if cache_key in self._cache:
            cached = self._cache[cache_key]
            return cached if cached.raw_token == raw else replace(cached, raw_token=raw)
        if cache_key in self.ignores:
            res = ProjectResolution(raw_token=raw, state="ignored", method="user_ignore")
            self._cache[cache_key] = res
            return res
        if cache_key in self._alias_conflicts:
            return ProjectResolution(raw_token=raw, state="ambiguous", method="alias")
        alias_pid = self.aliases.get(cache_key)
        if alias_pid:
            project = self.index.by_id.get(alias_pid.upper())
            if project is not None:
                project = self.index._wrap(project.name, project, "alias", 1.0).matched
                res = self._from_project(raw, project, "alias", 1.0, "confirmed")
                self._cache[cache_key] = res
                return res

        label = _PROJECT_NUMBER_LABEL.fullmatch(raw)
        if label:
            number, name = label.groups()
            named = self.resolve_token(name)
            numbered = self.index.by_number.get(number.upper())
            if numbered and named.project_id and numbered.project_id != named.project_id:
                return ProjectResolution(raw_token=raw, state="ambiguous", method="number_name_conflict")
            return replace(named, raw_token=raw)
        match = self.index.resolve_one(raw)
        state = self._state_for_match(raw, match)
        if match.ambiguous:
            res = ProjectResolution(
                raw_token=raw,
                state="ambiguous",
                method=match.method,
                score=match.score,
                candidates=list(match.ambiguous),
            )
        elif match.matched:
            res = self._from_project(raw, match.matched, match.method, match.score, state)
        else:
            res = ProjectResolution(
                raw_token=raw, state="unmatched", method=match.method, score=match.score
            )
        if not res.project_id and res.state != "ignored":
            key = _original_caption_key(raw)
            if key and "|" not in raw:
                sites = site_mentions(raw, project_field=True)
                if len(sites) == 1:
                    res.original_name = self.index.original_caption(sites[0])
        self._cache[cache_key] = res
        return res

    def _directional_destination(self, door):
        shorthand = re.fullmatch(r"(\d{1,6})\s*([nsew])", door, re.I)
        if shorthand:
            number, direction = shorthand.groups()
            labels = {s for s in self.index.door_evidence.get(number, ()) if s.suffix
                      and direction.lower() in s.direction}
            labels.update(s for group in self.index.catalog_sites.get(number, {}).values() for s in group
                          if direction.lower() in s.direction)
            targets = {}
            for site in labels:
                match = self.index.match_site(site)
                target = (self._from_project(door, match.matched, match.method, match.score, "suggested")
                          if match and match.is_matched else ProjectResolution(door, original_name=self.index.original_caption(site)))
                targets[target.key] = target
            if len(targets) == 1:
                return list(targets.values())
        return []

    def declared_site_projects(self, label):
        """Resolve a door explicitly identified as a site in a source expense."""
        door = str(label or "").strip()
        if _name_key(door) not in self.ignores and _name_key(door) not in self.aliases:
            if m := re.fullmatch(r"(\d{1,5})\s*\([a-z '-]+\s+(?:show\s?room|office|warehouse)\)", door, re.I):
                return self.declared_site_projects(m[1])
            if m := re.fullmatch(r"(\d{1,5})([a-z]{3,})", door, re.I):
                caption = f"{m[1]} {m[2].title()}"
                known = {s.street for group in self.index.catalog_sites.get(m[1], {}).values() for s in group}
                known.update(s.street for s in self.index.door_evidence.get(m[1], ()))
                if any(m[2].casefold() in street.split() for street in known):
                    return self.field_projects(caption, project_field=True) or [ProjectResolution(door, original_name=caption)]
                if any(m[2].casefold() in street.split() for street in self.index.directory_streets):
                    return [ProjectResolution(door, original_name=caption)]
            if m := re.fullmatch(r"(\d{1,6})\s*([nsew]?)\s*\(?\s*(j?adu)\s*\)?", door, re.I):
                qualified = " ".join(filter(None, m.groups()))
                if hits := self._qualified_caption(qualified):
                    return hits
            if m := re.fullmatch(r"(\d{1,6})\s*(\(?\s*(?:j?adu|lot|unit|apt)\s*#?\s*[\da-z]*\)?)", door, re.I):
                part, tail = site_part(m[2].strip("() "))
                if part and not tail.strip():
                    catalog = {s for group in self.index.catalog_sites.get(m[1], {}).values() for s in group}
                    history = self.index.door_evidence.get(m[1], ())
                    streets = {(s.street, s.suffix) for s in catalog if s.suffix}
                    if len(streets) == 1:
                        street, suffix = streets.pop()
                        if all(s.street == street and (not s.suffix or s.suffix == suffix) for s in history):
                            return self.field_projects(f"{m[1]} {street} {suffix} {part}", project_field=True)
                    return [ProjectResolution(door, original_name=f"{m[1]} {part.upper() if part.endswith('adu') else part.title()}")]
            if re.fullmatch(r"\d{1,5}[a-z]|\d{2,5}-\d{1,5}", door, re.I):
                recognized = self.field_projects(door, project_field=True)
                return recognized or [ProjectResolution(door, original_name=door.upper())]
            if m := re.fullmatch(r"([a-z][a-z '-]+)'s (house|residence)", door, re.I):
                return [ProjectResolution(door, original_name=m[1].title() + "'s " + m[2].title())]
            if m := re.fullmatch(r"([a-z][a-z ]+?)\s+(\d+)\s*[+&]\s*(\d+)", door, re.I):
                if _name_key(m[1]) in self.index.directory_streets:
                    return [ProjectResolution(door, original_name=f"{m[1].title()} {n}") for n in dict.fromkeys(m.groups()[1:])]
            street = _name_key(door)
            if (street in self.index.directory_streets and street not in self.index.directory_cities
                    and len(street) >= 4 and not is_project_placeholder(door)):
                # A street-only payroll destination preserves the street itself.
                # The directory may contain multiple doors or accounting lots.
                variants = {s.suffix for s in self.index.street_sites[street] if s.suffix}
                name = f"{street.title()} {variants.pop().title()}" if len(variants) == 1 else street.title()
                return [ProjectResolution(door, original_name=name)]
        if choices := self._directional_destination(door):
            return choices
        if not re.fullmatch(r"[1-9]\d{0,5}", door) or door in self.aliases or door in self.ignores:
            return self.field_projects(door, project_field=True)
        fallback = ProjectResolution(door, original_name=door)
        catalog = self.index.catalog_sites.get(door, {})
        history = self.index.door_evidence.get(door, ()) or self.index.declared_streets.get(door, ())
        owners = {}
        for uid in catalog:
            project = self.index.by_id[uid.upper()]
            match = self.index._wrap(door, project, "door", 1.0)
            if match.matched:
                owners[match.matched.project_id] = match.matched
        if len(owners) > 1:
            base_ids = {uid for uid, labels in catalog.items() if any(not s.part for s in labels)}
            if len(base_ids) == 1 and all(
                    any(self.index._compatible_stem(site, base) or replace(site, part=base.part).same_street(base, approximate=True)
                        for base in catalog[next(iter(base_ids))])
                    for site in history):
                project = self.index.by_id[next(iter(base_ids)).upper()]
                return [self._from_project(door, project, "door", 1.0, "suggested")]
            return [fallback]
        if owners:
            project = next(iter(owners.values()))
            for site in history:
                match = self.index.match_site(site)
                if match and match.method == "alias" and site.part:
                    # A reviewed lot can bill to a different civic address.
                    # For the unqualified door only the base street is evidence.
                    match = self.index.match_site(replace(site, part=""))
                if not match or not match.is_matched or match.matched.project_id != project.project_id:
                    return [fallback]
            return [self._from_project(door, project, "door", 1.0, "suggested")]
        if not catalog and not history and len(self.index.by_door.get(door, ())) == 1:
            project = self.index.by_door[door][0]
            return [self._from_project(door, project, "door", 1.0, "suggested")]
        if not catalog and not history:
            # Only named endpoints of an observed range attest to its street.
            # A work entry for one door does not identify the whole range.
            endpoints = {replace(s, door=door) for span, sites in self.index.door_evidence.items()
                         if "-" in span and door in span.split("-") for s in sites if s.suffix and not s.part}
            if len(endpoints) == 1:
                return [ProjectResolution(door, original_name=next(iter(endpoints)).caption)]
        if history and len({site.city for site in history if site.city}) <= 1:
            names = {self.index.original_caption(site) for site in history}
            if len(names) == 1:
                name = names.pop()
                if len(self.index.by_door.get(door, ())) == 1:
                    project = self.index.by_door[door][0]
                    if _name_key(project.name).startswith(_name_key(name) + " ") and not any(s.part for s in history):
                        hit = self.resolve_token(name)
                        if hit.project_id == project.project_id and hit.method == "exact_name":
                            return [replace(hit, raw_token=door)]
                return [ProjectResolution(door, original_name=name)]
        if (not history or len({site.postal_code for site in history if site.postal_code}) > 1
                or any(not left.same_street(right) for left in history for right in history)):
            return [fallback]
        best = min(history, key=lambda site: (not site.suffix, not site.city, not site.direction, site.caption, site.city))
        caption = self.index.original_caption(best)
        parsed = site_mentions(caption, project_field=True)
        if len(parsed) != 1 or not best.same_street(parsed[0]):
            caption = best.caption
        return [ProjectResolution(door, original_name=caption)]

    def _door_site(self, door):
        known = self.resolve_token(door)
        if known.state == "ignored":
            return None
        if known.project_id:
            return known
        if known.candidates or self.index.catalog_sites.get(door):
            return None
        names = {self.index.original_caption(site) for site in self.index.original_sites.get(door, ())
                 if site.street and not site.part}
        if len(names) == 1 and all(not site.part for site in self.index.original_sites[door]):
            return ProjectResolution(door, original_name=names.pop())
        return None

    def _known_street_mentions(self, line):
        """Recover abbreviated addresses embedded in prose using corroborated street text."""
        found = []
        for door in re.finditer(r"(?<![\w#$.,:/-])(\d{1,6}[a-z]?)\s+", line, re.I):
            if DOC_NUMBER.search(line[:door.start()]):
                continue
            number = door[1].lower()
            observed = {site for site in self.index.original_sites.get(number, ()) if site.suffix or site.city}
            for entries in self.index.catalog_sites.get(number, {}).values():
                observed.update(entries)
            words = []
            for word in re.finditer(r"\S+", line[door.end():]):
                literal = word[0].strip(".,:;()").casefold()
                if len(words) == 6 or not literal or not literal.replace("-", "").isalnum():
                    break
                words.append(literal)
                if word[0].endswith((",", ":", ";")):
                    break
            options = []
            for size in range(len(words), 0, -1):
                part = f"{number} {' '.join(words[:size])}"
                options = [site for site in site_mentions(part, project_field=True)
                           if any(site.same_street(other) for other in observed)]
                if options:
                    break
            found.extend(options)
        return found

    def _combined_site_locality(self, text):
        match = re.fullmatch(r"(\d+(?:\s*&\s*\d+)*)\s+([a-z]+(?: [a-z]+)?)(?:\s+bldg?)?", text, re.I)
        if not match:
            return None
        doors = re.findall(r"\d+", match[1])
        locality = re.sub(r"\s+bldg?$", "", _name_key(match[2]))
        if any(s.street == locality for s in self.index.original_sites.get(doors[0], ()) if s.suffix):
            return None
        candidates = [p for p in self.index.by_door.get(doors[0], ())
                      if set(doors) <= self.index._project_doors[id(p)]
                      and any(s.city == locality or s.city.startswith(locality + " ")
                              for s in self.index.catalog_sites.get(doors[0], {}).get(p.project_id, ()))]
        owners = {p.project_id: p for p in map(self.index.accounting_project, candidates)}
        if len(owners) == 1:
            return self._from_project(text, next(iter(owners.values())), "address_evidence", 1.0, "suggested")
        return None

    def _year_address(self, text):
        """Strip an invoice-year prefix only when the remaining door has street evidence."""
        prefix = re.fullmatch(r"(19[89]\d|20[0-3]\d)-(\d{1,6})\s+(.+)", text)
        if prefix is None or (0 < int(prefix[2]) - int(prefix[1]) <= 100):
            return ""
        original = site_mentions(text, project_field=True)
        if len(original) != 1 or self.index.catalog_sites.get(original[0].door):
            return ""
        candidate = prefix[2] + " " + prefix[3]
        sites = site_mentions(candidate, project_field=True)
        if len(sites) != 1:
            return ""
        site = self.index._located_site(sites[0])
        observed = set(self.index.door_evidence.get(site.door, ()))
        for labels in self.index.catalog_sites.get(site.door, {}).values():
            observed.update(labels)
        if any(label.suffix and replace(site, part="").same_street(replace(label, part=""))
               for label in observed):
            return candidate
        return ""

    def _qualified_child(self, text):
        """Bind a standalone numeric suffix to a named child of the address."""
        compact_lot = re.fullmatch(r"(.+?)\s*\|\s*(\d{1,2}[a-z]?)", text, re.I)
        if compact_lot:
            sites = site_mentions(compact_lot[1], project_field=True)
            if len(sites) == 1 and sites[0].door and sites[0].suffix:
                match = self.index.match_site(sites[0])
                if match and match.is_matched:
                    raw = match.raw_match or match.matched
                    root = raw.parent_id or raw.project_id
                    suffix = re.compile(r"\s+-\s+(?:(?:lot|unit)\s+)?0*" + re.escape(compact_lot[2]) + r"$", re.I)
                    choices = [p for p in self.index.all if p.parent_id == root and suffix.search(p.name)]
                    if len(choices) == 1:
                        chosen = self.index.accounting_project(choices[0])
                        return self._from_project(text, chosen, "site_part", 1.0, "confirmed")

        return None

    def _qualified_caption(self, text):
        """Interpret short forms only inside an explicitly declared project field."""
        # Resolve a catalogued pair before expanding a shared street into two
        # expenses. A constituent address can itself have a separate account.
        paired = re.fullmatch(r"(?:P\d+\s*\|\s*)?(\d+)\s*([&-])\s*(\d+)\s+([a-z0-9 .'-]+)(?:,\s*([a-z .]+)(?:,.*)?)?", text, re.I)
        if paired:
            first, separator, second, street, city = paired.groups()
            phrase = _name_key(street).rstrip(".")
            owners = {}
            for project in self.index.by_door.get(first, ()):
                pair = re.match(r"(\d+)\s*([&-])\s*(\d+)\s+([^,&]+)", project.name)
                if not pair or pair.groups()[:3] != (first, separator, second):
                    continue
                parts = [_name_key(p).rstrip(".") for p in project.name.split(",")]
                road = _name_key(pair[4]).rstrip(".")
                if city and _name_key(city) not in parts[1:]:
                    continue
                if (phrase == road or road.startswith(phrase + " ") or phrase in parts[1:2]):
                    owner = self.index.accounting_project(project)
                    owners[owner.project_id] = owner
            if len(owners) == 1 and len(phrase) >= 4:
                return [self._from_project(text, next(iter(owners.values())), "catalog_pair", 1.0, "confirmed")]
        lot_range = re.fullmatch(r"(.+?)[ ,]+lots?\s*#?\s*(\d{1,3})\s*[-–—]\s*(\d{1,3})\.?", text, re.I)
        if lot_range:
            road, first, last = lot_range.groups()
            first, last = int(first), int(last)
            key = _site_part_key(f"{road} Lot {first}")
            if key and 0 < first <= last:
                targets = []
                for number in range(first, last + 1):
                    options = self.index._site_parts.get((*key[:3], f"lot {number}"), ())
                    target = (self._from_project(text, self.index.accounting_project(options[0]),
                                                 "site_part", 1.0, "confirmed") if len(options) == 1
                              else self._qualified_child(f"{road} | {number}") if not options else None)
                    if target:
                        targets.append(replace(target, raw_token=text))
                if len(targets) == last - first + 1:
                    return list({target.key: target for target in targets}.values())
                if (key[0] and key[2]) or targets:
                    # Do not allocate the whole expense to the first known lot.
                    return [ProjectResolution(text, original_name=text)]
        if directional := self._directional_destination(text):
            return directional
        if child := self._qualified_child(text):
            return [child]
        door_part = re.fullmatch(r"(\d{1,6})\s+(?:([nsew])\s+)?((?:lot|unit|apt|j?adu)\b.*)", text, re.I)
        if door_part:
            door, direction, qualifier = door_part.groups()
            part, rest = site_part(qualifier)
            if part and not rest.strip():
                labels = set(self.index.door_evidence.get(door, ()))
                for sites in self.index.catalog_sites.get(door, {}).values():
                    labels.update(sites)
                labels = {label for label in labels if label.part == part and label.suffix
                          and (not direction or direction.lower() in label.direction)}
                targets = {}
                for label in labels:
                    match = self.index.match_site(label)
                    result = (self._from_project(text, match.matched, "site_part", match.score, "suggested")
                              if match and match.is_matched
                              else ProjectResolution(text, original_name=self.index.original_caption(label)))
                    targets[result.key] = result
                if len(targets) == 1:
                    return list(targets.values())

        # The project column sometimes joins a street and its road type.
        compact = re.fullmatch(r"([a-z]{3,}?)(avenue|ave|blvd|road|rd|street|st|drive|dr|lane|ln|court|ct)", text, re.I)
        if compact:
            street = compact[1].casefold()
            suffix = SUFFIXES[compact[2].casefold()]
            directory = self.index.street_sites.get(street, set())
            sites = directory | self.index.declared_sites_by_street.get(street, set())
            compatible = [s for s in sites if s.door and (not s.suffix or s.suffix == suffix)]
            cities = {s.city for s in compatible if s.city}
            # Accept initials only when the unabbreviated locality occurs at this address.
            initials = {"".join(word[0] for word in city.split()) for city in cities if " " in city}
            if (any(s.suffix == suffix and s.door for s in directory)
                    and len({s.door for s in compatible}) == 1
                    and len(cities - initials) <= 1):
                address = next(s for s in directory if s.suffix == suffix and s.door)
                return self.field_projects(replace(address, part="").caption, project_field=True)
        short_lot = re.fullmatch(r"([a-z][a-z ]+) (\d+[a-z]?)", text, re.I)
        if short_lot:
            road, number = short_lot[1].casefold(), short_lot[2].casefold()
            sites = self.index.declared_sites_by_street.get(road, ())
            captions = {s.caption for s in sites if s.suffix and s.part in {"lot " + number, "unit " + number}}
            if len(captions) == 1 and not any(s.door == number for s in sites):
                return self.field_projects(captions.pop(), project_field=True)
        paired_address = re.fullmatch(r"(\d+\s*\(\d+\)\s+[a-z .]+?)\s+-\s+[^|\n]+", text, re.I)
        if paired_address and _name_key(paired_address[1]) in self.aliases:
            return [replace(self.resolve_token(paired_address[1]), raw_token=text)]
        if self.index.parcel_lots:
            key = _site_part_key(text)
            if key and not key[0] and " unit " in key[3]:
                scoped = self.resolve_token(text)
                if scoped.project_id:
                    return [scoped]
            after_city = re.fullmatch(
                r"([a-z .]+?),\s*([a-z ]+),\s*[a-z]{2}\s+\d{5}\s*\((lot\s*#?\s*\d+[a-z]?)\)", text, re.I)
            if after_city:
                address, city, lot = after_city.groups()
                scoped = self.resolve_token(f"{address} {lot}")
                project = self.index.by_id.get(scoped.project_id.upper())
                if project and project.project_id in self.index.separate_parcels:
                    parent = self.index.child_to_parent.get(project.project_id.upper())
                    if parent and re.search(r",\s*" + re.escape(city.strip()) + r"\s*,", parent.name, re.I):
                        return [replace(scoped, raw_token=text)]
        # A comma-delimited SB9 note describes dwellings within the lot.
        # Keep a literal "Lot 4 Unit 2" as a physical subaddress.
        lot_caption = re.split(r",\s*SB9\b", text, maxsplit=1, flags=re.I)[0]
        parcel = re.fullmatch(
            r"([a-z][a-z .]+?)\s*[,(-]?\s*(?:lots?\s*#?\s*(\d+[a-z]?(?:\s*(?:&|and|,)\s*\d+[a-z]?)*))?"
            r"(?:\)\s*[a-z ,]+|_[a-z]+_\d+|\s*[,]\s*[^|\n]+|\s+-\s+[^|\n]+)?", lot_caption, re.I)
        if (parcel and self.index.parcel_lots and
                not re.search(r"\b(?:unit|apt|suite|j?adu)\s*#?\s*\w", lot_caption, re.I)):
            road = _name_key(parcel[1]).replace(".", "")
            words = road.split()
            if words and words[-1] in SUFFIXES:
                words.pop()
            street = " ".join(DIRECTIONS.get(w, w) for w in words)
            lots = self.index.parcel_lots.get(street, {})
            if lots:
                numbers = re.findall(r"\d+[a-z]?", parcel[2] or "", re.I)
                if not numbers and road.split()[-1] in SUFFIXES:
                    suffix = SUFFIXES[road.split()[-1]]
                    observed = self.index.observed_street_lots.get((street, suffix), set())
                    family_suffixes = {key[2] for key in self.index._site_parts if key[1] == street}
                    if suffix not in family_suffixes and len(observed) == 1 and observed <= lots.keys():
                        numbers = [next(iter(observed)).split()[1]]
                targets = []
                for number in numbers:
                    part, _ = site_part("Lot " + number)
                    options = lots.get(part)
                    if not options:
                        base = re.sub(r"(?<=\d)[a-z]$", "", part, flags=re.I)
                        if base != part and not any(re.fullmatch(re.escape(base) + r"[a-z]", k, re.I) for k in lots):
                            options = lots.get(base)
                    if not options or len(options) != 1:
                        break
                    targets.append(self._from_project(text, options[0], "site_part", 1.0, "confirmed"))
                if numbers and len(targets) == len(numbers):
                    return list({target.key: target for target in targets}.values())
        if target := self._combined_site_locality(text):
            return [target]
        if m := re.search(r"\b([A-Za-z]+)(Ave|St|Rd|Ct|Pl|Dr|Way)([A-Z][a-z]+)\b", text):
            if m[3].casefold() in self.index.directory_cities:
                return self.field_projects(text[:m.start(3)] + ", " + text[m.start(3):], project_field=True)
        if m := re.search(r"\s(Pl|Ave|Dr|St|Rd|Ct)([A-Z][a-z]+)\b", text):
            if m[2].casefold() in self.index.directory_cities:
                return self.field_projects(text[:m.start(2)] + ", " + text[m.start(2):], project_field=True)
        if m := re.fullmatch(r"([a-z][a-z ]+) (\d+[a-z]?) ([a-z ]+),\s*[a-z]{2}\s+\d{5}", text, re.I):
            if m[3].casefold() in self.index.directory_cities and m[1].casefold() in self.index.directory_streets:
                return [ProjectResolution(text, original_name=text)]
        if m := re.fullmatch(r"([a-z][a-z .]+?),\s*(lots?|units?)\s*#?(\d+[a-z]?(?:\s*[&,]\s*\d+[a-z]?)*)(?:\s+-\s+.+)?", text, re.I):
            labels = [f"{m[1]} {m[2].rstrip('sS')} {n}" for n in re.findall(r"\d+[a-z]?", m[3], re.I)]
            targets = [self.field_projects(label, project_field=True) for label in labels]
            if _name_key(m[1]) in self.index.directory_streets:
                targets = [hits or [ProjectResolution(label, original_name=label.title())]
                           for label, hits in zip(labels, targets, strict=True)]
            if all(len(found) == 1 for found in targets):
                return list({found[0].key: found[0] for found in targets}.values())
        if m := re.match(r"^for record only\s*[-:]\s*(.+)$", text, re.I):
            return self.field_projects(m[1], project_field=True)
        if m := re.fullmatch(r"(\d+) (?:main\s*house\b.*|final payment|[a-z&]+[- ]\w+ final bill)", text, re.I):
            return self.declared_site_projects(m[1])
        if m := re.fullmatch(r"(\d+)_([a-z][a-z ]{4,})", text, re.I):
            if self.index.catalog_sites.get(m[1]) or self.index.door_evidence.get(m[1]):
                return self.declared_site_projects(m[1])
        if m := re.fullmatch(r"(\d+)\s+(\d+)(?:st|nd|rd|th)\s+([a-z ]+)", text, re.I):
            sites = {s.caption for entries in self.index.catalog_sites.get(m[1], {}).values()
                     for s in entries if re.fullmatch(m[2] + r"(st|nd|rd|th)", s.street)
                     and s.city == m[3].casefold()}
            if len(sites) == 1:
                return self.field_projects(sites.pop(), project_field=True)
        if m := re.fullmatch(r"([a-z][a-z ]+?)[ _]+(lot|unit)\s*#?0*(\d+[a-z]?)(?:,\s*(.+))?", text, re.I):
            street, kind, number, locality = m.groups()
            part = f"{kind.lower()} {number.upper()}"
            sites = self.index.street_sites.get(street.casefold(), ())
            bases = {(s.door, s.street, s.suffix) for s in sites if not locality or not s.city
                     or locality.casefold().startswith(s.city)}
            if len(bases) == 1:
                return self.field_projects(" ".join((*bases.pop(), part)), project_field=True)
            attested = [s for s in self.index.declared_sites_by_street.get(street.casefold(), ())
                        if s.suffix and s.part.casefold() == part.casefold()
                        and (not locality or s.city and locality.casefold().startswith(s.city))]
            if len({s.caption for s in attested}) == 1 and len({s.city for s in attested if s.city}) <= 1:
                return self.field_projects(attested[0].caption, project_field=True)
        if m := re.fullmatch(r"(\d+)(?:\s+-\s*|\s*-\s+)(\d+)\s+([a-z][^|\n]+)", text, re.I):
            ends = [self.field_projects(f"{n} {m[3]}", project_field=True) for n in m.groups()[:2]]
            if all(len(end) == 1 for end in ends) and any(end[0].project_id for end in ends):
                return list({end[0].key: end[0] for end in ends}.values())
        if m := re.fullmatch(r"(\d+)\s+\((\d+)\)\s+([a-z][a-z .]+?)(?:\s+-\s+.+)?", text, re.I):
            # A parenthesized alternative is one declared site. Keep the joint
            # caption when the directory assigns its doors to distinct owners.
            ends = [self.field_projects(f"{n} {m[3]}", project_field=True) for n in m.groups()[:2]]
            if all(len(end) == 1 and end[0].project_id for end in ends):
                if ends[0][0].key == ends[1][0].key:
                    return ends[0]
                return [ProjectResolution(text, original_name=f"{m[1]} ({m[2]}) {m[3].title()}")]
        if (re.fullmatch(r"(?:\d{1,6}[a-z]{0,2}|[a-z]{2,10})(?:\s*(?:,|&|\s-\s)\s*(?:\d{1,6}[a-z]{0,2}|[a-z]{2,10})){2,}", text, re.I)
                and not re.fullmatch(r"\d{1,3}(?:,\d{3})+", text)):
            parts = re.split(r"\s*(?:,|&|\s-\s)\s*", text)
            if sum(p.isdigit() for p in parts) >= 3:
                hits = {}
                for p in parts:
                    choices = self.declared_site_projects(p) if p.isdigit() else [ProjectResolution(p, original_name=p)]
                    hits.update((choice.key, choice) for choice in choices)
                return list(hits.values())
        return []

    def accounting_destination(self, result):
        """Bind a recovered single-site caption before splitting amounts by owner."""
        name = result.original_name
        if result.project_id or not name or result.state == "ignored" or result.method == "location_conflict":
            return result
        key = _name_key(name)
        if re.fullmatch(r"\d{1,6}(?:\s*[nsew])?", name, re.I) and key not in self.aliases:
            choices = self.declared_site_projects(name) if name.isdigit() else self._directional_destination(name)
            if len(choices) == 1:
                return replace(choices[0], raw_token=result.raw_token)
        if re.fullmatch(r"\d+[a-z]", key):
            observed = self.index.door_evidence.get(key, ())
            matches = [self.index.match_site(site) for site in observed]
            owners = {m.matched.project_id: m.matched for m in matches if m and m.is_matched}
            if len(owners) == 1 and all(m and m.is_matched for m in matches):
                return self._from_project(result.raw_token, next(iter(owners.values())), "address_evidence", 1.0, "suggested")
        if target := self._combined_site_locality(name):
            return replace(target, raw_token=result.raw_token)
        if key == _name_key(result.raw_token) and key not in self.aliases:
            return result
        if key in self.aliases or key in self.index.by_name_lower:
            bound = self.resolve_token(name)
            if bound.project_id:
                return replace(bound, raw_token=result.raw_token)
        sites = site_mentions(name, project_field=True)
        if len(sites) == 1 and sites[0].door:
            match = self.index.match_site(sites[0])
            if match and match.is_matched:
                return self._from_project(result.raw_token, match.matched, match.method, match.score, "suggested")
        return result

    def field_projects(self, value, *, project_field):
        hits = (self.accounting_destination(hit) for hit in self._field_projects(value, project_field=project_field))
        return list({hit.key: hit for hit in hits}.values())

    def _field_projects(self, value, *, project_field):
        """Return distinct project evidence from a single project or narrative field."""
        text = _name_text(value)
        if not text:
            return []
        authority_key = _name_key(text)
        if authority_key in self.ignores:
            return []
        if authority_key in self.aliases:
            explicit = self.resolve_token(text)
            return [explicit] if explicit.project_id else []
        if project_field and authority_key in {"all project", "all projects"}:
            explicit = self.resolve_token(text)
            return [explicit] if explicit.project_id else []
        if project_field:
            text = join_site_qualifiers(text)
            if related := self._qualified_caption(text):
                return related
            if invoice := self._year_address(text):
                return self.field_projects(invoice, project_field=True)
        if project_field and re.fullmatch(r"[a-z]+(?: [a-z]+){1,5}", authority_key):
            words = authority_key.split()
            owners = {uid for pos in range(1, len(words)) for uid in self.index.development_ranges.get(
                ("".join(words[:pos]), " ".join(words[pos:])), ())}
            if len(owners) == 1:
                project = self.index.by_id[owners.pop().upper()]
                return [self._from_project(text, project, "address_evidence", 1.0, "suggested")]
        if project_field and ("|" not in text or text.count("|") == 1 and re.match(r"^P\d+(?:\s*-\s*\d+)?\s*\|", text, re.I)):
            caption = re.sub(r"^P[0-9]+(?:\s*-\s*[0-9]+)?\s*\|\s*", "", text, flags=re.I)
            # A city-specific pre-approved design is a named project even when
            # the directory has no job address for that design.
            if ((re.search(r"\bpre[- ]?approved\b", caption, re.I)
                 or re.search(r"\badu\s+for\s+(?:the\s+)?city of\b", caption, re.I))
                    and re.search(r"\b\d{2,4}\s*(?:sq\.?\s*ft|sf)\b", caption, re.I)
                    and re.search(r"\badu\b", caption, re.I)
                    and len(caption) < 140 and not any(site.door and site.suffix for site in site_mentions(caption, project_field=False))):
                name = re.sub(r"(\d)\s*(?:sq\.?\s*ft|sf)\b", r"\1 SF", caption, flags=re.I)
                # Permute only the recognized size, storey and location fields;
                # titles with a shape, revision or other qualifier keep that detail.
                design = re.fullmatch(
                    r"(?:standard\s+)?(?:(\d+)[- ]story\s+)?(\d+) SF\s+(?:(\d+)[- ]story\s+)?"
                    r"pre[- ]?approved ADU(?:\s+for\s+(?:the\s+)?city of\s+|,\s*)([a-z ]+)", name, re.I)
                if design and (city := design[4].strip().casefold()) in self.index.directory_cities:
                    storeys = design[1] or design[3]
                    height = f"{storeys}-Story " if storeys else ""
                    name = f"{design[2]} SF {height}Pre-approved ADU, {city.title()}"
                return [ProjectResolution(text, original_name=" ".join(name.split()))]
            if authority_key.endswith(" project"):
                street = authority_key.removesuffix(" project")
                if street in self.index.directory_streets:
                    return [ProjectResolution(text, original_name=caption.title())]
            if location := re.fullmatch(r"([a-z. -]+?)\s*,?\s+([a-z][a-z ]+)", caption, re.I):
                # Validate the entire trailing locality, including multi-word
                # cities. A street without a door does not select a numbered lot.
                for boundary in re.finditer(r",?\s+", location[0]):
                    city = caption[boundary.end():].strip().casefold()
                    if city not in self.index.directory_cities:
                        continue
                    roads = site_mentions(caption[:boundary.start()].strip(), project_field=True)
                    if len(roads) == 1 and not roads[0].door and roads[0].suffix:
                        return [ProjectResolution(text, original_name=f"{roads[0].caption}, {city.title()}")]
            # An explicitly named intersection identifies a site without choosing a lot.
            cross = re.fullmatch(r"([a-z. ]+) (?:and|&) ([a-z. ]+?)(?:,\s*|\n+)([a-z .]+)(?:,\s*ca)?", caption, re.I)
            if cross and cross[3].strip().casefold() in self.index.directory_cities:
                roads = [site_mentions(name.strip(), project_field=True) for name in cross.groups()[:2]]
                if all(len(road) == 1 and not road[0].door and road[0].suffix for road in roads):
                    intersection = " & ".join(sorted(road[0].caption for road in roads))
                    return [ProjectResolution(text, original_name=f"{intersection}, {cross[3].strip().title()}")]
        results = {}
        text = expense_site_text(separate_postal_address_list(text))
        for component in project_label_positions(text, self):
            if "||" in component:
                component = project_label_address(component, self)
            # A complete pair of doors on the same road can identify one
            # development even when the locality suffix has a truncated ZIP.
            if project_field and (pair := re.fullmatch(
                    r"(\d+\s*&\s*\d+\s+[a-z. ]+),\s*[a-z ]+,\s*CA\s+(\d{4})", str(component), re.I)):
                doors = re.findall(r"\d+", pair[1])
                combined = [p for p in self.index.by_door.get(doors[0], ())
                            if _name_key(p.name.split(",")[0]) == _name_key(pair[1])
                            and re.search(r"\b" + pair[2] + r"\d\b", p.name)]
                if len(combined) == 1:
                    hit = self.resolve_token(combined[0].name)
                    if hit.project_id:
                        results.setdefault(hit.key, replace(hit, raw_token=component))
                        continue
            for label in numbered_address_parts(str(component or "")):
                label = label.strip()
                if not label or is_project_placeholder(label):
                    continue
                key = _name_key(label)
                if project_field and re.fullmatch(r"[1-9]\d{0,4}(?:\s*[,，&、]\s*[1-9]\d{0,4})*", key):
                    numbers = re.findall(r"\d+", key)
                    if not (len(numbers) > 1 and re.fullmatch(r"\d{1,3}(?:,\d{3})+", key)):
                        for number in numbers:
                            if owner := self._door_site(number):
                                results.setdefault(owner.key, owner)
                    continue
                coded = _PROJECT_NUMBER_LABEL.fullmatch(label)
                if key in self.ignores:
                    continue
                if project_field and (door := re.match(r"^(\d+)\s", key)):
                    owners = self.index.by_door.get(door[1], ())
                    lot_list = _STREET_WITH_LOT_LIST.fullmatch(key)
                    door_lot = re.fullmatch(r"\d+\s+lot\s*#?\s*\d+[a-z]?", key)
                    if len(owners) == 1 and (lot_list or door_lot) and not owners[0].parent_id and not any(
                            p is owners[0] for p in self.index.child_to_parent.values()):
                        if not lot_list or _name_key(owners[0].name).startswith(f"{door[1]} {lot_list[2]} "):
                            owner = self.resolve_token(owners[0].name)
                            if owner.project_id:
                                results.setdefault(owner.key, owner)
                                continue
                    # Literal address of an annotated catalog entry. Retain
                    # meaningful Lot/ADU qualifiers and reject city conflicts.
                    literals = [p for p in owners if "(" in p.name and not re.search(
                        r"\b(?:lot|unit|j?adu|suite|apt)\b", p.name, re.I) and key in {
                        _name_key(p.name.split("(")[0]), _name_key(p.name.split(",")[0])}]
                    if len(literals) == 1 and len(owners) == 1:
                        owner = self.resolve_token(literals[0].name)
                        if owner.project_id:
                            results.setdefault(owner.key, owner)
                            continue
                direct = (coded or key in self.aliases or key in self.index.by_name_lower
                          or (project_field and re.fullmatch(r"\d{1,5}[a-z]?", key)))
                if direct:
                    resolved = self.resolve_token(label)
                    if resolved.state == "ignored" or resolved.method == "number_name_conflict":
                        continue
                    if resolved.project_id and (
                        coded or key in self.aliases or key in self.index.by_name_lower
                        or (resolved.method == "door" and project_field)
                    ):
                        results.setdefault(resolved.project_id, resolved)
                        continue
                probe = normalize_street_layout(coded[2] if coded else label)
                for line in probe.splitlines():
                    if WRONG_ADDRESS.search(line):
                        continue
                    for reference in _LOCATED_DOOR_RE.finditer(line):
                        if owner := self._door_site(reference["place"] or reference["label"]):
                            results.setdefault(owner.key, owner)
                    if self.named_mentions:
                        normalized_line = _name_key(line)
                        for found in self.named_mentions.finditer(normalized_line):
                            # A catalog name can also be an ordinary work noun.
                            # Inside prose require an explicit site reference.
                            if not re.search(r"(?:\b(?:at|for project|job site|project site|project)\s*[:=]?\s*)$", normalized_line[:found.start()]):
                                continue
                            known = self.resolve_token(found[0])
                            if known.project_id:
                                results.setdefault(known.project_id, known)
                    part = _site_part_key(line.strip())
                    if part:
                        known = self.resolve_token(line.strip())
                        if known.project_id:
                            results.setdefault(known.project_id, known)
                sites = []
                for line in probe.splitlines():
                    if WRONG_ADDRESS.search(line) and not re.search(r"\b(?:job site|project|work site)\s*:", line, re.I):
                        continue
                    mentions = site_mentions(_spaced_address_door(line), project_field=project_field)
                    if not mentions and not project_field:
                        # A standalone abbreviated street plus city is stronger
                        # evidence than the street prefix found inside prose.
                        location = re.sub(r"\s+\d+(?:\.\d+)?\s+(?:days?|hours?|hrs?)\s*$", "", line, flags=re.I)
                        if re.match(r"^\s*\d", location):
                            mentions = [s for s in site_mentions(location, project_field=True)
                                        if s.city and (m := self.index.match_site(s)) and m.is_matched]
                    sites.extend(mentions)
                    # A complete address elsewhere in this field does not invalidate
                    # a separate abbreviated site. Never strip a known lot or suffix.
                    occupied = {site.door for site in mentions}
                    sites.extend(site for site in self._known_street_mentions(line)
                                 if site.door not in occupied)
                for site in sites:
                    caption = site.caption
                    if _name_key(caption) in self.ignores:
                        continue
                    location_alias = _name_key(f"{caption}, {site.city}") if site.city else ""
                    if location_alias in self.aliases and location_alias not in self.ignores:
                        owner = self.resolve_token(location_alias)
                        if owner.project_id:
                            results.setdefault(owner.project_id, replace(owner, raw_token=caption))
                            continue
                    match = self.index.match_site(site) if site.door else None
                    if match and match.is_matched:
                        direct_match = self.resolve_token(caption)
                        if direct_match.project_id == match.matched.project_id and direct_match.state == "confirmed":
                            resolved = direct_match
                        else:
                            resolved = self._from_project(caption, match.matched, match.method, match.score, "suggested")
                    elif site.door and self.index.catalog_sites.get(site.door) and _name_key(caption) not in self.aliases:
                        resolved = ProjectResolution(caption, state="ambiguous" if match else "unmatched",
                                                     method="location_conflict" if site.city and site.postal_code else "none")
                    else:
                        resolved = self.resolve_token(caption)
                        # A named development without a door cannot acquire a
                        # different directory address from textual similarity.
                        if not site.door and resolved.method in {"fuzzy", "substring"}:
                            resolved = ProjectResolution(caption, state="unmatched")
                    if not resolved.project_id:
                        if not project_field and site.door and not site.suffix and not any(
                            site.same_street(candidate) for candidate in self.index.original_sites.get(site.door, ())
                        ):
                            continue
                        resolved = replace(resolved, original_name=self.index.original_caption(site))
                    results.setdefault(resolved.project_id or resolved.original_name, resolved)
        return list(results.values())

    def resolve_text(self, text: str) -> List[ProjectResolution]:
        tokens = [t.strip() for t in project_label_positions(_name_text(text), self) if t.strip()]
        return [self.resolve_token(t) for t in tokens]

    def _from_project(
        self, raw: str, project: Project, method: str, score: float, state: str
    ) -> ProjectResolution:
        return ProjectResolution(
            raw_token=raw,
            project_id=project.project_id,
            project_name=project.name,
            state=state,
            method=method,
            score=score,
        )

    def _state_for_match(self, raw: str, match: ProjectMatch) -> str:
        if not match.is_matched:
            return "ambiguous" if match.ambiguous else "unmatched"
        if match.method in {"number_and_name", "site_part"}:
            return "confirmed"
        if match.method == "exact_name":
            return "confirmed" if _name_key(raw) == _name_key(match.matched.name) else "suggested"
        if match.method == "norm_core":
            return "confirmed" if normalize_address_core(raw) in expanded_address_cores(match.matched.name) else "suggested"
        if match.method == "prefix_core":
            return "suggested"
        if match.method == "door":
            return "suggested"
        return "suggested"


# ---------------------------------------------------------------------------
# 1C-2: per-二级行 project recognition
# ---------------------------------------------------------------------------


@dataclass
class SplitProjectRecognition:
    """Recognition of ONE 二级行's project token (item 1C-2).

    ``needs_confirm`` → the 识别项目名称 cell is highlighted yellow (待确认): the
    token maps to MULTIPLE master projects (多义, e.g. two "1343" addresses) or to
    none (识别不出). A unique match — even a door-number-only one — is shown as a
    settled recognition (not yellow), per the owner's rule.
    """

    project_id: str = ""
    project_name: str = ""
    state: str = "unmatched"  # confirmed / suggested / ambiguous / unmatched / ignored
    needs_confirm: bool = True


def recognize_split_project(
    resolver: "ProjectResolver", project_name: str
) -> SplitProjectRecognition:
    """Recognize a 二级行's already-split project name against the master Project
    list.

    The 二级行 already carries the clean split project name, so we recognize that
    string directly — no re-splitting the 一级 ``|`` address (that would redo work
    and is unnecessary; item 1C-2, owner 2026-06-06). Weak name evidence is a
    candidate hint in 3.0; unique door-only recognition keeps its established rule."""
    projects = resolver.field_projects(project_name, project_field=True)
    if len(projects) == 1:
        res = projects[0]
    elif projects:
        return SplitProjectRecognition(state="ambiguous")
    else:
        res = resolver.resolve_token(project_name)
        if res.state not in {"ignored", "ambiguous"}:
            return SplitProjectRecognition()
    needs_confirm = res.state in {"ambiguous", "unmatched"} or res.state == "suggested" and res.method != "door"
    return SplitProjectRecognition(
        project_id=res.project_id or "",
        project_name=res.project_name or res.original_name,
        state=res.state,
        needs_confirm=needs_confirm,
    )


_VENDOR_STOP_WORDS = {
    "and",
    "the",
    "inc",
    "incorporated",
    "llc",
    "ltd",
    "co",
    "corp",
    "corporation",
    "company",
    "limited",
    "services",
    "service",
    "group",
    "lot",
    "unit",
    "apt",
    "suite",
    "ste",
}

# Common trade abbreviations normalize only complete words. Distinctive names,
# initials and candidate ambiguity still determine the supplier identity.
_VENDOR_TRADE_WORDS = {
    "plumb": "plumbing", "plbg": "plumbing", "plmbg": "plumbing",
    "elec": "electrical", "elect": "electrical",
    "constr": "construction", "const": "construction",
    "mech": "mechanical", "roofg": "roofing",
}

# Inflect common trade nouns only. Brand names, surnames, numbers and word
# order remain literal (e.g. "Bears" cannot become "Bear").
_VENDOR_TRADE_PLURALS = {
    "builders": "builder", "cabinets": "cabinet", "doors": "door",
    "rentals": "rental", "services": "service", "solutions": "solution",
    "systems": "system", "windows": "window",
}

_PAYEE_AMOUNT = re.compile(
    r"[+-]?\s*(?:(?:[$€£¥]|usd\s*)\s*\d[\d,]*(?:\.\d+)?|"
    r"\d{1,3}(?:,\d{3})+(?:\.\d+)?|\d+\.\d{2})",
    re.IGNORECASE,
)


_PAYEE_ORGANIZATION = re.compile(
    r"\b(?:l\.?l\.?c|l\.?l\.?p|inc(?:orporated)?|corp(?:oration)?|company|companies|limited|ltd|"
    r"association|hoa|holdings|group|management|partners|partnership|foundation|trust|university|school|"
    r"studios?|bank|restaurant|construction|hardware|lumber|engineering|engineering services)\b|公司|工队")
_PAYEE_STREET = re.compile(
    r"\d+[a-z]?(?:\s*[-–/&]\s*\d+[a-z]?)*\s+(?:[\w'’.-]+\s+){1,8}"
    r"(?:ave(?:nue)?|blvd|boulevard|cir(?:cle)?|ct|court|dr(?:ive)?|expy|expressway|hwy|highway|"
    r"ln|lane|pkwy|parkway|pl|place|rd|road|st(?:reet)?|ter(?:race)?|way)\.?"
    r"(?:\s+(?:unit|lot|suite|apt)\.?\s*#?\s*[\w-]+)?(?:\s*\([^()]*\))?"
    r"(?:\s*,\s*[\w .,'’-]+|\s+(?:[a-z ]+,?\s+)?[a-z]{2}\s+\d{5}(?:-\d{4})?)?")
_PAYEE_TERM = re.compile(
    r"(?:\d+(?:\.\d+)?\s*(?:%|percent)\s*(?:(?:of |for )?(?:the )?(?:remaining |contract |total |"
    r"final |first |second |progress )?(?:balance|down\s*payment|deposit|payment|amount|price|retainage))?"
    r"|(?:down\s*payment|deposit|balance due|remaining balance|final payment|progress payment)"
    r"(?:\s*[:=-]?\s*(?:\d+(?:\.\d+)?\s*%|[$€£¥][\d,.]+))?"
    r"|\d+\s*(?:(?:business|company|corporate|credit) card|公司卡))")


def non_supplier_label(value) -> bool:
    """Exclude amount, payment term, missing marker or a complete bare job address."""
    text = _name_key(value)
    if text.startswith("(") and text.endswith(")"):
        text = text[1:-1].strip()
    return (not text or text in {"n/a", "na", "n.a", "n.a.", "not applicable", "multiple projects", "various projects", "未填写", "不适用", "多个项目"}
            or text.isdecimal() or bool(_PAYEE_AMOUNT.fullmatch(text)) or bool(_PAYEE_TERM.fullmatch(text))
            or (not _PAYEE_ORGANIZATION.search(text) and bool(_PAYEE_STREET.fullmatch(text))))


def government_supplier_key(value) -> str:
    """Use the complete jurisdiction and agency, including governmental level."""
    name = _name_text(value)
    text = _name_key(name)
    before = re.fullmatch(r"(city|town|county) of ([^\W\d_]+(?: [^\W\d_]+)*)", text)
    after = re.fullmatch(r"([^\W\d_]+(?: [^\W\d_]+)*) (city|town|county)", text)
    if before or after:
        level, place = before.groups() if before else reversed(after.groups())
        # Accent folding is limited to the jurisdictional spelling; all place
        # words and the level remain required (e.g. Hills, town vs. city).
        place = "".join(c for c in unicodedata.normalize("NFD", place) if not unicodedata.combining(c))
        return f"{level} of {place}"
    agency = re.fullmatch(r"(.+\b(?:Board|Department|Authority|Agency|Commission|District))"
                          r"(?:\s*\(([A-Z]{2,8}(?: [A-Z]{2,8})?)\))?", name,
                          flags=re.IGNORECASE)
    if not agency:
        return ""
    full, abbreviation = agency.groups()
    if abbreviation:
        words = _name_key(full).split()
        parts = abbreviation.casefold().split()
        initials = "".join(w[0] for w in words)
        if (len(parts) == 1 and parts[0] != initials or
                len(parts) == 2 and not (words[0].startswith(parts[0]) and parts[1] == initials[1:])):
            return ""
    return _name_key(full)


def _near_token_overlap(words_a: set, words_b: set) -> int:
    """近似 token 重叠数（条11 后续·owner 2026-06-15「加强识别机制」）。

    取较短的一组词，每个 token 找精确命中、至少三字母的完整词前缀，或高相似拼写
    (SequenceMatcher ≥ 0.86 且两边长度都 ≥ 4)。每个长名 token 最多用一次。
    前缀/拼写证据只供候选提示，调用方仍检查其它识别词及双侧覆盖率。用于容忍单 token 的拼写小误差
    (如 ``alcanje`` ↔ ``alcaje``), 而**不会**把姓氏不同的人凑成一对(如 ``guzman`` ↔ ``alcaje``
    相似度远低于 0.86 → 不算)。短 token(<4) 不做模糊, 避免 ``li``↔``lu`` 这类误配。
    """
    short, long = (words_a, words_b) if len(words_a) <= len(words_b) else (words_b, words_a)
    prefix_allowed = len(words_a & words_b) >= 2
    used: set = set()
    count = 0
    for t in short:
        match = None
        # 先找精确命中(优先), 再找高相似。
        if t in long and t not in used:
            match = t
        else:
            for u in long:
                if u in used:
                    continue
                # A truncated whole token is only evidence for a suggestion;
                # callers still require other identifying words and coverage.
                if prefix_allowed and min(len(t), len(u)) >= 3 and (t.startswith(u) or u.startswith(t)):
                    match = u
                    break
                if len(t) < 4 or len(u) < 4:
                    continue
                matcher = SequenceMatcher(None, t, u)
                # 性能根治: 两个 quick ratio 都是 ratio() 的上界；上界不到既有
                # 0.86 阈值的 token 不可能命中，跳过昂贵的 find_longest_match。
                if matcher.real_quick_ratio() < 0.86 or matcher.quick_ratio() < 0.86:
                    continue
                if matcher.ratio() >= 0.86:
                    match = u
                    break
        if match is not None:
            used.add(match)
            count += 1
    return count


def _vendor_profile(name: str, *, strict: bool = False) -> dict:
    raw = _name_text(name)
    folded = _name_key(raw).replace("&", " and ")
    stop_words = _VENDOR_STOP_WORDS - {"service", "services", "group"} if strict else _VENDOR_STOP_WORDS
    legal_forms = {"inc": "inc", "incorporated": "inc", "llc": "llc",
                   "corp": "corp", "corporation": "corp", "ltd": "ltd", "limited": "ltd"}
    forms = frozenset(legal_forms[word] for word in re.findall(r"[^\W_]+", folded) if word in legal_forms)
    words = [_VENDOR_TRADE_WORDS.get(w, w) for w in re.findall(r"[^\W_]+", folded)
             if w and w not in stop_words]
    compact = "".join(words) or "".join(re.findall(r"[^\W_]+", folded))
    trade_key = ()
    if strict and len(forms) == 1 and len(words) >= 2:
        trade_key = (forms, tuple(_VENDOR_TRADE_PLURALS.get(w, w) for w in words))
    return {
        "raw": raw,
        "legal_forms": forms,
        "trade_key": trade_key,
        "key": compact,
        "words": set(words),
        "word_count": len(words),
        "acronym": "".join(w[0] for w in words if w),
        "token_key": " ".join(sorted(words)),
    }


class VendorIndex:
    """Recognition-safe by default; legacy weak lookup requires explicit opt-in."""

    def __init__(self, vendors: Sequence[Vendor], *, strict_contains: bool = True):
        self.strict_contains = strict_contains
        self.all: List[Vendor] = list(vendors)
        self.by_id: Dict[str, Vendor] = {v.vendor_id.upper(): v for v in self.all if v.vendor_id}
        self.by_number: Dict[str, Vendor] = {
            v.vendor_number.upper(): v for v in self.all if v.vendor_number
        }
        self.by_name_lower: Dict[str, Vendor] = {v.name.casefold(): v for v in self.all if v.name}
        matchable = [v for v in self.all if not non_supplier_label(v.name)]
        self._name_candidates: dict[str, dict[str, Vendor]] = {}
        for vendor in matchable:
            if vendor.name:
                self._name_candidates.setdefault(_name_key(vendor.name), {})[vendor.vendor_id] = vendor
        self._profiles: List[Tuple[dict, Vendor]] = [
            (_vendor_profile(v.name, strict=strict_contains), v) for v in matchable
        ]
        self._name_choices = [(_name_key(v.name), re.compile(r"(?<!\w)" + re.escape(_name_key(v.name)) + r"(?!\w)"), v)
                              for v in matchable if sum(character.isalnum() for character in _name_key(v.name)) >= 3]
        self._normalized_candidates: dict[str, dict[str, Vendor]] = {}
        self._trade_candidates: dict[tuple, dict[str, Vendor]] = {}
        self._government_candidates: dict[str, dict[str, Vendor]] = {}
        for profile, vendor in self._profiles:
            if len(profile["key"]) >= 3:
                self._normalized_candidates.setdefault(profile["key"], {})[vendor.vendor_id] = vendor
            if profile["trade_key"]:
                self._trade_candidates.setdefault(profile["trade_key"], {})[vendor.vendor_id] = vendor
            if government_key := government_supplier_key(vendor.name):
                self._government_candidates.setdefault(government_key, {})[vendor.vendor_id] = vendor

    def resolve_one(self, raw_name: str) -> VendorResolution:
        raw = _name_text(raw_name)
        if non_supplier_label(raw):
            return VendorResolution(raw_name=raw)
        label = _VENDOR_NUMBER_LABEL.fullmatch(raw)
        if label:
            number, name = label.groups()
            named = self.resolve_one(name)
            numbered = self.by_number.get(number.upper())
            if numbered and named.vendor_id and numbered.vendor_id != named.vendor_id:
                return VendorResolution(raw_name=raw, state="ambiguous", method="number_name_conflict")
            return replace(named, raw_name=raw)
        folded = _name_key(raw)
        exact = self._name_candidates.get(folded, {})
        if len(exact) > 1:
            return VendorResolution(raw_name=raw, state="ambiguous", method="exact_name", score=1.0)
        if exact:
            return self._wrap(raw, next(iter(exact.values())), "exact_name", 1.0, "confirmed")
        government = self._government_candidates.get(government_supplier_key(raw), {})
        if len(government) > 1:
            return VendorResolution(raw_name=raw, state="ambiguous", method="government_name")
        if government:
            return self._wrap(raw, next(iter(government.values())), "government_name", 1.0, "confirmed")
        if not self.strict_contains:
            legacy_hits = [v for _, v in self._profiles if folded in _name_key(v.name) or _name_key(v.name) in folded]
            if len(legacy_hits) == 1:
                return self._wrap(raw, legacy_hits[0], "contains", 0.92, "confirmed")
        if sum(character.isalnum() for character in folded) < 3:
            return VendorResolution(raw_name=raw, state="unmatched")
        profile = _vendor_profile(raw, strict=self.strict_contains)
        normalized = self._normalized_candidates.get(profile["key"], {})
        if self.strict_contains:
            normalized = {key: vendor for key, vendor in normalized.items()
                          if not self._legal_conflict(profile, _vendor_profile(vendor.name, strict=True))}
        if len(normalized) > 1:
            return VendorResolution(raw_name=raw, state="ambiguous", method="normalized", score=1.0)
        if normalized:
            return self._wrap(raw, next(iter(normalized.values())), "normalized", 1.0, "confirmed")
        trade = self._trade_candidates.get(profile["trade_key"], {})
        if len(trade) > 1:
            return VendorResolution(raw_name=raw, state="ambiguous", method="trade_inflection")
        if trade:
            return self._wrap(raw, next(iter(trade.values())), "trade_inflection", 1.0, "confirmed")
        pattern = re.compile(r"(?<!\w)" + re.escape(folded) + r"(?!\w)")
        # Both raw and indexed names already passed the three-character gate.
        scored_by_vendor = {
            id(vendor): (0.86, vendor, "contains")
            for name, candidate_pattern, vendor in self._name_choices
            if (folded in name or name in folded)
            and (pattern.search(name) or candidate_pattern.search(folded))
        }
        # Rank all whole-word hints: a partial-word neighbor must not suppress a
        # valid hint, and competing whole-word identities must remain ambiguous.
        # Removing partial-word hits is not positive identity evidence. In
        # particular, a lone first name must not become confirmed merely because
        # other longer names were filtered out. Keep the existing scoring gates.
        for vendor_profile, vendor in self._profiles:
            score, method = self._profile_score(profile, vendor_profile)
            if score >= 0.86 and score >= scored_by_vendor.get(id(vendor), (0.0,))[0]:
                scored_by_vendor[id(vendor)] = (score, vendor, method)
        scored = list(scored_by_vendor.values())
        scored.sort(key=lambda item: item[0], reverse=True)
        if not scored:
            return VendorResolution(raw_name=raw, state="unmatched")
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.04:
            return VendorResolution(
                raw_name=raw, state="ambiguous", method=scored[0][2], score=scored[0][0]
            )
        score, vendor, method = scored[0]
        state = "confirmed" if not self.strict_contains and score >= 0.93 else "suggested"
        return self._wrap(raw, vendor, method, score, state)

    @staticmethod
    def _profile_score(a: dict, b: dict) -> Tuple[float, str]:
        # Short literal names remain available to exact/alias recognition only;
        # neither side may expand a one-letter identity through an acronym.
        if min(len(a.get("key", "")), len(b.get("key", ""))) < 3:
            return 0.0, ""
        if VendorIndex._legal_conflict(a, b):
            # A corporate suffix conflict can qualify an otherwise matching
            # name. It cannot itself turn two unrelated firms into candidates.
            return (0.86, "legal_form_conflict") if a["key"] == b["key"] else (0.0, "")
        if a.get("key") and a["key"] == b.get("key"):
            return 1.0, "normalized"
        if a.get("key") and b.get("acronym") and a["key"] == b["acronym"]:
            return 0.94, "acronym"
        if b.get("key") and a.get("acronym") and b["key"] == a["acronym"]:
            return 0.94, "acronym"
        words_a = a.get("words", set())
        words_b = b.get("words", set())
        if words_a and words_b:
            overlap = len(words_a & words_b)
            ratio = overlap / max(1, min(len(words_a), len(words_b)))
            if overlap == len(words_a) == len(words_b) and overlap >= 2:
                return 1.0, "tokens"
            # 加强识别(条11 后续·owner): 容忍单 token 拼写小误差 → 把"近似 token"也算进重叠。
            # 成立条件(都满足才算, 标 0.90=suggested 黄底待复核, 不自动 confirmed):
            #   ① 近似重叠 > 精确重叠(确实靠模糊才多认出来的);
            #   ② 覆盖短名 ≥0.8(短名几乎全对上);
            #   ③ 覆盖长名 ≥0.6(防止"短的通用名"被吞进"更长的不同公司名", 如 Floor and Decor
            #      被错配进 Supereva Floors and Decor —— 长名里 Supereva 没对应 → 覆盖率低 → 拒)。
            lo, hi = min(len(words_a), len(words_b)), max(len(words_a), len(words_b))
            if lo >= 2:
                near = _near_token_overlap(words_a, words_b)
                if near > overlap and near / lo >= 0.8 and near / hi >= 0.6:
                    return 0.90, "fuzzy_token"
            if ratio >= 0.8 and min(len(words_a), len(words_b)) >= 2:
                # A generic subset must not outrank a more complete near name.
                return 0.86, "tokens"
        token_a = a.get("token_key", "")
        token_b = b.get("token_key", "")
        if token_a and token_b:
            matcher = SequenceMatcher(None, token_a, token_b)
            # 与上面的 token 路一致：quick ratio 是精确 ratio 的严格上界，
            # 上界低于接受阈值时返回 0 不会改变 scored 候选、排序或匹配结果。
            if matcher.real_quick_ratio() < 0.86 or matcher.quick_ratio() < 0.86:
                return 0.0, "fuzzy"
            return matcher.ratio(), "fuzzy"
        return 0.0, ""

    @staticmethod
    def _legal_conflict(a: dict, b: dict) -> bool:
        left, right = a.get("legal_forms", frozenset()), b.get("legal_forms", frozenset())
        return bool(left and right and left != right)

    @staticmethod
    def _wrap(raw: str, vendor: Vendor, method: str, score: float, state: str) -> VendorResolution:
        return VendorResolution(
            raw_name=raw,
            vendor_id=vendor.vendor_id,
            vendor_name=vendor.name,
            state=state,
            method=method,
            score=score,
        )


# 模糊识别(fuzzy_token)永久排除标记(条11 后续·owner 2026-06-15 选「开启强化识别」)。
# 这些是 owner/复核确认为**不同实体**、但拼写碰巧像、会被模糊误并的——按 token 命中即拦截
# (覆盖其全部写法, 含 ZELLE 备注里的)。放代码里 = 不怕清库, 永久有效。需要再加直接扩这里。
#   supereva       = Supereva Floors and Decor(承包商) ≠ Floor and Decor(零售连锁)
#   geoengineering = GeoEngineering Consultants ≠ Calgeotech Engineering Consultants
DEFAULT_FUZZY_BLOCK_TOKENS = frozenset({"supereva", "geoengineering"})


# ★性能根治(2026-06-28): VendorResolver.resolve 结果按**内容指纹**跨实例共享 memo。
# 真机实测: 成本汇总承诺已发生锚 (_commitment_incurred_by_project) 每次新建一个**冷** VendorResolver
# 解析 ~724 合同收款单位 → 冷模糊 ~16s/次(切科目视角的 footer 卡)。解析结果是纯函数(只依赖
# 供应商 id+名 / 别名 / 模糊排除 token)→ 同内容跨实例复用已算结果。安全性: ① 结果 VendorResolution
# **不可变** → 跨线程读安全; ② 写同键幂等(GIL 下 dict 赋值原子) → 跨线程写安全; ③ 指纹覆盖全部
# 解析输入(resolve_one 只用 by_id/by_name_lower/_vendor_profile(name), 都源自 vendors) → 绝不串内容。
# 守卫测试(test_resolver_shared_memo)钉死"memo 命中结果 == 全新实例结果"。
_VENDOR_RESOLVE_MEMO: "Dict[str, Dict[str, VendorResolution]]" = {}
_VENDOR_RESOLVE_MEMO_ORDER: "List[str]" = []
_RESOLVE_MEMO_MAX = 4  # 同时只留最近几套主数据的 memo(换主数据/别名即换指纹, 旧的淘汰)


def _same_supplier_typography(left: str, right: str) -> bool:
    """Require unchanged words or corroborated spacing, retaining company qualifiers."""
    def words(name):
        name = unicodedata.normalize("NFKC", name)
        name = re.sub(r"(?<=[a-z])(?=[A-Z][a-z])", " ", name)
        name = re.sub(r"(?<=\w)['’](?=s\b)", "", name, flags=re.I)
        name = re.sub(r"\s+-\s+", " ", name)
        name = re.sub(r"(?<=[A-Za-z])&(?=[A-Za-z])", "", name)
        return [word for word in name.casefold().replace("&", " and ").split() if word != "and"]

    a, b = words(left), words(right)
    if not a or not b or not all(w.isalpha() for w in (*a, *b)):
        return False
    if a == b:
        return True
    return ("".join(a) == "".join(b)
            and any(len(word) >= 7 for word in set(a).intersection(b)))


def _shared_vendor_resolve_memo(index, aliases, fuzzy_block_tokens) -> "Dict[str, VendorResolution]":
    """按 (供应商 id+名, 别名, 模糊排除 token) 内容指纹返回进程级共享 resolve memo。指纹算不出 → 退回
    独立空 dict(行为同旧, 不共享但不出错)。"""
    try:
        import hashlib

        vendors = getattr(index, "all", None) or []
        sig = repr(
            (
                tuple(
                    sorted(
                        (
                            str(getattr(v, "vendor_id", "") or ""),
                            str(getattr(v, "vendor_number", "") or ""),
                            str(getattr(v, "name", "") or ""),
                        )
                        for v in vendors
                    )
                ),
                tuple(sorted((aliases or {}).items())),
                tuple(sorted(fuzzy_block_tokens or ())),
                bool(getattr(index, "strict_contains", False)),
            )
        )
        fp = hashlib.sha1(sig.encode("utf-8")).hexdigest()
    except Exception:  # noqa: BLE001 — 指纹失败不共享(退回独立 memo), 绝不影响正确性
        return {}
    memo = _VENDOR_RESOLVE_MEMO.get(fp)
    if memo is None:
        memo = {}
        _VENDOR_RESOLVE_MEMO[fp] = memo
        _VENDOR_RESOLVE_MEMO_ORDER.append(fp)
        while len(_VENDOR_RESOLVE_MEMO_ORDER) > _RESOLVE_MEMO_MAX:
            _VENDOR_RESOLVE_MEMO.pop(_VENDOR_RESOLVE_MEMO_ORDER.pop(0), None)
    return memo


class VendorResolver:
    def __init__(
        self,
        index: Optional[VendorIndex],
        *,
        aliases: Optional[Dict[str, str]] = None,
        fuzzy_block_tokens: Optional[set] = None,
        unconfirmed_names: set[str] | None = None,
        standard_resolver: VendorResolver | None = None,
    ):
        self.index = index or VendorIndex([])
        self._unconfirmed_names = {_name_key(name) for name in (unconfirmed_names or ())}
        self._standard_resolver = standard_resolver
        self.aliases, self._alias_conflicts = _name_aliases(aliases)
        # 代码内置默认 + 调用方(设置)增量, 都小写。
        self.fuzzy_block_tokens = set(DEFAULT_FUZZY_BLOCK_TOKENS) | {
            str(t or "").strip().casefold()
            for t in (fuzzy_block_tokens or ())
            if str(t or "").strip()
        }
        # 按内容指纹共享 memo(见上): 同主数据的"每次新建冷解析器"复用已算结果 → 去掉冷模糊重算。
        self._cache: Dict[str, VendorResolution] = _shared_vendor_resolve_memo(
            self.index, self.aliases, self.fuzzy_block_tokens
        )

    def _fuzzy_blocked(self, key: str) -> bool:
        """raw 名(已 casefold)含任一排除标记 token → 不接受模糊命中。"""
        return any(tok in key for tok in self.fuzzy_block_tokens)

    def _supplemental_spelling(self, raw, standard):
        """Recognize typography of an attested supplemental name ahead of weak hints."""
        if standard.state not in {"suggested", "ambiguous"}:
            return None
        standard = replace(standard, vendor_id="")
        profile = _vendor_profile(raw, strict=True)
        alias_id = self.aliases.get(_name_key(raw), "")
        alias_vendor = self.index.by_id.get(alias_id.upper()) if alias_id else None
        if alias_vendor is not None and alias_vendor.vendor_id.upper() not in self._standard_resolver.index.by_id:
            alias_profile = _vendor_profile(alias_vendor.name, strict=True)
            if (profile["key"] == alias_profile["key"]
                    and not VendorIndex._legal_conflict(profile, alias_profile)):
                # The catalog supplies direct provenance for the fallback
                # caption. A weak/conflicting standard keeps its UID unbound.
                standard = replace(standard, unlisted_name=alias_vendor.name)
        if standard.state != "suggested":
            return standard
        candidates = self.index._normalized_candidates.get(profile["key"], {})
        if len(candidates) != 1:
            return standard
        vendor = next(iter(candidates.values()))
        if (vendor.vendor_id.upper() in self._standard_resolver.index.by_id
                or _name_key(raw) == _name_key(vendor.name)
                or not _same_supplier_typography(raw, vendor.name)):
            return standard
        # An unlisted spelling cannot inherit an owner if its canonical name
        # itself would have triggered a standard-directory conflict.
        canonical = self._standard_resolver.resolve(vendor.name)
        if canonical.state == "unmatched":
            return VendorIndex._wrap(raw, vendor, "normalized", 1.0, "confirmed")
        return standard

    def _effective_resolution(self, result: VendorResolution, key: str) -> VendorResolution:
        # Recognition must not reassign an existing supplier from a spelling
        # score or initials alone (for example, "n" versus "NEOBITS INC").
        # Identity imports choose stable IDs separately; explicit unique aliases
        # have already been confirmed before this candidate-only boundary.
        if result.vendor_name and non_supplier_label(result.vendor_name):
            return VendorResolution(raw_name=result.raw_name)
        if (self._standard_resolver and result.state == "confirmed"
                and result.method in {"normalized", "trade_inflection", "government_name"}):
            # Typography must not bypass the standard-directory check. An
            # unspaced payee can match a supplemental spelling whose full name
            # is ambiguous in the standard directory.
            standard = self._standard_resolver.resolve(result.vendor_name)
            if standard.state != "unmatched":
                return replace(standard, raw_name=result.raw_name,
                               vendor_id=standard.vendor_id if standard.state == "confirmed" else "",
                               unlisted_name="" if standard.state == "confirmed" else result.vendor_name)
        if self.index.strict_contains and result.state != "confirmed":
            return replace(result, vendor_id="")
        if key in self._unconfirmed_names and result.state != "confirmed":
            return replace(result, vendor_id="")
        return result

    def resolve(self, raw_name: str) -> VendorResolution:
        raw = _name_text(raw_name)
        key = _name_key(raw)
        if raw.isdecimal():
            # The directory may deliberately maintain a numeric legal name or
            # exact alias. Transaction inputs validate numeric merchant evidence
            # before reaching this lookup. Numbers never take the fuzzy path.
            matches = {v.vendor_id: v for v in self.index.all if v.name == raw}
            alias = self.index.by_id.get(self.aliases.get(key, "").upper())
            if alias and (not non_supplier_label(alias.name) or alias.name == raw):
                matches[alias.vendor_id] = alias
            if key in self._alias_conflicts or len(matches) > 1:
                return VendorResolution(raw_name=raw, state="ambiguous", method="alias")
            if matches:
                return VendorIndex._wrap(raw, next(iter(matches.values())),
                                         "alias" if alias else "exact_name", 1.0, "confirmed")
            return VendorResolution(raw_name=raw)
        if non_supplier_label(raw):
            return VendorResolution(raw_name=raw)
        if key in self._alias_conflicts:
            return VendorResolution(raw_name=raw, state="ambiguous", method="alias")
        if self._standard_resolver is not None:
            standard = self._standard_resolver.resolve(raw)
            if standard.state != "unmatched":
                equivalent = self._supplemental_spelling(raw, standard)
                if equivalent is not None:
                    return equivalent
                # A suggestion/ambiguity cannot fall through into a different
                # supplemental identity. Keep the complete original fallback
                # index for names with no standard candidate.
                return standard if standard.state == "confirmed" else replace(standard, vendor_id="")
        if key in self._cache:
            cached = self._cache[key]
            if cached.raw_name != raw:
                cached = replace(cached, raw_name=raw)
            return self._effective_resolution(cached, key)
        alias = self.aliases.get(key)
        if alias:
            vendor = self.index.by_id.get(alias.upper())
            if vendor is not None:
                if non_supplier_label(vendor.name):
                    return VendorResolution(raw_name=raw)
                res = VendorIndex._wrap(raw, vendor, "alias", 1.0, "confirmed")
                self._cache[key] = res
                return res
        label = _VENDOR_NUMBER_LABEL.fullmatch(raw)
        if label:
            number, name = label.groups()
            named = self.resolve(name)
            numbered = self.index.by_number.get(number.upper())
            if numbered and named.vendor_id and numbered.vendor_id != named.vendor_id:
                return VendorResolution(raw_name=raw, state="ambiguous", method="number_name_conflict")
            return replace(named, raw_name=raw)
        res = self.index.resolve_one(raw)
        # 排除名单: 模糊命中(fuzzy_token)且名字含被拦标记 → 当作没认出(精确/缩写命中不受影响)。
        if getattr(res, "method", "") == "fuzzy_token" and self._fuzzy_blocked(key):
            res = VendorResolution(raw_name=raw, state="unmatched")
        self._cache[key] = res
        # Retain the candidate name/method/score for review, without giving a
        # suggestion an effective owner. Never alter the shared raw memo.
        return self._effective_resolution(res, key)


# ---------------------------------------------------------------------------
# Loading
# ---------------------------------------------------------------------------


def _resolve_column(df: pd.DataFrame, candidates: Sequence[str]) -> Optional[str]:
    cmap = {str(c).strip().casefold(): c for c in df.columns}
    for cand in candidates:
        if cand.casefold() in cmap:
            return cmap[cand.casefold()]
    return None


def _project_workbook_path(excel_path: str, script_dir: Optional[str] = None) -> str:
    """Prefer the shared Master Data workbook for Project definitions."""
    candidates = []
    if script_dir:
        candidates.append(os.path.join(script_dir, MASTER_DATA_FILENAME))
    if excel_path:
        candidates.append(os.path.join(os.path.dirname(excel_path), MASTER_DATA_FILENAME))
        candidates.append(excel_path)
    for path in candidates:
        if path and os.path.isfile(path):
            return path
    return excel_path


def make_project(
    project_id: str,
    name: str,
    parent_id: Optional[str] = None,
    *,
    project_number: Optional[str] = None,
    participates_in_cost: bool = False,
) -> Project:
    """Build a ``Project`` from a raw id + name (deriving door_number / street
    tokens / explicit parent-child metadata).

    Single source of truth for the xlsx loader and the DB loader so an in-DB and
    an in-xlsx project match identically. ``parent_id`` controls the parent:
      * ``None`` or ``""`` → top-level (no parent);
      * other → explicit hidden parent UID.

    ``project_number`` is display-only and never derives identity or hierarchy.
    """
    pid = str(project_id or "").strip()
    number = str(pid if project_number is None else project_number or "").strip()
    nm = _name_text(name)
    eff_parent = str(parent_id or "").strip()
    eff_parent = eff_parent or None
    return Project(
        project_id=pid,
        name=nm,
        door_number=_leading_number(nm),
        street_tokens=_tokenize_address(nm),
        is_parent=eff_parent is None,
        parent_id=eff_parent,
        project_number=number,
        participates_in_cost=participates_in_cost,
    )


def make_vendor(vendor_id: str, name: str, *, vendor_number: Optional[str] = None) -> Vendor:
    """Build a ``Vendor`` from a raw id + name (shared by xlsx and DB loaders)."""
    vid = str(vendor_id or "").strip()
    number = str(vid if vendor_number is None else vendor_number or "").strip()
    return Vendor(vendor_id=vid, name=_name_text(name), vendor_number=number)


def load_projects(excel_path: str, script_dir: Optional[str] = None) -> ProjectIndex:
    """Read project names and display numbers from the Project sheet.

    Excel project numbers are business metadata, not hidden entity identifiers.
    The import boundary resolves an existing UID by unique project name or
    generates a new opaque UID after validation.
    """
    source_path = _project_workbook_path(excel_path, script_dir)
    if not os.path.isfile(source_path):
        return ProjectIndex([])

    try:
        df = pd.read_excel(source_path, sheet_name=PROJECT_SHEET_NAME, engine="openpyxl", keep_default_na=False)
    except Exception:
        return ProjectIndex([])

    if df.empty:
        return ProjectIndex([])

    col_number = _resolve_column(
        df,
        [
            "Project Number",
            "Project No.",
            "Project No",
            "Project ID",
            "ProjectID",
            "ID",
            "项目编号",
            "编号",
        ],
    )
    col_name = _resolve_column(df, ["Name", "Project Name", "项目名称", "名称"])
    if col_name is None:
        return ProjectIndex([])

    projects: List[Project] = []
    for _, row in df.iterrows():
        raw_number = row.get(col_number, "") if col_number is not None else ""
        raw_name = row.get(col_name, "")
        number = "" if pd.isna(raw_number) else str(raw_number or "").strip()
        name = "" if pd.isna(raw_name) else str(raw_name or "").strip()
        if not name:
            continue
        projects.append(make_project("", name, project_number=number))

    return ProjectIndex(projects)


def load_vendors(excel_path: str, script_dir: Optional[str] = None) -> VendorIndex:
    """Read the Vendor sheet from Master Data."""
    source_path = _project_workbook_path(excel_path, script_dir)
    if not os.path.isfile(source_path):
        return VendorIndex([])
    try:
        df = pd.read_excel(source_path, sheet_name=VENDOR_SHEET_NAME, engine="openpyxl", keep_default_na=False)
    except Exception:
        return VendorIndex([])
    if df.empty:
        return VendorIndex([])
    col_id = _resolve_column(
        df,
        [
            "Vendor ID",
            "VendorID",
            "ID",
            "供应商编号",
            "供应商ID",
            "Vendor No",
            "Vendor No.",
        ],
    )
    col_name = _resolve_column(
        df,
        [
            "Vendor Name",
            "Name",
            "Supplier Name",
            "供应商名称",
            "收款单位",
            "Vendor",
        ],
    )
    if col_id is None and col_name is None:
        return VendorIndex([])
    vendors: List[Vendor] = []
    seen = set()
    for _, row in df.iterrows():
        vendor_id = _name_text(row.get(col_id, "")) if col_id is not None else ""
        name = _name_text(row.get(col_name, "")) if col_name is not None else ""
        if not vendor_id and not name:
            continue
        key = (vendor_id.casefold(), name.casefold())
        if key in seen:
            continue
        seen.add(key)
        vendors.append(make_vendor(vendor_id, name, vendor_number=vendor_id))
    return VendorIndex(vendors)


# ---------------------------------------------------------------------------
# Convenience for the legacy resolver use-case (Lark&Ramp_total mapping)
# ---------------------------------------------------------------------------


def resolve_record_addresses(
    addr_text: str,
    index: ProjectIndex,
) -> Tuple[List[ProjectMatch], List[str]]:
    """Resolve a multi-token address field. Returns ``(matches, unmatched_tokens)``.

    ``unmatched_tokens`` keeps any token that didn't find a unique match;
    the UI surfaces them under the project filter dropdown (item 5).
    """
    matches = index.resolve(addr_text)
    unmatched = [m.token for m in matches if not m.is_matched]
    return matches, unmatched
