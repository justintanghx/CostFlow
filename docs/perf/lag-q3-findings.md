# 卡顿提速 Q3 深挖结果 (2026-06-24, 27-agent workflow on 真库)

> 来源: 多 agent workflow(cProfile 真库剖析 + 对抗验证), 原始 JSON 见 q3-workflow-raw.json。
> 真库 = %APPDATA%/CostFlow/costflow.db (29,981 records, 356 父项目, 469 norm_core 候选)。
> ★核心发现: 稳态编辑已到 build_rows ~2.4s 地板; **冷路径(首开/识别输入变化后全量重拆)真瓶颈是「识别模糊匹配」**(difflib 成本码 + project_map 门牌号正则), 冷拆 ~20s+。

## cProfile 热点 (真库)

### build_rows COST_CODE on real DB (29,981 records); cProfile, 3 iterations, totals divided by 3 for single-run. NOTE: rows_by_record cache is empty at start, so iteration 1 is a COLD full auto_split (al

- **difflib.SequenceMatcher.quick_ratio** (Lib/difflib.py:622) tottime~8423ms ncalls=558426 (186142/run)
  - Cheap-upper-bound filter inside the cost-code fuzzy loop (_recognize_split_impl step 2). Called for every (dictionary candidate that passed real_quick_ratio) x (unique code,detail pair). Single biggest self-time consumer: ~186k calls/run building char-frequency tables.
- **_recognize_split_impl** (costflow/services/budget_recognition.py:249) tottime~5464.7ms ncalls=20098 (6699/run)
  - Per-(cost_code,detail) recognition. ~6,700 unique pairs/run, each looping over all dictionary fuzzy candidates with difflib. cumtime 112.7s/3=37.6s/run = it IS the cost-code view; tottime is its own loop overhead (set_seq1, is_sub substring checks, key compares).
- **difflib.SequenceMatcher.real_quick_ratio** (Lib/difflib.py:651) tottime~5085ms ncalls=7609699 (2536566/run)
  - First (cheapest) filter in the fuzzy loop, run for EVERY candidate of every unique pair = 2.5M calls/run. Length-only upper bound; sheer call volume (candidate count x unique pairs) makes it hot even though each call is trivial.
- **difflib.SequenceMatcher.find_longest_match** (Lib/difflib.py:305) tottime~5059.3ms ncalls=326172 (108724/run)
  - The real O(n*m) ratio() work for the ~326k candidates that survived both cheap filters. This is the irreducible matching cost for genuinely-close candidates.
- **dict.get** ({built-in}) tottime~4301.7ms ncalls=30560216 (10186739/run)
  - 10.2M dict.get/run, mostly Record.get (schema.py:269) and difflib b2j lookups. Symptom of scanning the full cost-code dictionary per pair and re-reading Record fields token-by-token in auto_split.
- **_fuzzy_lookup** (costflow/project_map.py:475) tottime~2143.3ms ncalls=2250 (750/run)
  - Project-name fuzzy match (rapidfuzz WRatio over all project labels, or difflib fallback). 750 calls/run = number of distinct unmatched/fuzzy address tokens; each scans the entire project pool. 6.4s/3 tottime.

### load_headless 启动管线 cProfile 剖析 (真实库 29,981 记录, 单次 load_headless)

- **loader.load_flow_transactions** (costflow/loader.py:283) tottime~2631ms ncalls=1
  - 主体循环跑 29,981 行, 每行 for key in COLUMN_KEYS 调 _clean(约24列)+建 Record。tottime 是循环/dict 建构本身; 子调用(_clean/_parse_payment_date)另计。cumtime 23.0s = 启动管线最大块。
- **db.FlowTransactionDAO.all_rows** (costflow/db.py:2828) tottime~3874ms ncalls=2
  - 被调 2 次(load_flow_transactions 1 次 + hydrate_recognition_from_db 1 次), 每次 SELECT * 全表 29,981 行再用 {key: row[key] for key in row.keys()} 把每行 Row 重建成 dict。两次=纯重复全表读+dict 物化, cumtime 12.5s。第二次读的是与第一次完全相同的行。
- **loader._clean** (costflow/loader.py:37) tottime~4125ms ncalls=719544
  - 约 24 列 × 29,981 行 = 71.9 万次。每次都先 try: pd.isna(value) —— 对来自 SQLite 的 str/None/int/float 走 pandas missing._isna 重派发(missing.isna 71.9 万次另耗 cum 2.2s)。绝大多数值是普通 str, pandas 检查纯属浪费。
- **sqlite3 Cursor.fetchall** ({method 'fetchall' of 'sqlite3.Cursor'}) tottime~4643ms ncalls=13
  - 底层把全表行拉进内存。因 all_rows 被调 2 次, flow_transactions 全表被 fetch 两遍 —— 本质 I/O 但有一半是重复读造成。
- **sqlite3 Connection.execute** ({method 'execute' of 'sqlite3.Connection'}) tottime~5163ms ncalls=190
  - SQL 执行总耗时(含 flow_transactions 两次 SELECT *、split_rows、cell_state 等)。重复的全表 SELECT 占其中一份。
- **loader._parse_payment_date** (costflow/loader.py:72) tottime~296ms ncalls=29981
  - 每行调一次, 内部 datetime.strptime(digits[:8], '%Y%m%d') 走 _strptime 正则解析机器(strptime 29,981 次 cum 3.2s, _strptime tottime 1.44s)。格式固定却用通用 strptime, 是已知慢路径。

## ✅ SHIP — 真库验证算法等价, 可直接做 (6)

### 门牌号分桶 _norm_core_choices: token 只比同门牌号候选 (消 469→~14 内层 _doors_compatible 扫描)
- **file**: costflow/project_map.py:436-458 (_normalized_core_hits 内层循环), 配套建桶在 ProjectIndex.__init__ 第 351-353 行后
- **省**: ~5500ms | risk=low | kind=algo-equivalent | **flag**: PERF_NORM_CORE_DOOR_BUCKET
- **现状**: _normalized_core_hits 每个 token 都全量遍历 self._norm_core_choices(真库 469 条), 每条调 _doors_compatible(core, norm_name) 做门牌号闸。_doors_compatible 内部对两侧各跑一次 _door_number 编译正则 .match()。真库冷拆 build_rows(无缓存) cProfile 实测: _door_number 被调 2,602,362 次, _doors_compatible 1,301,181 次; 非剖析纯墙钟下 _door_number 单累计 6.38s(占 83.5s 冷拆的 ~8%), 加上循环迭代/元组解包开销更高。每次扫描 469 候选里, 与该 token 门牌号相同的通常只有 1-2 条, 其余 460+ 条全是「门牌号不同→_doors_compatible 返回 False→丢弃」的纯浪费比较。fuzzy 兜底(line 455)在子串循环命中 0 时才触发, 仅 13/95 token 走到。
- **改法**: 在 ProjectIndex.__init__ 构建 _norm_core_choices 后, 一次性预建两个桶: self._norm_core_by_door: Dict[str, List[Tuple[str,Project]]] = 按 _door_number(norm_name) 分组(只收门牌号非空的候选), 和 self._norm_core_doorless: List[Tuple[str,Project]] = 门牌号为空的候选(真库仅 3 条: 'n capitol ave'/'horizontal'/'sb9adu 1200 sherwood ave')。在 _normalized_core_hits 里, 算出 d = _door_number(core): 若 d 非空, 把循环的迭代对象从 self._norm_core_choices 换成 self._norm_core_by_door.get(d, []) + self._norm_core_doorless(同门牌号桶 + 永远附带 doorless 桶); 若 d 为空(query 无门牌号), 保持遍历全量 self._norm_core_choices(此时 _doors_compatible 对所有候选都返回 True, 无法收窄, 真库仅 2/95 token 属此类)。循环体内的 _doors_compatible 调用可保留(冗余但安全)或去掉(桶已保证门牌号兼容)——建议保留以零行为风险。fuzzy 兜底(line 455 choices=self._norm_core_choices)保持全量不动。flag 关闭时直接走旧的全量遍历分支。同样的桶可顺带给 line 431 的 fuzzy 门牌号闸用(可选, 非必须)。
- **正确性论证**: 算法等价(同输入→同输出), 非 UX。关键在 _doors_compatible 的不对称语义: 仅当两侧门牌号都非空且不等才返回 False; 任一侧门牌号为空即返回 True。因此对一个有门牌号 d 的 query, 老全量循环里能通过门牌号闸的候选恰好是「门牌号==d 的候选」∪「门牌号为空的候选」——这正是 _norm_core_by_door[d] + _norm_core_doorless。doorless 桶必须始终附加(否则会漏掉 'horizontal' 这类命名项目, 它可能经子串闸 core in norm_name 命中, 漏掉=识别集变化=金额可能落错项目, 红线)。query 无门牌号时不收窄, 与老逻辑逐字相同。循环体的子串判定(core==norm_name or core in norm_name or norm_name in core)和 pid 去重不变; 多命中时结果交给 _collapse_family(按 base 集合+min 取, 与候选顺序无关)或 len(parents)==1 判定, 都只看命中「集合」不看顺序, 故桶+doorless 拼接顺序不影响最终 ProjectMatch。fuzzy 兜底只在子串循环 0 命中时触发, 而桶版与全量版子串命中集合相同→兜底触发条件相同→走同一 _fuzzy_lookup(全量 choices)。已用真库(C:\Users\thuai\AppData\Roaming\CostFlow\costflow.db, 356 父项目/469 norm_core 候选)对引擎实际解析的全部 95 个不同 SplitRow project token 做候选集合按 (name,pid) 逐一比对: 老全量过滤 vs 新桶+doorless, 0 mismatch。落地后用 correctness_oracle: snapshot_from_db(真库) 在 flag 关/开两版各取 4 视角×19 金额键快照, snapshot_equal 须 0 差异(tol=0.005)字节级证明识别未变→所有视角金额未变。
- **裁判**: rec=ship correctness=True faster=True redline=False
  - 在真库(100MB, 29981 records, 356 父项目, 469 norm_core 候选)上实测核实, 不是纸上推演。

