"""Project- and vendor-resolution behavior for the CostFlow main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
this in, so every ``self`` reference resolves through the normal MRO and runtime
behavior is unchanged.

External package symbols are imported lazily inside the methods (``SettingsDAO``,
``ProjectResolver``/``VendorResolver``, ``load_units``, ``AREA_TYPES``, ``json``).
"""

from __future__ import annotations

from costflow.constants import EMPTY_PROJECT_LABEL, UNMATCHED_PROJECT_LABEL
from costflow.services.i18n import t as _ui_t


class ProjectResolutionMixin:
    """Project/vendor candidate, alias, dropdown and resolver helpers."""

    # 项目筛选两类合成桶 (owner ①, 2026-06-06): 无法对应 / 空。
    EMPTY_PROJECT_LABEL = EMPTY_PROJECT_LABEL
    UNMATCHED_PROJECT_LABEL = UNMATCHED_PROJECT_LABEL

    def _v2_recognition_name_by_id(self) -> dict:
        """主数据 project_id → 现名 映射(识别项目名称按 id 取现名,改名自动跟随)。"""
        idx = getattr(self, "_costflow_projects", None)
        out: dict = {}
        for p in getattr(idx, "all", []) or []:
            pid = getattr(p, "project_id", "")
            if pid:
                out[str(pid)] = str(getattr(p, "name", "") or "")
        return out

    def _v2_project_bucket(
        self, *, recognized_id, recognized_snapshot, raw_name, resolver, name_by_id
    ) -> str:
        """两层(owner 2026-06-07): 项目筛选/汇总按「识别项目名称」列**字面值**去重归类。

        - 有冻结的 recognized_project_id(含人工确认)→ 主数据现名(改名自动跟随)。
        - 否则用识别快照名(recognized_project_name); 再否则用行项目名(raw_name)。
        - 都为空 → 「空项目名称」(空值自成一组)。

        **非标准名(如 8172)按字面保留, 不再归并到「无法对应」桶** —— 与数据展示栏「识别项目
        名称」列显示完全一致(每个不同名各成一行)。``resolver`` 不再用于归并(保留入参兼容)。
        """
        if recognized_id:
            nm = name_by_id.get(str(recognized_id)) or (recognized_snapshot or "")
            if nm:
                return nm
        disp = str(recognized_snapshot or "").strip() or str(raw_name or "").strip()
        return disp or self.EMPTY_PROJECT_LABEL

    def _v2_leaf_filter_key(self, sr, resolver, name_by_id) -> str:
        """取数叶子行(无需拆分 level0 / 拆分科目行 level3)的项目筛选键(与展示栏识别列同源)。"""
        return self._v2_project_bucket(
            recognized_id=getattr(sr, "recognized_project_id", "") or "",
            recognized_snapshot=getattr(sr, "recognized_project_name", "") or "",
            raw_name=getattr(sr, "project_name", "") or "",
            resolver=resolver,
            name_by_id=name_by_id,
        )

    def _refresh_project_filter_candidates(self) -> None:
        """候选项 = 各**取数叶子行**(无需拆分 level0 / 拆分科目行 level3)的「识别项目名称」
        **字面值去重**。

        owner 口径(2026-06-07, 两层): 项目筛选取值=「识别项目名称」列字面值; 非标准名(如 8172)
        各自成一行, 不归并到「无法对应」桶; 空值自成一组。候选与每条 record 的"识别项目筛选文本"
        都按叶子行字面识别键生成, 与 _v2_compute_project_hide_ids 的叶子级隐藏同源 → 记录入选与
        子行去留口径一致。某 record 尚无拆分行(懒加载)时退回按 sw_project_addr 解析; 无主数据时
        退回原始地址 token(保证旧测试/无主数据场景可用)。
        """
        if self._v2_project_filter is None:
            return
        index = getattr(self, "_costflow_projects", None)
        if index is None or not getattr(index, "all", []):
            # 无主数据 → 旧行为: 原始地址 token 作候选; 不预算识别文本(回退原地址匹配)。
            self._v2_record_recognized_filter_text = {}
            names = set()
            for rec in self._costflow_records or []:
                try:
                    addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
                except Exception:
                    addr = ""
                for tok in str(addr or "").split("|"):
                    tok = tok.strip()
                    if tok:
                        names.add(tok)
            try:
                self._v2_project_filter.set_project_names(sorted(names, key=str.casefold))
            except Exception as e:
                print(f"_refresh_project_filter_candidates warning: {e}")
            return

        resolver = self._v2_project_resolver()
        if resolver is None:
            try:
                from costflow.project_map import ProjectResolver

                resolver = ProjectResolver(index)
            except Exception:
                resolver = None
        name_by_id = self._v2_recognition_name_by_id()
        eng = getattr(self, "_costflow_split_engine", None)
        candidates: set = set()
        rec_text: dict = {}
        for rec in self._costflow_records or []:
            leaves = (
                [
                    r
                    for r in (eng.rows_by_record.get(rec.record_id) or [])
                    if getattr(r, "level", None) in (0, 3)
                ]
                if eng is not None
                else []
            )
            names: list = []
            if leaves:
                for sr in leaves:
                    key = self._v2_leaf_filter_key(sr, resolver, name_by_id)
                    candidates.add(key)
                    names.append(key)
            else:
                # 尚无拆分行 → 退回按 sw_project_addr token 解析。
                try:
                    addr = rec.get("sw_project_addr") or rec.get("desc_project_addr") or ""
                except Exception:
                    addr = ""
                toks = [t.strip() for t in str(addr).split("|") if t.strip()]
                if not toks:
                    names.append(self.EMPTY_PROJECT_LABEL)
                    candidates.add(self.EMPTY_PROJECT_LABEL)
                for tok in toks:
                    key = self._v2_project_bucket(
                        recognized_id="",
                        recognized_snapshot="",
                        raw_name=tok,
                        resolver=resolver,
                        name_by_id=name_by_id,
                    )
                    names.append(key)
                    candidates.add(key)
            rec_text[rec.record_id] = " | ".join(dict.fromkeys(names))
        self._v2_record_recognized_filter_text = rec_text
        try:
            self._v2_project_filter.set_project_names(sorted(candidates, key=str.casefold))
        except Exception as e:
            print(f"_refresh_project_filter_candidates warning: {e}")

    def _dropdown_options(self, key, row):
        """Provider for Grid combo-box editors (Batch A2 + Phase 6.4)."""
        try:
            if key == "cost_codes":
                if self._costflow_cost_codes is not None:
                    from costflow.views.grid import GridChoice

                    return [
                        GridChoice(
                            f"{str(entry.code).strip()} {str(entry.description).strip()}",
                            str(entry.code).strip(),
                        )
                        for entry in self._costflow_cost_codes.ordered
                        if str(getattr(entry, "code", "") or "").strip()
                        and str(getattr(entry, "description", "") or "").strip()
                    ]
                return []
            if key == "projects":
                # 项目识别的显示值和写回值都只使用主数据名称；
                # project_number 是内部标识，不得进入业务单元格或下拉候选。
                from costflow.views.grid import GridChoice

                base = []
                if self._costflow_projects is not None:
                    base = [
                        GridChoice(project.name, project.name)
                        for project in self._costflow_projects.parent_projects()
                        if project.name
                    ]
                customs = self._load_custom_projects()
                if customs:
                    seen = {choice.semantic_value.casefold() for choice in base}
                    for name in customs:
                        normalized = str(name or "").strip()
                        if normalized and normalized.casefold() not in seen:
                            base.append(GridChoice(normalized, normalized))
                            seen.add(normalized.casefold())
                return base
            if key == "vendors":
                # 供应商识别下拉只显示/写回直接名称，不夹带 vendor_number。
                if self._costflow_vendors is not None:
                    try:
                        from costflow.views.grid import GridChoice

                        return [
                            GridChoice(getattr(v, "name", ""), getattr(v, "name", ""))
                            for v in getattr(self._costflow_vendors, "all", []) or []
                            if getattr(v, "name", "")
                        ]
                    except Exception:
                        return []
                return []
            if key == "contracts":
                # 归属合同下拉(bug5 改造): 只列**当前项目**台账的合同, 每条显示
                # 「拆分项目名称 ｜ 合同范围 ｜ 供应商 ｜ 合同金额」便于挑选(不再混所有项目)。
                rc = getattr(row, "raw_cells", None) or {}
                pid = str(rc.get("recognized_project_id") or rc.get("project_id") or "").strip()
                if not pid:
                    # 回退: 用本行项目名解析成项目编码(识别项目为空时)。
                    pname = str(rc.get("project_name") or "").strip()
                    if pname and hasattr(self, "_v2_project_resolver"):
                        try:
                            res = self._v2_project_resolver().resolve_token(pname)
                            pid = str(getattr(res, "project_id", "") or "")
                        except Exception:
                            pid = ""
                if pid and hasattr(self, "_v2_contract_options_for_project"):
                    if rc.get("view_key") == "off_process_cost":
                        return [label for label, _cid in self._v2_contract_options_for_project(pid, rc.get("cost_code", ""))]
                    return [label for label, _cid in self._v2_contract_options_for_project(pid)]
                return []
            if key == "contract_kind":
                return ["主合同", "变更合同"]
            if key == "award_status":
                return ["中标", "在投标中"]
            if key == "yes_no":
                from costflow.views.grid import GridChoice

                return [
                    GridChoice(_ui_t("common.yes"), "yes"),
                    GridChoice(_ui_t("common.no"), "no"),
                ]
            if key == "area_types":
                try:
                    from costflow.cost_logic import (
                        AREA_TYPES,
                        area_type_translation_key,
                        canonical_area_type,
                    )
                    from costflow.views.grid import GridChoice

                    return [
                        GridChoice(
                            _ui_t(area_type_translation_key(value)),
                            canonical_area_type(value),
                        )
                        for value in AREA_TYPES
                        if area_type_translation_key(value)
                    ]
                except Exception:
                    return []
            if key == "project_area_types":
                from costflow.views.grid import GridChoice

                return [
                    GridChoice(_ui_t("area.type.building"), "building_area"),
                    GridChoice(_ui_t("area.type.living"), "living_area"),
                ]
            if key == "sub_row":
                from costflow.views.grid import GridChoice

                return [GridChoice(_ui_t("project.row_type.sub"), "yes")]
            if key in {"units", "unit"}:
                # Phase 6.4 — cache the unit list on first request so we don't
                # re-read the Excel sheet on every dropdown open.
                if not hasattr(self, "_v2_units_cache") or not self._v2_units_cache:
                    try:
                        from costflow.paths import inputs_dir
                        from costflow.unit_loader import load_units

                        self._v2_units_cache = load_units(inputs_dir(self.script_dir()))
                    except Exception as e:
                        print(f"unit_loader.load_units error: {e}")
                        self._v2_units_cache = []
                return list(self._v2_units_cache)
            return []
        except Exception as e:
            print(f"dropdown_options({key}) error: {e}")
            return []

    # 项目 1.5 — 自建项目持久化（settings.custom_projects = JSON list）。
    def _load_custom_projects(self):
        if hasattr(self, "_custom_projects_cache") and self._custom_projects_cache is not None:
            return list(self._custom_projects_cache)
        names = []
        try:
            from costflow.db import SettingsDAO

            if self._costflow_db is not None:
                raw = SettingsDAO(self._costflow_db).get("custom_projects")
                if raw:
                    import json as _json

                    try:
                        decoded = _json.loads(raw)
                        if isinstance(decoded, list):
                            names = [str(x) for x in decoded if x]
                    except Exception:
                        names = [s.strip() for s in raw.split("|") if s.strip()]
        except Exception as e:
            print(f"_load_custom_projects warning: {e}")
        self._custom_projects_cache = names
        return list(names)

    def _save_custom_projects(self, names):
        try:
            import json as _json

            from costflow.db import SettingsDAO

            if self._costflow_db is None:
                return
            SettingsDAO(self._costflow_db).set(
                "custom_projects", _json.dumps(list(names), ensure_ascii=False)
            )
            self._custom_projects_cache = list(names)
        except Exception as e:
            print(f"_save_custom_projects warning: {e}")

    def _register_custom_project_value(self, value):
        """Tease apart a sw_project_addr value (possibly "A | B | C") and add
        any token that doesn't appear in the Project sheet to the custom
        project list, so the next dropdown opens with the new option present.
        """
        if not value:
            return
        try:
            tokens = [t.strip() for t in str(value).split("|") if t.strip()]
            if not tokens:
                return
            existing_names = set()
            existing_ids = set()
            if self._costflow_projects is not None:
                for p in self._costflow_projects.all:
                    existing_names.add(p.name.casefold())
                    existing_names.add(p.display.casefold())
                    if p.project_id:
                        existing_ids.add(p.project_id.casefold())
            customs = list(self._load_custom_projects())
            existing_customs = {c.casefold() for c in customs}
            changed = False
            for tok in tokens:
                tok_cf = tok.casefold()
                if tok_cf in existing_names or tok_cf in existing_ids:
                    continue
                if tok_cf in existing_customs:
                    continue
                customs.append(tok)
                existing_customs.add(tok_cf)
                changed = True
            if changed:
                self._save_custom_projects(customs)
        except Exception as e:
            print(f"_register_custom_project_value warning: {e}")

    def _v2_project_aliases(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            import json as _json

            from costflow.db import SettingsDAO

            raw = SettingsDAO(self._costflow_db).get("project_aliases")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_project_aliases warning: {e}")
            return {}

    def _v2_project_alias_ignores(self) -> list:
        if self._costflow_db is None:
            return []
        try:
            import json as _json

            from costflow.db import SettingsDAO

            raw = SettingsDAO(self._costflow_db).get("project_alias_ignores")
            data = _json.loads(raw) if raw else []
            return data if isinstance(data, list) else []
        except Exception as e:
            print(f"_v2_project_alias_ignores warning: {e}")
            return []

    def _v2_vendor_aliases(self) -> dict:
        if self._costflow_db is None:
            return {}
        try:
            import json as _json

            from costflow.db import SettingsDAO

            raw = SettingsDAO(self._costflow_db).get("vendor_aliases")
            data = _json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            print(f"_v2_vendor_aliases warning: {e}")
            return {}

    def _v2_save_project_alias(self, raw_token: str, project_id: str) -> None:
        if self._costflow_db is None:
            return
        try:
            import json as _json

            from costflow.db import SettingsDAO

            dao = SettingsDAO(self._costflow_db)
            data = self._v2_project_aliases()
            data[str(raw_token or "").strip()] = str(project_id or "").strip()
            dao.set("project_aliases", _json.dumps(data, ensure_ascii=False))
            self._v2_project_alias_version += 1
            # 别名变了 = 项目识别/名称变了。提升 data_gen + 清派生输入缓存(防切视角用旧缓存滞后)。
            self._v2_bump_data_gen()
        except Exception as e:
            print(f"_v2_save_project_alias warning: {e}")

    def _v2_project_resolver(self):
        try:
            from costflow.project_map import ProjectResolver

            return ProjectResolver(
                self._costflow_projects,
                aliases=self._v2_project_aliases(),
                ignores=self._v2_project_alias_ignores(),
            )
        except Exception as e:
            print(f"_v2_project_resolver warning: {e}")
            return None

    def _v2_vendor_resolver(self):
        try:
            from costflow.services.supplier_directory import supplier_resolver_from_index

            return supplier_resolver_from_index(
                self._costflow_vendors,
                aliases=self._v2_vendor_aliases(),
            )
        except Exception as e:
            print(f"_v2_vendor_resolver warning: {e}")
            return None
