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
"""

from __future__ import annotations

import os
import re
import threading
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

import pandas as pd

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
_DOOR_RE = re.compile(r"^(\d+[a-z]?)\b", re.IGNORECASE)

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

    @property
    def key(self) -> str:
        if self.project_id:
            return self.project_id
        return f"raw:{self.raw_token}".strip()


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

    @property
    def key(self) -> str:
        return self.vendor_id or f"raw:{self.raw_name}".strip()


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def _leading_number(text: str) -> str:
    m = re.match(r"^\s*(\d+[A-Za-z]?)\b", text or "")
    return m.group(1) if m else ""


def _tokenize_address(text: str) -> List[str]:
    if not text:
        return []
    tokens = re.split(r"[\s,，\.;/\\\-_#]+", text.lower())
    return [t for t in tokens if t and t not in {"st", "ave", "rd", "blvd", "ln", "dr"}]


def _normalize_token(tok: str) -> str:
    tok = (tok or "").strip().lower().rstrip(".")
    return _STREET_SUFFIX_MAP.get(tok, tok)


def _address_tokens(text: str) -> List[str]:
    """Split an address string into normalized tokens."""
    if not text:
        return []
    cleaned = re.sub(r"[,，\.;#/\\\-_#]+", " ", text.lower())
    raw = re.split(r"\s+", cleaned.strip())
    return [_normalize_token(t) for t in raw if t]


def _door_number(text: str) -> str:
    m = _DOOR_RE.match((text or "").strip())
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
    core = normalize_address_core(text)
    if not core:
        return []
    out: List[str] = [core]
    tokens = core.split()
    if len(tokens) < 3:
        return out
    suffix_idx = next(
        (
            i
            for i, tok in enumerate(tokens)
            if tok in _STREET_SUFFIX_VALUES or tok in {"way", "cir", "ter", "pkwy"}
        ),
        -1,
    )
    if suffix_idx < 1:
        return out
    street_tail = tokens[suffix_idx - 1 : suffix_idx + 1]
    leading = tokens[: suffix_idx - 1]
    doors = [tok for tok in leading if re.fullmatch(r"\d+[a-z]?", tok, re.IGNORECASE)]
    for door in doors:
        variant = " ".join([door] + street_tail).strip()
        if variant and variant not in out:
            out.append(variant)
    return out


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
    project_doors = {_door_number(c) for c in expanded_address_cores(project.name)}
    project_doors.discard("")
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
    ):
        self.all: List[Project] = list(projects)
        self.legacy_fuzzy_identity_labels = bool(legacy_fuzzy_identity_labels)
        self.by_id: Dict[str, Project] = {p.project_id.upper(): p for p in self.all if p.project_id}
        self.by_number: Dict[str, Project] = {
            p.project_number.upper(): p for p in self.all if p.project_number
        }
        self.by_name_lower: Dict[str, Project] = {p.name.lower(): p for p in self.all if p.name}
        self.by_name_lower_all: Dict[str, List[Project]] = {}
        for project in self.all:
            if project.name:
                self.by_name_lower_all.setdefault(project.name.lower(), []).append(project)
        # Door-number -> every project name sharing that leading number.
        self.by_door: Dict[str, List[Project]] = {}
        for p in self.all:
            doors = {
                _door_number(core) for core in expanded_address_cores(p.name) if _door_number(core)
            }
            if p.door_number:
                doors.add(p.door_number.lower())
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
            (p.name.lower(), p)
            for p in self.all
            if p.name
        ]
        self._fuzzy_choice_labels = [choice for choice, _project in self._fuzzy_choices]
        self._norm_core_choices: List[Tuple[str, Project]] = [
            (core, p) for p in self.all if p.name for core in expanded_address_cores(p.name)
        ]
        self._norm_core_choice_labels = [choice for choice, _project in self._norm_core_choices]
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

    # ---- single-token resolution ---------------------------------------
    def resolve_one(self, token: str) -> ProjectMatch:
        token = (token or "").strip()
        if not token:
            return ProjectMatch(token="", matched=None, method="none")

        # 2) exact Name (case insensitive) — direct dict, then substring
        low = token.lower()
        if low in self.by_name_lower:
            exact_name_hits = self.by_name_lower_all.get(low, [])
            if len(exact_name_hits) > 1:
                match = ProjectMatch(token=token, matched=None, method="exact_name", score=1.0)
                match.ambiguous = exact_name_hits
                return match
            return self._wrap(token, self.by_name_lower[low], "exact_name", 1.0)
        door_token = re.fullmatch(r"\d+[A-Za-z]?", token) is not None
        substring_hits = [] if door_token else [p for p in self.all if low in p.name.lower()]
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

        # Pure door tokens are an explicit project-name recognition form.  Do
        # not let the generic normalized-core path reinterpret them first: a
        # shared door number must remain visibly ambiguous across families.
        if door_token:
            candidates = self.by_door.get(token.lower(), [])
            if len(candidates) == 1:
                return self._wrap(token, candidates[0], "door", 0.95)
            if len(candidates) > 1:
                m = ProjectMatch(token=token, matched=None, method="door")
                m.ambiguous = candidates
                return m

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
            if not norm_name or not _doors_compatible(core, norm_name):
                continue
            if core == norm_name or core in norm_name or norm_name in core:
                pid = project.project_id.upper()
                if pid not in seen:
                    seen.add(pid)
                    hits.append(project)
        if len(hits) == 1:
            return hits
        if len(hits) > 1:
            return hits
        # Fuzzy on normalized cores only (higher cutoff for accuracy).
        match = self._fuzzy_lookup(core, threshold=82.0, choices=self._norm_core_choices)
        if match:
            projects = match[0]
            # ★Owner 2026-06-24 铁律(项目名称识别·门牌号严格匹配): 模糊回退也要扛门牌号闸。
            # a67de51 D5 修了 Step 4 fuzzy(全名 fuzzy) 与 Step 2.5 主循环, 漏了这一处 fallback →
            # 11893 走这里被 rapidfuzz WRatio("11893 berlyn dove ct", "11891 berlyn dove ct") 极高
            # 串到 11891 项目(差一位数字, 门牌号实际是不同项目)。用多门牌号版闸: input 门牌号必须
            # 在项目所有 expanded cores 的门牌号集里(允许多门牌号项目"1334 & 1348 Miller"); 否则拒。
            return [
                project
                for project in projects
                if _doors_compatible_multi(core, project)
            ]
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
        pool = choices or self._fuzzy_choices
        if not pool:
            return None
        query = token.lower()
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

    def _wrap(self, token: str, project: Project, method: str, score: float) -> ProjectMatch:
        return ProjectMatch(
            token=token,
            matched=project,
            raw_match=project,
            method=method,
            score=score,
        )

    # ---- multi-token (pipe-delimited) ----------------------------------
    def resolve(self, addr_text: str) -> List[ProjectMatch]:
        tokens = [t.strip() for t in (addr_text or "").split("|") if t.strip()]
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
        self.aliases = {
            str(k or "").strip().casefold(): str(v or "").strip()
            for k, v in (aliases or {}).items()
        }
        self.ignores = {str(v or "").strip().casefold() for v in (ignores or [])}
        self._cache: Dict[str, ProjectResolution] = {}

    def resolve_token(self, token: str) -> ProjectResolution:
        raw = str(token or "").strip()
        cache_key = raw.casefold()
        if not raw:
            return ProjectResolution(raw_token="")
        if cache_key in self._cache:
            return self._cache[cache_key]
        if cache_key in self.ignores:
            res = ProjectResolution(raw_token=raw, state="ignored", method="user_ignore")
            self._cache[cache_key] = res
            return res
        alias_pid = self.aliases.get(cache_key)
        if alias_pid:
            project = self.index.by_id.get(alias_pid.upper())
            if project is not None:
                res = self._from_project(raw, project, "alias", 1.0, "confirmed")
                self._cache[cache_key] = res
                return res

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
        self._cache[cache_key] = res
        return res

    def resolve_text(self, text: str) -> List[ProjectResolution]:
        tokens = [t.strip() for t in (text or "").split("|") if t.strip()]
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
        if match.method in {"exact_name", "norm_core"}:
            return "confirmed"
        if match.method == "prefix_core":
            return "suggested"
        if match.method == "door":
            return "suggested"
        if match.method == "fuzzy" and match.score >= 0.90:
            return "confirmed"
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
    and is unnecessary; item 1C-2, owner 2026-06-06). Yellow 待确认 only for 多义
    (ambiguous) / 识别不出 (unmatched)."""
    res = resolver.resolve_token(project_name)
    needs_confirm = res.state in {"ambiguous", "unmatched"}
    return SplitProjectRecognition(
        project_id=res.project_id or "",
        project_name=res.project_name or "",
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


def _near_token_overlap(words_a: set, words_b: set) -> int:
    """近似 token 重叠数（条11 后续·owner 2026-06-15「加强识别机制」）。

    取较短的一组词, 每个 token 在另一组里找**精确命中**或**高相似**(SequenceMatcher ≥ 0.86 且
    两边长度都 ≥ 4)的对应(每个长名 token 最多用一次)。用于容忍单 token 的拼写小误差
    (如 ``alcanje`` ↔ ``alcaje``), 而**不会**把姓氏不同的人凑成一对(如 ``guzman`` ↔ ``alcaje``
    相似度远低于 0.86 → 不算)。短 token(<4) 不做模糊, 避免 ``li``↔``lu`` 这类误配。
    """
    short, long = (words_a, words_b) if len(words_a) <= len(words_b) else (words_b, words_a)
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


def _vendor_profile(name: str) -> dict:
    raw = str(name or "").strip()
    folded = raw.casefold().replace("&", " and ")
    words = [_VENDOR_TRADE_WORDS.get(w, w) for w in re.split(r"[^0-9a-z]+", folded)
             if w and w not in _VENDOR_STOP_WORDS]
    compact = "".join(words) or re.sub(r"[^0-9a-z]+", "", folded)
    return {
        "raw": raw,
        "key": compact,
        "words": set(words),
        "word_count": len(words),
        "acronym": "".join(w[0] for w in words if w),
        "token_key": " ".join(sorted(words)),
    }


class VendorIndex:
    def __init__(self, vendors: Sequence[Vendor], *, strict_contains: bool = False):
        self.strict_contains = strict_contains
        self.all: List[Vendor] = list(vendors)
        self.by_id: Dict[str, Vendor] = {v.vendor_id.upper(): v for v in self.all if v.vendor_id}
        self.by_number: Dict[str, Vendor] = {
            v.vendor_number.upper(): v for v in self.all if v.vendor_number
        }
        self.by_name_lower: Dict[str, Vendor] = {v.name.casefold(): v for v in self.all if v.name}
        self._name_candidates: dict[str, dict[str, Vendor]] = {}
        for vendor in self.all:
            if vendor.name:
                self._name_candidates.setdefault(vendor.name.casefold(), {})[vendor.vendor_id] = vendor
        self._profiles: List[Tuple[dict, Vendor]] = [
            (_vendor_profile(v.name), v) for v in self.all if v.name
        ]

    def resolve_one(self, raw_name: str) -> VendorResolution:
        raw = str(raw_name or "").strip()
        if not raw:
            return VendorResolution(raw_name="")
        folded = raw.casefold()
        exact = self._name_candidates.get(folded, {})
        if len(exact) > 1:
            return VendorResolution(raw_name=raw, state="ambiguous", method="exact_name", score=1.0)
        if exact:
            return self._wrap(raw, next(iter(exact.values())), "exact_name", 1.0, "confirmed")
        substring_hits = [
            v
            for v in self.all
            if folded and (folded in v.name.casefold() or v.name.casefold() in folded)
        ]
        if self.strict_contains:
            # A short retained name such as "An" is not part of "Appliance".
            # Recognition opts in; master-import identity keeps its old index.
            substring_hits = [v for v in substring_hits if v.name and (
                re.search(r"(?<!\w)" + re.escape(folded) + r"(?!\w)", v.name.casefold())
                or re.search(r"(?<!\w)" + re.escape(v.name.casefold()) + r"(?!\w)", folded)
            )]
        if len(substring_hits) == 1 and not self.strict_contains:
            return self._wrap(raw, substring_hits[0], "contains", 0.92, "confirmed")
        profile = _vendor_profile(raw)
        scored: List[Tuple[float, Vendor, str]] = []
        for vendor_profile, vendor in self._profiles:
            score, method = self._profile_score(profile, vendor_profile)
            if score >= 0.86:
                scored.append((score, vendor, method))
        scored.sort(key=lambda item: item[0], reverse=True)
        if self.strict_contains and len(substring_hits) == 1:
            hit = substring_hits[0]
            # Compare a containing name with the other existing profile
            # candidates before accepting it. A broader name must not mask a
            # stronger specific name, or bypass the normal ambiguity margin.
            scored = [(max(score, 0.92) if v.vendor_id == hit.vendor_id else score, v, method)
                      for score, v, method in scored]
            if not any(v.vendor_id == hit.vendor_id for _, v, _ in scored):
                scored.append((0.92, hit, "contains"))
            scored.sort(key=lambda item: item[0], reverse=True)
            separated = len(scored) < 2 or scored[0][0] - scored[1][0] >= 0.04
            if separated and scored[0][1].vendor_id == hit.vendor_id:
                return self._wrap(raw, hit, "contains", 0.92, "confirmed")
        if not scored:
            return VendorResolution(raw_name=raw, state="unmatched")
        if len(scored) > 1 and scored[0][0] - scored[1][0] < 0.04:
            return VendorResolution(
                raw_name=raw, state="ambiguous", method=scored[0][2], score=scored[0][0]
            )
        score, vendor, method = scored[0]
        state = "confirmed" if score >= 0.93 else "suggested"
        return self._wrap(raw, vendor, method, score, state)

    @staticmethod
    def _profile_score(a: dict, b: dict) -> Tuple[float, str]:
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
            if ratio >= 0.8 and min(len(words_a), len(words_b)) >= 2:
                return ratio, "tokens"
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
        self._unconfirmed_names = {str(name).strip().casefold() for name in (unconfirmed_names or ())}
        self._standard_resolver = standard_resolver
        self.aliases = {
            str(k or "").strip().casefold(): str(v or "").strip()
            for k, v in (aliases or {}).items()
        }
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

    def _effective_resolution(self, result: VendorResolution, key: str) -> VendorResolution:
        # Recognition must not reassign an existing supplier from a spelling
        # score or initials alone (for example, "n" versus "NEOBITS INC").
        # Default/master-import resolution and explicit aliases are unchanged.
        if self.index.strict_contains and result.state == "confirmed" and result.method in {"fuzzy", "acronym"}:
            return replace(result, state="suggested", vendor_id="")
        if key in self._unconfirmed_names and result.state != "confirmed":
            return replace(result, vendor_id="")
        return result

    def resolve(self, raw_name: str) -> VendorResolution:
        raw = str(raw_name or "").strip()
        key = raw.casefold()
        if self._standard_resolver is not None:
            standard = self._standard_resolver.resolve(raw)
            if standard.state != "unmatched":
                # A suggestion/ambiguity cannot fall through into a different
                # supplemental identity. Keep the complete original fallback
                # index for names with no standard candidate.
                return standard if standard.state == "confirmed" else replace(standard, vendor_id="")
        if key in self._cache:
            cached = self._cache[key]
            return self._effective_resolution(cached, key)
        alias = self.aliases.get(key)
        if alias:
            vendor = self.index.by_id.get(alias.upper())
            if vendor is not None:
                res = VendorIndex._wrap(raw, vendor, "alias", 1.0, "confirmed")
                self._cache[key] = res
                return res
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
    nm = str(name or "").strip()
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
    )


def make_vendor(vendor_id: str, name: str, *, vendor_number: Optional[str] = None) -> Vendor:
    """Build a ``Vendor`` from a raw id + name (shared by xlsx and DB loaders)."""
    vid = str(vendor_id or "").strip()
    number = str(vid if vendor_number is None else vendor_number or "").strip()
    return Vendor(vendor_id=vid, name=str(name or "").strip(), vendor_number=number)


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
        df = pd.read_excel(source_path, sheet_name=PROJECT_SHEET_NAME, engine="openpyxl")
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
        df = pd.read_excel(source_path, sheet_name=VENDOR_SHEET_NAME, engine="openpyxl")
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
        vendor_id = str(row.get(col_id, "") or "").strip() if col_id is not None else ""
        name = str(row.get(col_name, "") or "").strip() if col_name is not None else ""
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