正确性=保(实证, 非仅论证):
- correctness_oracle snapshot_equal 4视角×19金额键: True, 0 diff(财务字节级不变)。
- 对引擎实际跑的全部 2780 个 nch 调用逐一比「全量门闸通过 pid 集合 vs 桶+doorless 通过 pid 集合」: 0 mismatch。
- 唯一的逐 token 列表差异=3 个 token('1'/'2'/'116 N Capitol Ave'), 全是「同集合不同顺序」(set 相等、len 相等)。顺序变源于 doorless 桶拼在 door 桶之后。这些多命中列表只交给 _collapse_family(按 base 集合, 与顺序无关)和 len(parents)==1 判定, 无任何下游按 index/首元素取——顺序变化可证无害。这正是 snapshot 仍 0 diff 的原因。
- doorless 桶必须始终附加=已实证真有必要: 候选 'sb9adu 1200 sherwood ave'(门牌号为空→进 doorless)能被带门牌号 query '1200 sherwood ave' 经子串闸命中; 候选已正确处理(永远附 doorless)。
- 桶键 _door_number(norm_name) 确定性, 与 _doors_compatible 内部对 b 算的 _door_number 完全同源, 无 build-time/query-time 漂移。
- 95.8% 的语义判据正确: _doors_compatible 仅「双方门牌号都非空且不等」才 False, 故 query 有门牌号 d 时通过门闸的候选恰=门牌号==d ∪ 门牌号空, 即 by_door[d]+doorless。query 无门牌号(2780 中仅 51 个)保持全量, 与旧逻辑逐字相同。

真省=真, 但比标称窄:
- 隔离微基准(真 token 流 2780 个, best-of-3): 全量 nch 8982ms → 桶 5045ms = 省 3936ms(43.8%); 平均候选/次 469→14.1, 与「~14」吻合, 迭代量 130 万→3.9 万(33x)。
- ★关键修正: nch 只在「会话冷启动第一次 build_rows」触发(2780 次); 第二次起每次 warm rebuild nch 触发 0 次(build_rows 自带行级缓存短路)。故本修只省冷启动, 不省「改一格再刷新」的 warm 编辑延迟。
- est_savings_ms=5500 偏乐观: 实测隔离约 3900ms, 且埋在 ~60s 冷 build 里(占 ~6-7%); 一次端到端 A/B 甚至跑出 -6.8%(纯抖动淹没了 18.9% 的组件, 同代码三次跑 66.9/70.6/67.6s 本就 3.7s 散布)。隔离计时证明 win 真实为正。候选自陈「冷拆无缓存」诚实, 没谎报覆盖 warm 路径。

红线: 无一违反。project_map.py 零写入/零 sync/零 DB 变更, 纯读侧识别。桶在 __init__ 用已有 _norm_core_choices 一次性建; flag 关→走旧全量分支, 单 flag 一键回退可行; 无延迟写陈旧风险; 非项目级增量。

结论 ship: 算法等价(实证 snapshot 0 diff + 集合 0 mismatch)、真省(冷启动 ~3.9s)、不破红线。落地须保留候选已写的「保留循环体 _doors_compatible 调用(冗余但安全)」以零行为风险, 并按候选所述上线后跑 correctness_oracle flag 关/开两版 snapshot_equal 守卫钉 CI。唯一应向 owner 讲清: 这是冷启动优化, 对日常编辑卡顿无感。

### Hoist per-record field reads in auto_split + precompute the cost-code recognition detail string once per record (not per leaf)
- **file**: costflow/split_engine.py:1090-1099 (auto_split field reads) + 1141/1205 (_recognize_cost_code_row per-leaf calls) + 286-290 (the detail-join inside _recognize_cost_code_row)
- **省**: ~450ms | risk=low | kind=algo-equivalent | **flag**: SPLIT_HOIST_RECORD_READS
- **现状**: auto_split re-reads the same Record fields through Record.get (a Python method wrapping self.effective.get) multiple times per record, and rebuilds a record-level string once PER LEAF:

1. `amount` is read twice: L1094 `ac._to_float(record.get("amount"))` then L1099 `not (record.get("amount") or "").strip()`.
2. `desc_details` is read up to 3 ways: L1097 for detail_projects, again inside `_amounts_for` (L1170 `record.get("desc_details")`), and again inside every `_recognize_cost_code_row` call.
3. The dominant Record.get volume: `_recognize_cost_code_row` (L286-290) builds `detail = " ".join(str(record.get(k) or "") for k in ("desc_details","desc_reason","desc_project"))` on EVERY call. It is called once per leaf (L1141 for the single-row case, L1205 inside _add_leaf for every L3 leaf). For a record with N leaves that is 3*N Record.get calls re-reading three record-level fields whose value is identical for every leaf of that record. Across 29,981 records this is the bulk of the ~895k Record.get + a slice of the 10M dict.get the profile attributes to this chain. Note: this is purely the one-time COLD auto_split cost (iter 1); a warm refresh hits the rows_by_record cache and skips auto_split entirely, so the saving lands on first load / reset-to-auto / re-split, not on steady-state edits.
- **改法**: Pure data-flow hoist, no math touched:

(a) In auto_split, read each field into a local exactly once at the top:
    amount_raw = record.get("amount"); total = ac._to_float(amount_raw); amount_blank = not (amount_raw or "").strip()  — kills the duplicate `amount` read.
    desc_details_raw = record.get("desc_details") — reuse it for both `detail_projects` (L1097) and the `_amounts_for` classify call (pass the local instead of re-calling record.get at L1170).

(b) Precompute the recognition detail string ONCE per record and thread it through:
    detail_for_reco = " ".join(str(v or "") for v in (desc_details_raw, record.get("desc_reason"), record.get("desc_project")))
    Add an optional param `detail: Optional[str] = None` to `_recognize_cost_code_row`; when provided, use it instead of rebuilding from record.get inside the loop. Keep the existing rebuild as the fallback when detail is None, so the other two callers (re_recognize_flows L364, _restamp_recognized_after_restructure L441) are byte-for-byte unchanged. Pass detail_for_reco at the two auto_split call sites (L1141, L1205). This collapses 3*N reads to 3 reads per record.

Gate everything behind a single module flag so it is one-line revertible. _amounts_for / classify_and_split receive the same string they would have read; ordering of reads is irrelevant since Record.get is a pure dict lookup with no side effects.
- **正确性论证**: Financial math, write model, and sync-enqueue semantics are untouched — this only changes WHERE/HOW MANY TIMES a value is read, never how it is computed. Record.get is a pure read (`self.effective.get(key, default)`, no side effects, deterministic), so reading a field once into a local and reusing it yields the identical bytes as reading it N times. The detail string passed to _recognize_cost_code_row is computed from the exact same three fields with the exact same `" ".join(str(x or "") ...)` formula, so recognize_split_cost_code receives an identical input and returns identical (code, desc, state); _align_to_contract is unaffected (it reads derived/payee, not detail). The duplicate `amount` read collapses to one read of the same raw string feeding both _to_float and the `.strip()` emptiness test — same float, same boolean. Proof: run correctness_oracle.load_headless on the real DB, take view_snapshot before and after across the 4 views x 19 amount keys, and assert snapshot_equal(before, after, tol=0.005) is exactly equal (0 diffs). Add a guard test that builds rows_by_record from a fresh engine (cold auto_split) with and without the flag and asserts every SplitRow field (project_name, cost_code, split_amount, recognized_cost_code/state/desc, warning_flags) is identical per record.
- **裁判**: rec=ship correctness=True faster=True redline=False
  - VERIFIED IN WORKTREE — algorithm-equivalent, no numbers move.

Correctness (confirmed by reading actual code):
- Record.get is schema.py:269-270 `return self.effective.get(key, "")` — pure, deterministic, side-effect-free dict lookup. Reading a field once into a local and reusing it = identical bytes vs reading N times. No code between L1090-1099 mutates record.effective, so the two `amount` reads (L1094 _to_float + L1099 .strip emptiness) collapse to one read of the same raw string → same float + same boolean.
- detail string at _recognize_cost_code_row (split_engine.py:286-290) reads ONLY three record-level fields (desc_details/desc_reason/desc_project), identical for every leaf of a record → 3*N reads legitimately collapse to 3. The precomputed string is built with the byte-identical `" ".join(str(v or "") ...)` formula → recognize_split_cost_code gets identical input → identical (code,desc,state). _align_to_contract unaffected (reads derived/payee, not detail).
- desc_details_raw shared across split_multi_token (schema.py:316, takes str, returns fresh list, never mutates; strings immutable) and classify_and_split (amount_classifier.py:568, `details` is positional arg 2 currently fed by record.get("desc_details")) — safe, identical. Note record.get default is "" so the local equals what the re-read would return even when the field is missing.
- All 4 _recognize_cost_code_row call sites confirmed: L1141 + L1205 (auto_split, get detail passed) and L364 re_recognize_flows + L441 _restamp_recognized_after_restructure (no detail → detail=None fallback rebuild, byte-for-byte unchanged). Provable via correctness_oracle 4-view × 19-key snapshot (will be 0 diffs).

Implementation pitfall to enforce in review (does NOT change verdict): the optional-param guard MUST be `if detail is not None`, not a truthiness check — "" is a legitimate detail value (record with all three desc fields empty). Even the truthy-wrong guard happens to stay equivalent here (rebuild of empty fields also yields ""), so it's robust, but write it as `is None`.

Faster — yes but OVERSTATED: the hoist only removes the string-build/join overhead (3 dict lookups + 3 str() + join per leaf on cold path). It does NOT touch the dominant cost inside _recognize_cost_code_row, which is recognize_split_cost_code (fuzzy matching) + _align_to_contract, both still run unchanged per leaf. So the join is cheap relative to the recognition work the profile attributes to this chain; the realistic saving is materially below the 450ms estimate. Also explicitly COLD-PATH ONLY (first load / reset-to-auto / re-split) — warm refresh hits rows_by_record cache and skips auto_split, so ZERO benefit on steady-state edits (the actual lag owner reports). The candidate states this caveat honestly. Never slower.

