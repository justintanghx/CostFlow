"""Project- and vendor-resolution behavior for the CostFlow main window.

Extracted verbatim from ``CostFlow.py`` as a behavior-preserving mixin (an
intermediate step toward a fully composed controller). ``MainWindow`` mixes
this in, so every ``self`` reference resolves through the normal MRO and runtime
behavior is unchanged.

External package symbols are imported lazily inside the methods (``SettingsDAO``,
``ProjectResolver``/``VendorResolver``, ``load_units``, ``resolve_record_addresses``,
``AREA_TYPES``, ``json``); the only module-level Qt symbol these methods need is
``QMessageBox``.
"""

from __future__ import annotations

from PyQt6.QtWidgets import QMessageBox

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

    def _auto_resolve_project_addresses(self) -> None:
        """项目 1.3 — 把每条 record 的 sw_project_addr 通过 ProjectIndex 解析。

        - 唯一匹配（含 S0069-NN → S0069-00 母项目折叠）→ 改写 sw_project_addr
          为 ``" | ".join(parent.name)``，这样筛选与显示都用规范化项目名。
        - 多义匹配（如 ``1158`` 同时对应多个母项目）→ 不改写，记入
          ``self._costflow_ambiguous_addrs`` 并在加载完成后弹一次提示。
        - 完全未匹配 → 记入 ``self._costflow_unmatched_addrs``，推送给
          ProjectFilterWidget 显示在下拉下方。
        """
        self._costflow_unmatched_addrs = []
        self._costflow_ambiguous_addrs = []
        index = self._costflow_projects
        if index is None or not getattr(index, "all", []):
            return
        try:
            from costflow.project_map import resolve_record_addresses
        except Exception as e:
            print(f"_auto_resolve_project_addresses import warning: {e}")
            return
        unmatched_set = set()
        for rec in self._costflow_records:
            addr = rec.get("sw_project_addr") or rec.get("desc_project_addr")
            if not addr:
                continue
            matches, unmatched = resolve_record_addresses(addr, index)
            if not matches:
                continue
            normalized_parts = []
            ambiguous_in_row = []
            for m in matches:
                if m.is_matched and m.matched is not None:
                    normalized_parts.append(m.matched.name)
                elif m.ambiguous:
                    # 保留原 token 以便用户人工区分。
                    normalized_parts.append(m.token)
                    ambiguous_in_row.append((m.token, list(m.ambiguous)))
                else:
                    normalized_parts.append(m.token)
            if unmatched:
                unmatched_set.update(unmatched)
            if ambiguous_in_row:
                self._costflow_ambiguous_addrs.append((rec.record_id, addr, ambiguous_in_row))
            new_value = " | ".join(p for p in normalized_parts if p)
            if new_value and new_value != addr:
                rec.effective["sw_project_addr"] = new_value
        self._costflow_unmatched_addrs = sorted(unmatched_set)
        # 把未匹配清单推到筛选栏下方。
        if self._v2_project_filter is not None:
            try:
                self._v2_project_filter.set_unmatched(self._costflow_unmatched_addrs)
            except Exception as e:
                print(f"set_unmatched warning: {e}")
        # 多义提示：启动后弹一次（只在有歧义时弹）。
        if self._costflow_ambiguous_addrs:
            try:
                preview_lines = []
                for rid, addr, ambs in self._costflow_ambiguous_addrs[:8]:
                    cand_text = "; ".join(
                        f"{tok} → " + " / ".join(p.display for p in projs[:3])
                        for tok, projs in ambs
                    )
                    preview_lines.append(
                        _ui_t("project_resolution.ambiguous.preview").format(
                            record_id=rid,
                            address=addr,
                            candidates=cand_text,
                        )
                    )
                more = (
                    _ui_t("project_resolution.ambiguous.more").format(
                        count=len(self._costflow_ambiguous_addrs) - 8
                    )
                    if len(self._costflow_ambiguous_addrs) > 8
                    else ""
                )
                QMessageBox.information(
                    self,
                    _ui_t("ui.controller.project_resolution.auto_resolve_project_addresses.title"),
                    _ui_t("project_resolution.ambiguous.message").format(
                        preview_lines="\n".join(preview_lines),
                        more_text=more,
                    ),
                )
            except Exception as e:
                print(f"ambiguous prompt warning: {e}")

    def _dropdown_options(self, key, row):
        """Provider for Grid combo-box editors (Batch A2 + Phase 6.4)."""
        try:
            if key == "cost_codes":
                if self._costflow_cost_codes is not None:
                    return self._costflow_cost_codes.dropdown_options()
                return []
            if key == "projects":
                # 项目1.5: 把 ProjectIndex 项目（"Project Number  Name"）和用户自建项目
                # 合并展示。编号只是显示前缀；编辑值必须是项目名称，不能把显示编号写回业务字段。
                from costflow.views.grid import GridChoice

                base = []
                if self._costflow_projects is not None:
                    base = [
                        GridChoice(project.display, project.name)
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
                # 识别收款单位下拉(②): 标准供应商库名称 + 用户自建。
                if self._costflow_vendors is not None:
                    try:
                        return [
                            getattr(v, "display", None) or getattr(v, "name", "")
                            for v in getattr(self._costflow_vendors, "all", []) or []
                            if (getattr(v, "name", "") or getattr(v, "display", ""))
                        ]
                    except Exception:
                        return []
                return []
            if key == "contracts":
                # 归属合同下拉(bug5 改造): 只列**当前项目**台账的合同, 每条显示
                # 「拆分项目名称 ｜ 合同范围 ｜ 供应商 ｜ 合同金额」便于挑选(不再混所有项目)。
                rc = getattr(row, "raw_cells", None) or {}
                pid = str(rc.get("recognized_project_id") or "").strip()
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
            from costflow.project_map import VendorResolver

            return VendorResolver(
                self._costflow_vendors,
                aliases=self._v2_vendor_aliases(),
            )
        except Exception as e:
            print(f"_v2_vendor_resolver warning: {e}")
            return None