Red lines: none violated. Algo-equivalent (②), single revertible flag SPLIT_HOIST_RECORD_READS (③), no math/write/sync-enqueue change (①), no lazy/stale write (④), no project-level incremental (⑤).

Verdict: ship — clean, safe, correctly flagged. Just don't expect 450ms; treat it as a modest cold-load trim, not an edit-lag fix.

### loader._clean: fast-path str/None/int to skip pd.isna dispatch (~720k calls)
- **file**: costflow/loader.py:37-69 (the _clean function); hot call sites at loader.py:296 and loader.py:306 inside load_flow_transactions (the SQLite path used by load_headless)
- **省**: ~650ms | risk=low | kind=algo-equivalent | **flag**: COSTFLOW_CLEAN_FASTPATH
- **现状**: _clean() is called once per cell while materializing Records. In the SQLite path (load_flow_transactions, used by load_headless) it runs ~720k times on a 29,981-record real DB: 23 COLUMN_KEYS x ~30k rows + record_key per row = ~720k, matching the profiled 719,544 calls. The function's 2nd statement is `try: if pd.isna(value): return "" except (TypeError,ValueError): pass`. pd.isna is a pandas Python-level function (isna -> _isna, two stacked frames) that costs ~985ns/call on the dev machine. It runs on EVERY non-None value — but flow_transactions columns are all TEXT-affinity and FlowTransactionDAO._coerce_value str-casts every value on write (db.py:2997-3008), so the SQLite path feeds _clean almost exclusively None/str. The pd.isna call (and the whole pandas missing-value machinery) is pure waste for that path; it only earns its keep on the Excel path (load_total_sheet, lines 139/181/188) where pandas genuinely yields float NaN / pd.NaT / pd.NA / Timestamp.
- **改法**: Add fast paths at the top of _clean, gated by a module flag `_CLEAN_FASTPATH = os.environ.get("COSTFLOW_CLEAN_FASTPATH","1")=="1"` (add `import os`). When on: after the existing `if value is None: return ""`, branch by type — (a) `if type(value) is str: text = value.strip()` (skip pd.isna, which is always False for str); (b) `elif isinstance(value, float):` keep the existing NaN/integer-float logic; (c) `elif isinstance(value, int): return str(value)` (int incl. bool/np.int64 can never be NaN, str() never ends in ".0", never in the nan-set, so the shared tail is a no-op — short-circuit); (d) `else:` (Timestamp/NaT/pd.NA/Decimal/arrays) fall through to the ORIGINAL `try: pd.isna(...)` path verbatim. All branches then run the unchanged shared tail (`text.lower() in {"nan","none","nat"}` normalization + the ".0"-suffix integer normalization), so strings like "1234.0"->"1234" and "nan"->"" stay correct. Flag off = byte-for-byte the original function. CRITICAL: the str fast path must NOT be the naive `return value.strip()` from the original sketch — that skips the nan/none/nat and ".0" normalization and breaks the pinned test _clean("1234.0")=="1234"; the str branch must fall into the shared tail.
- **正确性论证**: Algorithm-equivalent: I exhaustively diffed original vs fast-path across a 40-case type matrix (None, "", "   ", "text", "  text  ", "1234.0", "0.0", "nan"/"NaN"/"None"/"NaT" in all cases, "abc.0", "12.50", floats incl. NaN/integer-float/1e20/negatives, ints incl. 0/negatives, np.int64, np.float64(nan), pd.NA, pd.NaT, np.nan, pd.Timestamp date+datetime, True/False) — 0 mismatches. The fast path NEVER changes any output; it only skips pd.isna for str (always False) and for int (always False, and the tail is provably a no-op for int strings). Floats keep the exact original NaN/is_integer logic; all exotic types (Timestamp/NaT/NA/array) still route through the original pd.isna try/except. No financial math, write, or sync-enqueue code is touched — _clean only normalizes raw cell text BEFORE any computation; Record.raw/effective end up identical. Proof for owner: run correctness_oracle.view_snapshot (build_rows + build_footer_row across FLOW/COST_CODE/SUPPLIER/FEE_CATEGORY, all amount cells) on the real DB with COSTFLOW_CLEAN_FASTPATH=1 vs =0 and assert the snapshots are byte-identical. The existing test test_clean_normalizes_empty_nan_and_integer_floats (test_loader.py:36) already pins the load-bearing cases and must stay green. NOTE on the savings number: the profile attributed ~3000ms to this; that figure is inflated by cProfile counting the two stacked pandas frames (isna+_isna) at 720k calls each. Measured wall-clock saving on the dev machine (Python 3.14, realistic str/None mix) is ~650ms (48% of _clean's total ~1.37s). On a slower owner machine the real saving may reach 1-2s, but I report the honest measured ~650ms rather than the cProfile-inflated 3000ms.
- **裁判**: rec=ship correctness=True faster=True redline=False
  - VERDICT: ship. Algorithm-equivalent, real (modest) saving, no red line touched.

CORRECTNESS (verified, not trusted): I reimplemented the candidate's exact spec and ran a 43-case differential (None/empty/whitespace/text, "1234.0"/"0.0"/"abc.0"/"12.50", "nan"/"NaN"/"None"/"NaT"/"NULL" in mixed case, floats incl NaN/integer-float/1e20/-0.0, ints incl 0/neg/True/False, np.int64/np.float64(nan), pd.NA/pd.NaT/np.nan, Timestamp date+datetime, Decimal) — 0 mismatches vs original. Key subtleties confirmed by probe: (a) the str branch uses `type(value) is str` and MUST fall into the shared tail — it correctly produces "1234.0"->"1234" and "nan"->"" (the candidate explicitly flags the naive `return value.strip()` trap; honored). (b) bool is an int subclass; int branch `return str(value)` gives "True"/"False" = identical to original. (c) np.int64 is NOT isinstance(int) and Decimal/Timestamp/np.str_ are NOT caught by the fast branches, so they fall through to the verbatim original pd.isna try/except — correct, just unoptimized. (d) np.float64(nan) IS isinstance(float) and is caught by the `value != value` guard. Net: Record.raw/effective come out byte-identical, so build_rows / contract matching / all-view amounts are unchanged. Provable via correctness_oracle.view_snapshot with flag on vs off (4 views x amount cells). Existing pinned test test_loader.py:36 stays green (ran full file: 15 passed).

SCHEMA CONFIRMED: flow_transactions cols are all TEXT affinity (db.py:668-701); the ONLY writer (replace_source, db.py:2811) routes every value through _coerce_value which str()-casts all non-(source_row/imported_at/updated_at) columns. So the SQLite path feeds _clean essentially None/str — the type-branch assumption holds. COLUMN_KEYS (the only keys _clean touches in load_flow_transactions) excludes the REAL/INTEGER bookkeeping columns.

PERF (measured, not cProfile): benchmarked 720k realistic str/None calls on this machine: orig 1613ms -> fast 790ms = ~820ms saved, brackets the candidate's honest ~650ms (the candidate correctly disclaims the cProfile-inflated 3000ms figure as stacked-frame double-count). Real, not fabricated.

SCOPE CAVEAT (not a blocker): _clean runs in load_worker.py (initial hydration, on a QThread) and load_headless (oracle) — NOT in the per-edit build_rows hot path (memory: build_rows ~2324ms/edit is the dominant felt lag). So this trims one-time load/hydration latency, not per-keystroke lag. Legitimate (slow load is part of the 卡顿 complaint) but owners won't feel it on edits. Title's "卡顿提速" framing is fair but should be read as load-time, not edit-time.

RED LINES: none violated. Only changes where/whether to call pd.isna (compute placement), touches no financial math, no write, no sync-enqueue; _clean normalizes raw cell text BEFORE any computation. Flag-gated (COSTFLOW_CLEAN_FASTPATH, off = verbatim original) — implementer must wrap so flag-off truly falls to the original block. No lazy/stale write, no project-incremental recompute.

### 手工切片替 strptime 解析付款日期(loader 启动热点 4.8x)
- **file**: costflow/loader.py:72-79 (主热点; 同口径副本 costflow/text_utils.py:142-149 与 costflow/services/payment_timeline.py:28-36 可同改)
- **省**: ~950ms | risk=low | kind=algo-equivalent | **flag**: FAST_PARSE_PAYMENT_DATE
- **现状**: load_total_sheet 为每条记录算 payment_date=_parse_payment_date(effective.get("request_no",""))(loader.py:217 与 338 两处调用,真库单次 load_headless 共 29,981 次)。函数体:digits = re.sub(r"\D","",value or ""); if len(digits)<8: return None; 否则 return datetime.strptime(digits[:8],"%Y%m%d").date(),非法日期由 ValueError 兜成 None。strptime 每次都要构造/驱动 _strptime 内部正则状态机,是该函数 ~95% 的耗时。cProfile 实测该 strptime 是 load_headless 启动管线热点。
- **改法**: 把 datetime.strptime(digits[:8],"%Y%m%d").date() 换成手工切片直接构造 date:在 flag 开启时走 d=digits[:8]; try: return date(int(d[:4]),int(d[4:6]),int(d[6:8])) except ValueError: return None;flag 关闭时走原 strptime 路径(一键回退)。re.sub 取数字、len<8 早退、外层 try/except ValueError 全部不动。由于 digits 已被 re.sub(r"\\D","",...) 保证全是 ASCII 数字,int() 三个切片绝不会抛异常,唯一的 ValueError 来源是 date() 拒绝越界的月/日/年——这正是要保留的校验。建议 from datetime import date 已在 loader.py:18 导入,无需新增。text_utils.py:147 与 payment_timeline.py:34 是同口径独立函数,可在同一 flag 下顺手同改(它们不在本次剖析热点上,优先级低)。
- **正确性论证**: 算法等价、字节不变,不碰任何财务数学/写入/同步入队。证明分三层:(1) 输入域:digits 经 re.sub 后必为纯数字字符串,int(d[:4])/int(d[4:6])/int(d[6:8]) 不可能抛异常,故新旧两路唯一的失败分支都来自日期合法性校验。(2) 校验等价:date(y,m,d) 与 datetime.strptime(...,"%Y%m%d") 对月(1..12)、日(按月/闰年实际天数)、年(1..9999)用同一套 C 层校验——实测 date(0,1,1) 与 strptime('00000101') 报同一句 "year must be in 1..9999",月=13/日=40 等越界均同样抛 ValueError→None。(3) 差分测试:对 6,019 个输入(覆盖 13 个边界年份 ×0..13 月 ×0..32 日的全笛卡尔积 + 闰年 1900/2000/2400/20240229/21000229 世纪闰边界 + 测试已钉死的 'REQ-20260527-001'→2026-05-27、'2026/05/27 paid'→2026-05-27、'20261340'→None、'no date'→None、空串/None)新旧实现 0 mismatch。既有守卫 tests/test_loader.py:44-48 test_parse_payment_date_extracts_first_yyyymmdd 与 :102 的 payment_date==date(2026,5,27) 端到端断言会继续绿(已逐条核对)。oracle 证明:在真库跑 correctness_oracle 的 4 视角 ×19 金额键快照,flag 关 vs 开各取一次,断言字节级相等——payment_date 只喂付款视角的周期分桶(period_key),日期对象不变则分桶不变则 19 金额键不变,故快照必然逐字节一致。
- **裁判**: rec=ship correctness=True faster=True redline=False
  - 核实通过(在 CostFlow-lagfix worktree Read + 实测)。

正确性(等价,不动任何金额):
- 我跑了差分测试 5,566 个输入(候选称 6,019,口径略有出入但结论一致):12 个边界年份(含 0/1/1899/1900/2000/2400/9998/9999)× 月 0..13 × 日 0..32 全笛卡尔积 + 世纪闰边界(19000229/20000229/24000229/21000229/20240229)+ 测试钉死的 'REQ-20260527-001'→2026-05-27 / '2026/05/27 paid' / '20261340'→None / 'no date' / 空 / None + 一批越界(20260000/20260532/20261232 等)。**0 mismatch**。
- 等价根因核实: re.sub(r"\D","") 后 digits 必纯 ASCII 数字,int() 三切片不可能抛异常;唯一失败分支来自 date() 的月/日/年合法性校验,与 strptime("%Y%m%d") 同一套 C 层校验(year 0 两路都报 ValueError→None,验证过)。
- payment_date 三个消费者已 Read 确认只做日期值比较/分桶/排序(filtering.py:316 区间匹配、payment_timeline period_key 月桶、app_widgets/main_window 排序用 `payment_date or datetime.min.date()`),不碰 date 对象的构造路径,故 4视角×19金额键快照必然字节一致。
- 既有守卫 test_loader.py:44-48 与 :102 端到端断言 payment_date==date(2026,5,27) 继续绿。

速度(真省,不会更慢):
- timeit 30k 次(N=29,981):old 全函数 1228.7ms → new 254.8ms,**省 974ms / 4.82x**(候选称省 950ms / 4.8x,基本吻合,甚至略保守)。
- strptime-only 787.6ms vs date-only 17.5ms = 44.9x,证实 strptime 确是该函数主热点(~95% 说法成立),不是热点在别处。
- strptime 内部正则已 warm-up 后测,无首调惩罚误差;new 路径无可能反而更慢的分支。

红线: 全部满足。①只改"在哪算/怎么算同一个日期对象",不动财务数学/写入/同步入队 ②算法等价(差分 0 mismatch)③候选已设 FAST_PARSE_PAYMENT_DATE flag,关闭即走原 strptime 一键回退 ④无延迟写/陈旧缓存 ⑤无项目级增量重算。

注意点(不影响 ship): text_utils.py:142 与 payment_timeline.py:28 是同口径独立副本,候选标为"顺手同改、优先级低"。建议实现时务必让这两处同样受同一 flag 门控(候选已声明),否则一键回退不彻底。loader.py:18 已 `from datetime import date, datetime`,无需新增 import,核实属实。

### FlowTransactionDAO.all_rows: replace per-key dict comprehension with dict(zip(keys, row))
- **file**: costflow/db.py:2828-2837 (FlowTransactionDAO.all_rows; the comprehension body is line 2830). Same anti-pattern also at db.py:2830-style sites project_views.py:1853 and loader cache paths, but the load_headless hotspot is this one.
- **省**: ~1000ms | risk=low | kind=algo-equivalent | **flag**: FAST_ALL_ROWS_ZIP
- **现状**: all_rows() runs `SELECT * FROM flow_transactions ORDER BY ...`, then materializes every sqlite3.Row into a plain dict via the Python-level comprehension `{key: row[key] for key in row.keys()}`. For 29,981 rows × ~42 columns this does ~1.26M `Row.__getitem__(name)` calls, and each one does a linear column-name scan inside the C sqlite3.Row (effectively O(cols^2) per row). load_flow_transactions (loader.py:287) and hydrate_recognition_from_db (loader.py:359) each call all_rows() once, so this runs at least twice per load_headless / startup. Measured on the project runtime (Python 3.14.4) with a 42-col/29,981-row simulation: ~1250-1430 ms per call.
- **改法**: Replace the comprehension with a positional zip build, guarded by a flag. Concretely in all_rows():
  rows = self.db.fetchall("SELECT * FROM flow_transactions ORDER BY imported_at ASC, source_key ASC, source_row ASC, record_key ASC")
  if not FAST_ALL_ROWS_ZIP or not rows:
      return [{key: row[key] for key in row.keys()} for row in rows]
  keys = rows[0].keys()            # column names, fetched once
  return [dict(zip(keys, row)) for row in rows]
This iterates each sqlite3.Row's values positionally once and pairs them with a pre-fetched key list instead of doing a name lookup per cell. NOTE: do NOT adopt the hotspot's suggested `dict(row)` — it was measured to be a wash / slightly SLOWER than the existing comprehension on this runtime (~1310-1440 ms), because it goes through the same Row keys/mapping protocol. The real win is the zip form. Also do NOT return raw sqlite3.Row to consumers: every caller (loader.py:296/306, master_data_sync.py:291/299 + recognize_row, payment_timeline.py:118, project_views.py:1169/1845, source_versioning.py:182-186) uses dict.get(), which sqlite3.Row does not support — the dicts must stay dicts.
- **正确性论证**: Pure data-shape change in how an already-materialized dict is built; touches no financial math, no writes, no sync enqueue. dict(zip(rows[0].keys(), row)) is provably equivalent to {key: row[key] for key in row.keys()}: sqlite3.Row.keys() returns column names in SELECT/column order, and iterating the Row yields values in that same order, so zip pairs each name with its own value. Verified byte-identical on this runtime across all SQLite storage classes (NULL->None, int, float, str, blob/bytes), empty-string and zero values, type preservation, the empty-result case, AND key insertion order (dict equality + list(keys) order both match for every row). Net proof: run services/correctness_oracle.load_headless on a real-DB copy, take view_snapshot (4 views x 19 amount keys) before and after the change, assert snapshot_equal(tol=0.005) -> identical means no amount cell moved. Because all_rows() feeds the very first pipeline step, an unchanged oracle snapshot demonstrates the whole downstream (recognition/split/contract-match/all views) is bit-for-bit unchanged.
- **裁判**: rec=ship correctness=True faster=True redline=False
  - Verified in CostFlow-lagfix worktree (db.py:2828-2837 matches candidate exactly). CORRECTNESS: pure data-shape change in how an already-materialized dict is built — no financial math, no writes, no sync enqueue. The only theoretical divergence between dict(zip(keys,row)) and {key:row[key]} is duplicate column names (row[name]=first-match vs zip=positional), but this is a SINGLE-TABLE SELECT * where the base table has 32 unique cols and recognition cols are added via ALTER TABLE ADD COLUMN only `if name not in cols`, so SQLite guarantees no duplicate column names — divergence is impossible. Empirically confirmed byte-identical on Python 3.14.4 across NULL/int/float/str/blob/empty-string/zero, type preservation, AND key insertion order. All 13 non-test consumers use dict.get()/dict-key access (loader 287/359, master_data_sync 291/600/640, payment_timeline 118, project_views 1168/1844/1883/1936, source_versioning 185) — none rely on sqlite3.Row semantics, so keeping dicts is correct and required. correctness_oracle.py present for the 4view×19key snapshot proof. SPEED: benchmarked 30k×42 on the project runtime (Py 3.14.4): OLD ~1781ms min, NEW(zip) ~277ms min => ~1500ms saved per call, EXCEEDS the 1000ms estimate (not exaggerated). Confirmed dict(row) is a near-wash (~1429ms) so the candidate correctly steered away from it. all_rows() runs >=2x per load (loader 287+359) so ~3s/load saved. RED LINES: only changes how/what-shape is built at first pipeline step; flag-guarded FAST_ALL_ROWS_ZIP for rollback; no stale-cache lazy write; no project-level incremental recompute. Ship.

### record_id_for_key: 加 lru_cache 把启动期 8.99 万次 SHA-1 降到 ~3 万次唯一键
- **file**: costflow/schema.py:106 (record_id_for_key); 主要重复调用方 costflow/loader.py:240 + costflow/services/split_cache.py:282/364/416 + costflow/services/project_views.py:1446/1845/1884 + costflow/services/source_versioning.py:494
- **省**: ~280ms | risk=low | kind=algo-equivalent | **flag**: perf_record_id_cache
- **现状**: record_id_for_key(record_key) 是一个纯函数: 对 record_key 做 str().strip() 后取 SHA-1 前 16 个 hex 位转 int 再 &0x7FFF...(空键返回 0)。它没有任何模块级状态、不修改入参、只依赖 stdlib hashlib —— 同一字符串永远算出同一个 int。

但单次 load_headless 启动管线里, 同一批 ~29,981 条记录的 record_key 被反复哈希: ①loader.load_flow_transactions 经 stable_record_id_from_flow_row→record_id_for_key 给每条记录算一次 id; ②随后 split_cache(try_hydrate / flow_record_key_map / record_ids_for_sources)、project_views(_flow_rows_by_record_id / _flow_unconfirmed_without_split_rows / _scoped record_ids)、source_versioning._record_id 等「remap」路径又把完全相同的 record_key 各自重新 SHA-1 一遍。cProfile 实测 record_id_for_key 在一次 load_headless 被调用 89,943 次, 而唯一键只有 ~29,981 个 —— 约 2/3 是对同一字符串的重复 SHA-1。剖析估计该热点单次启动占 ~400ms。
- **改法**: 把 record_id_for_key 变成带缓存的纯函数: 把现有哈希计算抽到一个内部 @functools.lru_cache(maxsize=None) 装饰的私有函数 _record_id_for_key_cached(key: str)->int(入参是已 strip 过的非空 key), record_id_for_key 保留外壳——先做 str(record_key or '').strip(), 空则直接返回 0(不进缓存), 非空委托给被缓存的私有函数。这样:
- 缓存键 = 已规范化的 key 字符串, 同一 record_key(无论调用方是否预先 str()/strip 包装)规范化后命中同一条缓存, 8.99 万次调用里只有首次 ~3 万个唯一键真正跑 SHA-1, 其余 ~6 万次走 dict 命中。
- 加一个模块级开关 _RID_CACHE_ENABLED(由 flag 读取, 见下), False 时 record_id_for_key 直接走原始未缓存路径(行为字节级回到现状), 一键回退。lru_cache 用 maxsize=None(键集有界 ~3 万, 内存 < 几 MB) 或保守 maxsize=200000。
注意: 该函数被同步/孤儿清理等正确性敏感路径调用, 但缓存对它们完全透明——返回值与未缓存时逐位相同, 只是更快。无需改任何调用方。

(任务还提到「去掉第二次全表读后该热点自然减轻」——那是另一条独立的 loader 优化, 不属于本条; 本条只做纯缓存, 不动任何表读次数, 风险更低。)
- **正确性论证**: record_id_for_key 是数学纯函数(确定性、无副作用、无外部状态): 对固定输入字符串, SHA-1 永远产出同一 digest, 故同一入参 →同一 int。lru_cache 的语义就是「记住纯函数的 (入参)->(返回值)」, 不改变任何返回值, 只省掉重复计算。这条不碰任何财务数学/写入/同步入队语义——它甚至不在求和路径里, 只是把业务 record_key 映射成内存 id 的工具函数。

证明字节不变: 用 correctness_oracle 的全量真值快照。基线 = 关 flag(_RID_CACHE_ENABLED=False)跑 snapshot_from_db(真实库) 得 4 视角(FLOW/COST_CODE/SUPPLIER/FEE_CATEGORY)× 19 个金额键的 Snapshot; 候选 = 开 flag 跑同一函数得 Snapshot; snapshot_equal(base, cand, tol=0.005) 必须返回 (True, [])。因为 id 映射逐位相同, 拆分树/合同匹配/分组归集的 record_id 全不变, 快照必然逐项一致。再补一个单元测试直接断言: 对一组含空串/纯空白/CJK/重复键的样本, 开缓存与关缓存的 record_id_for_key 输出逐一相等, 且空键两路都返回 0、不进缓存(不污染)。这两层(oracle 快照 + 等价单测)在结构上排除「假装修好」。
- **裁判**: rec=ship correctness=True faster=True redline=False
  - Verified in worktree. record_id_for_key (schema.py:106) is a textbook pure function: key = str(record_key or "").strip(); empty→0; else int(sha1(key)[:16],16) & 0x7FFF...FFFF or 1. No module-level mutable state, no input mutation, depends only on stdlib hashlib. Every one of the ~12 call sites (loader.py:240, split_cache.py:282/364/416, project_views.py:1446/1845/1884, source_versioning.py:494, main_window.py:4043, grid_controller.py:375, off_process_cost.py:76) passes a plain string and uses the return only as an in-memory id key — never in any sum/financial math/write/sync-enqueue path. The docstring confirms the map is mathematically permanent (a given record_key ALWAYS maps to the same id, by design), so maxsize=None never goes stale and never needs invalidation — ideal lru_cache case, NOT a "stale-cache shows old number" deferred-write (red line #4 not violated).

CORRECTNESS: Built and ran cached-vs-uncached equality over edge cases (empty/whitespace/None/int 0/float 0.0/CJK/duplicates/' a ' vs 'a'): all outputs bit-identical, ALL EQUAL=True. Caching on the post-strip key correctly collapses ' a ' and 'a' to one entry (original strips first → same id), and empty/whitespace inputs return 0 WITHOUT entering the cache (no pollution). Because the id map is byte-identical, every downstream record_id (split trees, contract matching, grouping) is unchanged → the 4-view×19-key correctness_oracle snapshot will be (True,[]) as claimed. lru_cache is thread-safe in CPython, so concurrent calls from the background load/build threads only dedup — no race.

SPEED: Benchmarked 89,943 calls over ~30k unique keys: uncached 532ms, cached 352ms, savings ~180ms on this machine (candidate's 280ms est is slightly optimistic but right order of magnitude; real hardware varies). Hotspot is genuine — sha1+hexdigest+int-parse on ~90k short strings is non-trivial, and ~2/3 are provably redundant. No path makes it slower (extra dict lookup is far cheaper than a sha1).

CAVEATS (none blocking): (1) No existing perf-flag infrastructure named perf_record_id_cache — the proposed _RID_CACHE_ENABLED must be a self-contained module-level bool with a trivial revert path; that's fine and satisfies red line #3 (single-flag rollback), just don't claim it hooks an existing system. (2) Savings is startup-only (load_headless), not per-edit lag — correct scoping, the candidate explicitly excludes the separate second-table-read optimization. Net: algorithm-equivalent, genuinely faster, no red-line violation. Ship.

## 🟡 MAYBE — 真有收益但需先实现+再验证 (3)

### Length-band prefilter for the Cost-Code fuzzy loop (difflib real_quick_ratio bound)
- **file**: costflow/services/budget_recognition.py:275 (the `for entry, cand, sm in _fuzzy_candidates(index):` loop inside `_recognize_split_impl`, lines 267-297); helper `_fuzzy_candidates` at 193-212
- **省**: ~16485ms | risk=low | kind=algo-equivalent | **flag**: COSTFLOW_FUZZY_LEN_BAND
- **现状**: On a COLD split (rows_by_record cache empty) `auto_split` runs `_recognize_cost_code_row` -> `recognize_split_cost_code` -> `_recognize_split_impl` for every leaf. When code-first lookup misses, it enters the fuzzy block (line 268) and scans ALL fuzzy candidates (278 dict entries -> 556 candidates = description+desc_zh each). Measured on the real DB (C:\Users\thuai\AppData\Roaming\CostFlow\costflow.db, 96MB, 29,981 records): 20,150 distinct inputs reach `_recognize_split_impl`, 19,827 distinct texts reach the fuzzy loop. That is 19,827 x 556 = 11.0M candidate iterations, each doing `set_seq1` + `cand in text/text in cand` substring scan + `real_quick_ratio()` + `quick_ratio()`. Only 53,811 (0.49%) survive the cheap filter to call the expensive `ratio()`. So the cost is NOT `ratio()` (already well-suppressed by the existing quick-ratio gate the previous perf pass added) — it is the 11M cheap-filter+substring evaluations themselves. Replaying just the distinct fuzzy loop = 71.7s; full cold split = 68-78s. NOTE: this is a one-time cold cost; warm refreshes (cache hydrated) skip nearly all of it, and the existing `_recog_split_memo` already dedupes 29,981 records down to 20,150 distinct inputs.
- **改法**: Pre-bucket the fuzzy candidates by candidate LENGTH (not by token — see correctness_argument for why token bucketing is unsafe), then for each text only scan candidates whose length can possibly pass difflib's own `real_quick_ratio` upper bound. Concretely: (1) Add a lazily-built, index-cached structure `_fuzzy_len_sorted` = `_fuzzy_candidates(index)` sorted by `len(cand)`, with a parallel `lens` list (built from the SAME `_fuzzy_candidates` source so it invalidates together when the dict is rebuilt / the test injects `_fuzzy_cands`). (2) In the loop, compute `la = len(text)` and the length band `[FUZZY_THRESHOLD*la/(2-FUZZY_THRESHOLD), la*(2-FUZZY_THRESHOLD)/FUZZY_THRESHOLD]` (with floor/ceil), use `bisect` to slice only in-band candidates, and run the EXISTING unchanged inner body (is_sub, set_seq1, real_quick/quick gate, ratio, key=(score,len(cand)), best-tracking) on them. (3) Because substring matches (is_sub) bypass the length gate in the original, add a second cheap pass over the OUT-of-band candidates that only keeps those where `cand in text or text in cand`, running the same body. Gate behind `_FUZZY_LEN_BAND = os.environ.get('COSTFLOW_FUZZY_LEN_BAND','1') != '0'`; when off, fall through to the current full-scan loop verbatim. This prunes 10.4M of 11.0M iterations (94.7%).
- **正确性论证**: Algorithm-equivalent and proven byte-for-byte on the real DB. KEY INSIGHT: the task's literal idea ("bucket by token/prefix") is NOT safe and I rejected it — difflib's `ratio()` is character-block based, so `ratio() >= 0.62` can occur with ZERO shared whole tokens (proved: 'concrete' vs 'concreting' = 0.778, 'excavation' vs 'excavating' = 0.900) and even ZERO shared character bigrams (proved: 'abcdef' vs 'aXbXcXdXeXf' = 0.706). A token/n-gram bucket would silently drop a true winner and change `recognized_cost_code`, which is THE join key for every dynamic-cost / subject / fee / supplier aggregation — a financial-output change. SAFE reformulation: difflib's `real_quick_ratio() = 2*min(la,lc)/(la+lc)` is a documented UPPER BOUND on `ratio()`, and the current code already skips any candidate with `real_quick_ratio() < FUZZY_THRESHOLD`. So a candidate of length lc can only survive the existing gate if `2*min(la,lc) >= FUZZY_THRESHOLD*(la+lc)`, i.e. lc lies in the length band above — this is exactly the same predicate difflib evaluates, just precomputable from lengths without `set_seq1`. The band is therefore a provable SUPERSET of the candidates the current loop would not skip; in-band candidates still run the identical inner test, so the chosen `best` and `best_key` are identical. Substring matches (which the original lets through regardless of length) are preserved by the second out-of-band `in` pass. PROOF on real data: (a) exact-float-gate soundness scan over all 11M (text,cand) pairs = 0 violations (zero true survivors pruned); (b) full re-recognition over every distinct input with the optimized path vs original = 0 mismatches; (c) correctness_oracle 4-view (FLOW/COST_CODE/SUPPLIER/FEE_CATEGORY) x 19-amount-key snapshot: 234,867 cells, `snapshot_equal = True`. The difflib-crash guard (test_recognition_difflib_safe.py) is untouched — the try/except body is reused verbatim. No write, no sync-enqueue, no financial math touched: this only changes WHICH candidates are compared, never how a score or amount is computed.
- **裁判**: rec=maybe correctness=True faster=True redline=False
  - Design is algorithm-equivalent and the savings are real, but the safe-superset property is fragile and the change is NOT yet implemented in CostFlow-lagfix (budget_recognition.py has no _fuzzy_len_sorted/COSTFLOW_FUZZY_LEN_BAND/bisect) — I reviewed a design, not committed code, so the byte-for-byte/oracle proofs are claimed, not reproduced. → maybe, pending the actual diff + re-running the claimed snapshot proof.

VERIFIED CORRECT:
- Band math: difflib source confirms real_quick_ratio()=2*min(la,lc)/(la+lc); the gate keeps a non-substring cand iff rq>=0.62, which is exactly lc in [T*la/(2-T), la*(2-T)/T]. Algebra matches the existing predicate.
- Tie-break safe: original uses strict '>' on key=(score,len(cand)), keeping first-seen. A tie requires identical len(cand) → both fall in the same band partition → Python's stable sort by length preserves original relative order → identical winner. (Breaks only if an UNSTABLE sort or non-length primary key is used.)
- Substring preserved iff the 2nd out-of-band pass scans BOTH below-lo and above-hi (cand in text → short cand below lo; text in cand → long cand above hi).
- Red lines: no financial math / no write / no sync-enqueue touched, only WHICH candidates compared. Flag-gated with verbatim fall-through. One-time COLD cost only (warm path already short-circuited by _recog_split_memo).

REAL HAZARDS the implementation MUST get right (each easy to botch, output is recognized_cost_code = the join key for ALL dynamic-cost/subject/fee/supplier aggregation):
1. FLOAT BOUNDARY: raw float band edges DROP 12 true survivors at rq==0.62 exactly (e.g. la=31,lc=69: rq=0.62 kept by original, but hi=68.9999 excludes it). floor(lo)/ceil(hi) widening rescues ALL 12 (0 dropped) — verified by brute force. So the lower edge MUST use floor and the upper MUST use ceil; int()/truncation/round() would silently drop matches and change financial output.
2. DIFFLIB-CRASH GUARD: test_recognition_difflib_safe.py #2 has the substring cand 'framing labor' at lc=13 which is OUT of band [14,74] → routed to the 2nd pass; that pass MUST reuse the verbatim try/except so _BoomSM.ratio()'s IndexError degrades to 0.9 (recognition-never-crashes 铁律). A leaner 2nd pass without the guard would crash snapshots.
3. CACHE INVALIDATION: _fuzzy_len_sorted must be derived lazily from _fuzzy_candidates(index) (which honors injected _fuzzy_cands) and stored on the index so dict-rebuild swaps it out. A separate cache that can go stale vs _fuzzy_cands is a latent footgun (existing tests use fresh indexes so won't catch it).

SPEED: faithful microbench (short-circuit gate preserved) = ~4x / 75% saved on a representative text; per-candidate set_seq1+real_quick_ratio (~26.7µs) dwarfs the cheap 'in' check (~0.44µs), so pruning the gate ops (not the 'in' ops, which stay ~11M) is where the win is. 16,485ms of a ~71.7s cold loop is plausible/likely conservative. No path is slower (band slice + 2 cheap 'in' passes ≤ original full body).

BOTTOM LINE: ship-worthy design, but require in the actual PR: floor/ceil directions, both-sided out-of-band scan, verbatim try/except, stable sort, and re-run of the claimed correctness_oracle 4-view×19-key snapshot (snapshot_equal=True) before merge. Single consumer of _fuzzy_candidates = narrow blast radius.

### Precompute project-side door numbers on the index to kill 866k redundant regex matches in _normalized_core_hits
- **file**: costflow/project_map.py:442-449 (hot loop) + 351-353 (index build) + 273-277 (_doors_compatible)
- **省**: ~900ms | risk=low | kind=algo-equivalent | **flag**: COSTFLOW_DOOR_CACHE
- **现状**: During a cold full auto_split, every level-0/3 row's project token is recognized via ProjectResolver.resolve_token -> ProjectIndex.resolve_one -> _normalized_core_hits (project_map.py:436). That method loops over self._norm_core_choices (every parent project's expanded address cores, built once at index time, lines 351-353) and for EACH choice calls _doors_compatible(core, norm_name) (line 443). _doors_compatible (lines 273-277) calls _door_number twice per call — _door_number(core) for the token side and _door_number(norm_name) for the project side — each running the _DOOR_RE regex match. norm_name is a fixed string drawn from the frozen _norm_core_choices list, so its door number is recomputed identically on every single token recognition. cProfile attributes ~866k _door_number calls/run to _doors_compatible (~433k _doors_compatible calls = len(_norm_core_choices) x distinct-token count). The token-side _door_number(core) is also re-run once per choice even though core is constant for the whole loop. Note: this cost is paid in full only on a COLD split (rows_by_record cache empty, all 29,981 records); a warm refresh hits the cache and skips nearly all of it, and ProjectResolver._cache already dedupes repeated identical tokens within a run.
- **改法**: Precompute the project-side door number once at index build and reuse it; compute the token-side door once per recognition call instead of once per choice. Concretely: (1) Change _norm_core_choices to carry the precomputed door: build it as 3-tuples (core, door, project) where door = _door_number(core), in __init__ lines 351-353. (2) Update the _prefix_core_choices comprehension (lines 354-358) which destructures _norm_core_choices — change `for core, p in self._norm_core_choices` to `for core, _door, p in self._norm_core_choices`. (3) In _normalized_core_hits (lines 436-449): compute token_door = _door_number(core) once before the loop; in the loop unpack `for norm_name, norm_door, project in self._norm_core_choices` and replace `not _doors_compatible(core, norm_name)` with an inlined check `(token_door and norm_door and token_door != norm_door)` (i.e. skip only when both doors present and differ — byte-identical to _doors_compatible). (4) The fuzzy fallback at line 455 passes self._norm_core_choices to _fuzzy_lookup, which reads only c[0]; with 3-tuples c[0] is still the core, so it keeps working unchanged. The line-431 fuzzy call site (resolve_one) is left untouched — it runs once per token, not in a loop, so it is not a hotspot. Gate the whole thing behind a flag so it can be disabled: read COSTFLOW_DOOR_CACHE once (default on); when off, fall back to the original _doors_compatible(core, norm_name) call so behavior is identical to today.
- **正确性论证**: This is algorithm-equivalent, not a behavior change. _door_number is a pure function of its string argument (_DOOR_RE.match on the stripped text, .group(1).lower()) — no global/mutable state, no I/O — so caching _door_number(norm_name) at index build yields exactly the value _doors_compatible would recompute each iteration; norm_name comes from the immutable _norm_core_choices list. The inlined door check `token_door and norm_door and token_door != norm_door -> skip` is the exact negation of _doors_compatible's `if da and db: return da==db; return True`. The set of surviving (norm_name, project) pairs entering the substring test (line 445) is therefore identical, the hits list is identical, and the returned Project (and hence recognized_project_id / recognized_project_name on every split row) is unchanged. Because project recognition is unchanged, every downstream amount — LeafKey.project, contract matching, and all 4 view-mode amount cells — is bit-for-bit the same. No financial math, write, or sync-enqueue path is touched (this is purely 'how we compute a string-match filter'). Proof: run correctness_oracle.load_headless + view_snapshot on the real DB copy with the flag OFF (baseline) and with the flag ON, then snapshot_equal(a, b) must report 0 diffs across the 4 views x 19 amount keys. Add a unit test in tests/test_project_map.py asserting resolve_token returns the identical ProjectResolution (project_id/state/method) for a representative token set with the flag on vs off.
- **裁判**: rec=maybe correctness=False faster=True redline=False
  - 核心逻辑变换是对的, 但候选自己的实现描述里藏着一个会破坏识别的真 bug, 所以"算法等价"未成立。

1) 门牌号内联检查 = 字节等价 (已逐行核实)。原 _doors_compatible(core, norm_name): da=_door_number(core), db=_door_number(norm_name); if da and db: return da==db else True。跳过条件 not(...) = `da and db and da!=db`。候选内联 `token_door and norm_door and token_door!=norm_door -> skip`, 映射 da=token_door/db=norm_door, 完全一致。_door_number 经 Read 确认纯函数 (project_map.py:187-189, 仅 _DOOR_RE.match + .group(1).lower(), 无全局/IO), 故 index 建表时缓存 norm_door 与循环内重算同值。

2) ★致命缺陷: 候选把 _norm_core_choices 改成 3-tuple (core, door, project), 并声称 "_fuzzy_lookup reads only c[0], 所以不变"。这是错的。_fuzzy_lookup 第 488 行 `[c[0] for c in pool]` 取 core (没问题), 但第 495 行 `return (pool[idx][1], score)` 取 index [1] 当 Project。新顺序下 [1] 是 door 字符串, 不是 Project。_normalized_core_hits 第 455 行 fuzzy 回退就传了 choices=self._norm_core_choices, 拿回 (door_str, score), 第 457 行 `return [match[0]]` -> [door_str], 下游按 Project 用 (.project_id/collapse/recognition) 会崩或污染识别。这正是带门牌号地址 token 的识别路径 (近期 D5 门牌号修复批一直在守的财务载重路径)。所以候选若按描述跑 correctness_oracle 快照, 不会得 0 diff, 而是崩/变号 -> 说明候选未按其"proof"验证过。

3) 修复极简 (pool[idx][-1], 或元组排成 (core, project, door), 或 fuzzy 不收 3-tuple), 但必须改对 + 真跑 4视角×19金额键快照 OFF/ON 证 0 diff 才算等价。

4) 红线: 不违反。纯属"怎么算 string-match 过滤", 不动财务数学/写入/同步入队; 有 COSTFLOW_DOOR_CACHE 单 flag 可回退; 非延迟写, 非项目级增量。

5) 提速真实但窄: 866k 冗余 _door_number 调用结构属实, hoist token_door + 预算 norm_door 确实省正则。但 900ms 仅冷全量 split(29,981 records), 候选自己说 warm 走缓存几乎全跳过 -> 不帮交互编辑卡顿热路径 (MEMORY: build_rows 每编辑 2324ms / 多用户 94s 才是主因)。算锦上添花, 不是用户报障的卡点。

结论 maybe: 改对元组索引 + 真跑快照证 0 diff 后可 ship; 按当前描述实现会破识别, 不能直接 ship。

### try_hydrate 的三辅助懒构建 + 复用 records 现成 key_to_id, 跳过启动期 3 次 flow_transactions 全表重扫
- **file**: costflow/services/split_cache.py:527-529 (三辅助), 539-544 (消费), 507-548 (_remap_hydrate_rows 整体)
- **省**: ~700ms | risk=low | kind=algo-equivalent | **flag**: SPLITCACHE_LAZY_REMAP_HELPERS
- **现状**: _remap_hydrate_rows 在对齐 hydrate 行的 record_id 时, 先从传入 records 构建 valid_ids + key_to_id(record_key→record_id, 行 515-525), 然后**无条件**再调三个辅助各自全表扫 flow_transactions(~29,981 行):
- 行527 id_to_key = flow_record_key_map(db): {record_id→record_key}, 每行跑 record_id_for_key(SHA-1)。此函数虽按指纹缓存在 db 上, 但 load_headless/app 启动是 Database(path) 新建后的**首次**调用 → 缓存冷 → 整表扫+逐行哈希。
- 行528 key_to_id.update(flow_record_key_to_id(db)): {record_key→record_id}, **无任何缓存**, 又一次整表扫+逐行 SHA-1。
- 行529 seq_map = build_legacy_seq_to_source_row(db): {旧0基序号→source_row}, **无缓存**, 整表扫 + 一次 ORDER BY(imported_at,source_key,source_row,record_key) 排序 30k 行。
随后循环里(行 539-544)这三张图**只在 old_rid 不在 valid_ids 的兜底分支**才被读: id_to_key 仅当持久化行自带 record_key 列为空时用; key_to_id 是主兜底; seq_map 是更深的远古(pre-v3 source_row 编号)位置兜底。稳态下持久化 split_rows 的 record_id 本就是 record_id_for_key(record_key) 写入的, 与 records 的 valid_ids 完全一致 → 几乎每行都走 old_rid in valid_ids 的快路径, 三辅助算出来根本没人读。即: 启动期固定花 ~3 次全表扫 + ~60k 次 SHA-1 + 一次 30k 行排序, 在绝大多数情况下是纯浪费。
- **改法**: 把三辅助从「无条件预构建」改为「按需懒构建」, 且复用已从 records 建好的 key_to_id, 仅在真正命中兜底分支时才扫库:
1) 删掉行 527-529 的三行预构建。
2) 在循环前用闭包/惰性持有器包住三辅助, 例如:
   _lazy = {}
   def _id_to_key(): return _lazy.setdefault('i', flow_record_key_map(self.db))
   def _key_to_id_db(): return _lazy.setdefault('k', flow_record_key_to_id(self.db))
   def _seq(): return _lazy.setdefault('s', build_legacy_seq_to_source_row(self.db))
3) 改写兜底分支(原 539-544):仅当 old_rid not in valid_ids 才进入;
   rk = str(item.get('record_key') or '').strip()
   if not rk: rk = _id_to_key().get(old_rid, '')        # 仅空 record_key 行才触发 helper1
   if rk:
       new_rid = key_to_id.get(rk)                       # 先用 records 现成图(零DB)
       if new_rid is None: new_rid = _key_to_id_db().get(rk)  # 仅 records 未覆盖才扫库(helper2)
   if (new_rid is None or new_rid == old_rid) and old_rid in _seq():  # helper3 同样懒
       new_rid = _seq()[old_rid]
   语义上等价于原「rk in key_to_id → key_to_id[rk]; elif old_rid in seq_map → seq_map[old_rid]」, 只是把 key_to_id 拆成「records 优先, DB 兜底」两段、把三个 DB 扫推迟到首次缺失。
用 flag SPLITCACHE_LAZY_REMAP_HELPERS(默认 on)包整个分支:关掉时回到原行 527-529 无条件预构建路径(一键回退)。
注意:records 为 None/空时(test_try_hydrate_loads_persisted_rows 那种调用), valid_ids 为空 → 每行都进兜底 → 懒构建会在第一行就把三辅助全建出来, 行为与原版逐字节一致, 仅时机不同。
- **正确性论证**: 不动任何财务数学/写入/同步:本改动只决定「何时算」三张 id 映射, 不改它们的内容, 也不碰 split_amount/识别/合同对齐/写库/入队。算法等价证明三点:(1) records(SQLite 路径来自 load_flow_transactions)对每条可见流程都设 record_id = record_id_for_key(record_key)——与 flow_record_key_to_id 逐字节同源(同一函数同一输入), 故 records 建的 key_to_id 是 helper2 在「所有会被持久化 split 行引用的 record_key」上的完整超集;helper2 多出来的只是 request_no 为空/0 的行, 而 auto_split 只对可见 records 产 split, 空 request_no 行从不产生 split_rows, 其 record_key 永不被任何持久化行命中 → 复用 records 的 key_to_id 对所有持久化行结果相同。(2) 持久化 split 行自带 record_key 列(v28 迁移回填), 行 540 本就优先用它;helper1(id_to_key)只是 record_key 列为空的远古行的兜底, 懒构建后仍在该分支被调, 取值不变。(3) helper3(seq_map)是更深的位置兜底, 懒构建后命中条件与原 elif 完全一致。证明手段=correctness_oracle:load_headless 复刻启动管线并经 try_hydrate 水合 engine, view_snapshot 抽 FLOW/COST_CODE/SUPPLIER/FEE_CATEGORY 四视角 × 19 金额键(按 row_id);remap 若把任何 split 错挂到别的流程, 金额会跨行漂移被 snapshot_equal(tol 0.005) 立刻抓到。验收=对真实库各跑一次 flag on/off 的 snapshot, 断言 snapshot_equal 为 True(字节不变);并已有守卫测试 test_try_hydrate_remaps_legacy_record_id_via_record_key(records 提供且含 legacy-key → 走 records 的 key_to_id 兜底, 必须仍 remap 到 hash id)+ test_try_hydrate_loads_persisted_rows(records=None, 懒建后三辅助照样生效)必须继续绿。
- **裁判**: rec=maybe correctness=True faster=True redline=False
  - 核实结论(worktree CostFlow-lagfix, 分支 claude/lag-wal-fix-0623, 候选未实现=纯提案):

正确性(基本保住, 但有一处需实证): 改动只决定「何时算」三张 id 图, 不改内容/不碰 split_amount/识别/合同对齐/写库/入队。等价性核实:
- 候选称 records 的 key_to_id 是 helper2(flow_record_key_to_id)的「完整超集」——措辞不准。实际 records(load_flow_transactions, loader.py:298)**过滤掉空/0 request_no 行**, 而 helper2 无可见性过滤 → records 其实是**子集**, 缺失不可见行的 key。但提案的两段式查 `key_to_id.get(rk) or _key_to_id_db().get(rk)` 把 helper2 留作 DB 兜底, 恰好补上这个缺口; 且两图同源(都=record_id_for_key(rk), schema.py:106, 逐字节同函数)→ 同 key 必同 id。故 records/DB 之分**不致数字漂移**, 只改查找顺序。helper1(id_to_key)/helper3(seq_map)仍在同一兜底分支被调, 取值不变。✓
- ★唯一隐患=提案的 seq_map 闸 `(new_rid is None or new_rid == old_rid)` **比原 elif 宽**。原代码仅当 rk 缺失/未命中才查 seq_map; 提案在「rk 命中且 key_to_id[rk]==old_rid」时也会查 seq_map 并可能覆盖。理论上要 record_id_for_key(rk)(63位hash)恰等于一个小的 0 基序号 old_rid 才触发——实际不可能, 故被掩盖, 但**不是干净的代数恒等**, 必须靠 oracle flag on/off snapshot_equal 实证, 不能只凭论证。更稳的写法=照搬原 elif(仅 rk 无果才查 seq_map)。守卫测试 test_try_hydrate_remaps_legacy_record_id_via_record_key(record_id=0 走 records key_to_id 兜底)在此写法下仍绿。

真的更快(打折): try_hydrate 只在**启动路径**(load_worker.py:96 + workbook.py:615)+ oracle 调用, **不在 owner 报障的逐编辑热路**。实测 2×30k SHA-1 ~243ms + sort ~47ms; 3 次 SQLite 全表扫补足剩余, 但凑到 700ms 取决于 DB/WAL 状态——估值偏乐观。helper2/helper3 仅此处用(净省); helper1 有 db 缓存且与 store_all 共用, 但 fresh-cache 启动不跑 store_all 故也省。净=真实但有限的**一次性启动**省时, 非编辑卡顿修复。

红线: 不动财务数学/写入/同步入队(①✓); 声称算法等价可经 oracle 4视角×19金额键快照证(②, seq_map 闸需实证); 单 flag SPLITCACHE_LAZY_REMAP_HELPERS 一键回退(③✓); 无延迟写陈旧(④✓); 无项目级增量重算(⑤✓)。

建议 maybe: 思路成立、破坏面低, 但 ①seq_map 闸非可证恒等, 上线前必跑真库 flag on/off snapshot_equal 实证(已有 correctness_oracle.py:214 经 try_hydrate, 能抓跨行金额漂移); ②命中的是启动而非编辑卡顿; ③700ms 偏乐观。建议改 seq_map 分支为严格镜像原 elif 后再 ship。

## ❌ REJECT — 对抗验证击毙(会破正确性) (3)

### ✗ substring fast-path before difflib loop — NOT RECOMMENDED (ineffective + unsafe)
Verified against real code in CostFlow-lagfix. The candidate is a self-rejecting flag and its self-assessment is CORRECT — the proposed substring-dict short-circuit is both unsafe and ineffective; do not implement it. Reject (keep _recognize_split_impl as-is).

UNSAFE (would break correctness): budget_recognition.py:275-296 — winner key is (score, len(cand)). Substring hits get score=max(ratio,0.9); a NON-substring candidate can compute ratio()>0.9 and beat a substring's forced 0.9; and on a 0.9 tie the LONGEST cand wins. tests/test_flow_recognition_desc.py::test_longer_description_wins_tie (lines 35-39) pins exactly this: 'Framing' and 'Framing Labor' both substrings → both 0.9 → 'Framing Labor' must win on length. A dict 'first/exact substring wins' short-circuit cannot honor either case → it would flip recognized_cost_code. Confirmed the flip propagates to amounts: split_engine.py:291-332 recognize_split_cost_code → recognized_cost_code → _align_to_contract → contract LeafKey.code → COST_CODE/FEE_CATEGORY/SUPPLIER rollups. So snapshot_equal(full,fast) would FAIL — violates red line ② (algorithm-equivalence). The current code IS already equivalent to a naive all-pairs ratio() scan (the quick_ratio gate only skips candidates provably < threshold and non-substring), so no further safe equivalence exists to extract.

INEFFECTIVE (est 0ms is realistic): the loop is COLD-ONLY — split_cache.py confirms warm restarts deserialize the SplitRow tree from SQLite (case 2) and never re-run classification, so this never executes on warm refresh. Of loop-rows, 92.1% have zero substring hit, so a substring fast-path does literally nothing for them; the dominant remaining cost is difflib's C-accelerated set_seq1/quick_ratio gate, which a substring dict doesn't touch. The '2500ms' is a one-time cold cost amortized /3 across two warm-cache iters. Adding+maintaining a dict could even be marginally slower.

Recommendation: leave _recognize_split_impl untouched — it is already at its safe floor (quick_ratio gate + per-(cost_code,detail) memoization + cold-only execution). The orthogonal, already-pursued lever (async build_rows / GridBuildWorker off-UI-thread) is the right place for cold-start speedup.

### ✗ Door/prefix prefilter on _fuzzy_lookup — NOT SAFE, do not implement
Verified against the real code in CostFlow-lagfix/costflow/project_map.py. The candidate is self-labeled "do not implement"; the rejection rationale is correct on all counts.

NOT algorithm-equivalent (violates red line 2):
- _fuzzy_lookup (lines 481-495) calls rapidfuzz extractOne over the WHOLE pool and returns exactly ONE global winner (WRatio). The door check _doors_compatible (273-277) at line 431 is a pure POST-gate that only inspects that single winner: it rejects iff both query and winner have a parseable door number and they differ; otherwise it accepts.
- A door/prefix prefilter changes the candidate set, so (a) WRatio can return a DIFFERENT best candidate (WRatio's token-set/partial components weight city/suffix/misspelled tokens, not just door/first-street word), and (b) decisively, when today's full-pool winner is door-INCOMPATIBLE the token stays UNMATCHED; with a prefilter that winner is excluded and a lower-ranked door-COMPATIBLE candidate wins, flipping a deliberate NO-MATCH into a MATCH. This is the exact behavior the D5 fix (lines 427-431, owner 2026-06-23) deliberately added to keep wrong-door amounts out of the wrong project.

Moves money / fails the oracle:
- recognized_project_name from project_resolver feeds both contract leaves (correctness_oracle.py:162-163) and build_rows grouping. A changed/created match relocates split-row dollars between projects and between matched vs unmatched buckets. correctness_oracle (4 views x 19 _AMOUNT_KEYS, full recompute vs fast path, tol 0.005) would surface the divergence — it cannot pass byte-equivalence, hence not flaggable behind a flag in the red-line sense.

Not faster (est 0ms is honest):
- ProjectResolver._cache (lines 563-600) is keyed by casefold token, so each DISTINCT project token fuzzes the pool only ONCE. The ~800ms in cProfile is the cold first auto_split of all records amortized over 3 iters; warm/edit-path refreshes hit the cache and skip the scan entirely. So the lag-fix target (per-edit latency) sees ~0ms benefit, and narrowing the pool wouldn't even help cold latency materially relative to the risk.

The only safe wins here (exact/normalized-core short-circuits) already exist upstream of step 4 (lines 400-421). Cold-split latency, if it must drop, should be pursued by persisting recognition to avoid the cold full auto_split — not by narrowing the fuzzy candidate set. Disposition: reject.

### ✗ 删掉 load_headless 里冗余的第二次全表读 (hydrate_recognition_from_db 与 load_flow_transactions 读同一批行, 无中间写)
不是算法等价。候选的"两次读字节相同→d.update 是 no-op"论据有致命漏洞: 两条路径对 vendor 列处理不对称。

核实 (CostFlow-lagfix Read):
- load_flow_transactions (loader.py:322-329): 把 cell_state 表里用户手动改的 recognized_vendor_id/name 灌进 derived 并标 recognized_vendor_state="user"。cell_state 是独立表 (db.py:2352 CellStateDAO.all_overrides 读 SELECT * FROM cell_state), 不在 flow_transactions 的 recognized_* 列里。
- hydrate_recognition_from_db (loader.py:359-376): by_key 用的是 FlowTransactionDAO.all_rows() 原始行的 _recognition_derived(row)=自动识别值, 然后盲目 d.update(derived) —— 这会把用户手动覆盖**冲回自动识别值**, 并把 state 从 "user" 抹掉。

所以现行 (flag 关) hydrate 实际上**丢弃用户的手动供应商更正**; 跳过 (flag 开) 反而保留。两路径在"该库有 vendor cell_state 覆盖"时产出**不同的 SUPPLIER 分桶** → per-vendor 金额合计不同 (presenter.py:2633 SUPPLIER 按 recognized_vendor_id 从 derived 分桶)。这违反红线②(同输入→同输出)。

更糟: 候选自带的 4视角×19键快照证明在**不含 vendor 覆盖的库上会假性相等**, 掩盖分歧——它把 SUPPLIER 称"最敏感"却恰恰证不出这一点。要么这条真是 no-op(说明现行 hydrate 本身是丢用户更正的 bug, 该单独修而非藏在提速 flag 后), 要么它改数字——两种情况都不该当"算法等价提速"合入。

速度: 6200ms 对 29,981 行 SELECT*+逐行 dict 物化估算合理, 且候选诚实指出生产路径 load_worker.py:50 有 if done: 守门稳态不跑第二读。但这意味着省的是 headless/oracle/diag 剖析管线——**根本不是 owner 报的交互编辑热点**, 用户一毫秒都感受不到。

结论 reject: 收益只落在非用户路径, 且改动触及 vendor 识别语义可能改 SUPPLIER 金额, 越红线。若 hydrate 确实在丢用户手动更正, 应作为独立正确性 bug 处理 (让 hydrate 尊重 cell_state user 覆盖), 不要包装成"零行为差"的提速。


## ★查证结论: 供应商覆盖"bug" —— 不是 bug (2026-06-24)
REJECT「删第二次全表读」顺带提出 hydrate_recognition_from_db 可能冲掉用户手改供应商。**查证后确认不是 bug**:
1. 编辑保存(editing.py:2005)把手改供应商写进 flow_transactions.recognized_vendor_*(state="manual") + cell_state。
2. recognize_vendors_if_missing(master_data_sync.py:270)FROZEN: 只填 state 空的行, 跳过 manual/user。
3. hydrate 读 flow_transactions(已是用户值)→ 不冲掉。
REJECT 分析的漏洞=误以为 flow_transactions 只存自动值; 实际编辑也写 flow_transactions。
owner 真库 cell_state 表为空(0 行)→ 当前零影响。守卫 tests/test_vendor_override_preserved.py 2 测钉死不变量。

## ★★ 真实墙钟实测 vs cProfile (2026-06-24, 关键教训)
cProfile 的 tottime 对**百万次微小调用**(difflib/_door_number)严重高估(每次调用的 profiler 开销累加)。
逐项真库墙钟实测(bench, 真库 29,981 records):
| 修 | cProfile 估计 | **真实墙钟** | 处置 |
|---|---|---|---|
| 修#14-18 启动加载 | — | **~2.2s (load 7.17s→4.98s, 30%)** | ✅保留(真有效) |
| 修#13 门牌号分桶 | "5.5s" | **~1.3s (冷重拆 30.4s→29.2s)** | ✅保留(小但真) |
| 修#19 模糊匹配长度带 | "16.5s" | **~0 (37.74 vs 37.47, 噪声内)** | ❌**已 revert**(字节等价但零提速=死复杂度, 在最敏感的识别函数里不值) |
★教训: **提速必须真实墙钟实测, 不能信 cProfile tottime**(对调用密集代码高估十几倍)。2.1.11 真实冷路径
收益 ≈ 3.5s(启动 2.2 + 冷重拆 1.3), 非 cProfile 暗示的 22s+。稳态编辑 37s→2.4s 是 2.1.10 的真实战果。
