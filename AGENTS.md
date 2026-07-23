# AGENTS.md — CostFlow maintenance contract

This file is the **single** binding contract for **any** AI assistant or
developer that changes this repository — Cursor, CLI agents, and other tools
alike. Read it fully before making changes; no separate `.cursor/rules` files
are required.

The companion reference is [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md): the
full development document (features, data/UI/testing logic, architecture,
onboarding for AI agents, and auto-generated structure + symbol indexes).

---

## 0. Golden rules

0. **铁律 / IRON RULE (highest priority, overrides everything below):**
   不允许你擅自变相理解，不允许你过度理解，如有疑问必须向我确认。
   *You may not interpret the request on your own or re-interpret it in disguise;
   you may not over-interpret; if there is any doubt you MUST confirm with the
   user before acting.* Do not silently choose among multiple readings of a
   requirement, do not "improve" or expand scope beyond what was literally asked,
   and do not guess at ambiguous behavior — stop and ask. When unsure whether
   this rule applies, it applies.
1. Do not break existing behavior. CostFlow is a working app.
2. Keep code, tests, and `docs/DEVELOPMENT.md` in sync in the **same** change.
3. Never put feature logic in the `CostFlow.py` launcher — it stays a thin entry point.
4. Resolve files through `costflow/paths.py` helpers, never hard-coded paths.
5. Do **not** edit `costflow/integrations/legacy_lark_ramp_transformer.py`.
   This file is frozen: no developer, AI assistant, formatter, or refactor may
   modify it. It is a byte-for-byte migration of the user-provided Lark/Ramp
   transformer; changing its regexes or sheet mappings can break project/address
   recognition. Put integration changes in adapter/orchestration code such as
   `source_ingestion.py` or `lark_refresh.py`.
6. **Handoff worktree freshness rule:** before continuing a multi-window handoff
   in a detached worktree, compare `HEAD` with local `main`.
   - If `git status --short` is clean, `HEAD` is detached, and `HEAD` is behind
     local `main`, refresh with `git checkout --detach main` before doing any
     analysis or edits.
   - If the worktree is dirty, ahead of `main`, or diverged from `main`, do not
     guess or auto-merge; stop and report the blocker.
   - Use local `main` as the handoff baseline, not `origin/main`, unless the
     user explicitly asks for remote tracking state.

---

## 1. Decide WHERE the change goes (avoid re-creating a monolith)

Before writing code, classify the change and place it in the correct module.
When unsure, prefer a focused module over the window/launcher.

```mermaid
flowchart TD
  start["New code / change"] --> q1{"Only about launching / installing deps?"}
  q1 -- yes --> launcher["CostFlow.py or costflow/app/bootstrap.py"]
  q1 -- no --> q2{"Pure logic, no Qt, no I/O side effects?"}
  q2 -- yes --> helpers["costflow/*.py domain modules or costflow/services/ (e.g. text_utils, cost_logic, schema)"]
  q2 -- no --> q3{"Long-running / browser / network / Excel work?"}
  q3 -- yes --> workers["costflow/workers/ (QThread) or costflow/integrations/ (Playwright)"]
  q3 -- no --> q4{"Reusable widget or dialog?"}
  q4 -- yes --> views["costflow/views/"]
  q4 -- no --> q5{"A MainWindow feature / orchestration?"}
  q5 -- yes --> controllers["costflow/app/controllers/<concern>.py mixin"]
  q5 -- no --> mw["costflow/app/main_window.py (widget wiring ONLY)"]
```

Placement rules:
- Constants -> `costflow/constants.py`. Filesystem paths -> `costflow/paths.py`.
- New user-facing feature on the window -> extend the matching mixin in
  `costflow/app/controllers/` (e.g. filtering, editing, analysis, refresh,
  download, grid, workbook, persistence, project_resolution). Create a new
  mixin only for a genuinely new concern, and mix it into `MainWindow`.
- New background job -> a `QThread` in `costflow/workers/`; browser/network in
  `costflow/integrations/` with lazy imports inside `run()`.
- `MainWindow.__init__` may grow only with widget creation/wiring, not logic.
- Dependency direction is one-way: `costflow` must never import `CostFlow.py`.

## 2. Update the tests (always)

- New pure logic -> add a unit test under `tests/` (see `test_text_utils.py`,
  `test_paths.py`, `test_load_worker.py`, `test_workers.py`).
- New/changed window behavior -> extend `tests/test_mainwindow_smoke.py`.
- Keep tests headless and offline: never hit a real browser, network, Excel
  process, or keyring. Use the fixtures/mocks in `tests/conftest.py`.
- A change is not done until its tests exist and pass.

## 3. Update the development document (always)

Documentation has two tiers: **auto-generated** (always, machine-enforced) and
**narrative** (trigger-based, declared in the report-back).

### 3.0 Auto-generated docs (always)

Applies to **any** change under `costflow/`:

1. Run `python scripts/gen_docs.py` to refresh §8 in
   [`docs/DEVELOPMENT.md`](docs/DEVELOPMENT.md) and
   [`docs/SYMBOLS.md`](docs/SYMBOLS.md).
2. **Commit those files in the same change** as the code.

If you skip this, `python scripts/gen_docs.py --check`, `scripts/check.ps1`,
pre-commit and CI will **fail** until docs are regenerated and committed.

This tier does not depend on change size — there is no "small change" exemption.

### 3.1 Narrative docs (trigger-based)

Narrative sections are the **hand-written** parts of `docs/DEVELOPMENT.md` (§0–§7,
§9–§11 except §8, plus §8.5–§8.6). Update them when a **trigger** fires — not
when the diff is "large", and not by skipping because the change feels minor.

```mermaid
flowchart TD
  codeChange["costflow/ code changed"] --> autogen["Always: gen_docs.py + commit SYMBOLS + §8"]
  codeChange --> triggers{"Any narrative trigger T1-T7?"}
  triggers -- yes --> narrative["Update DEVELOPMENT narrative sections"]
  triggers -- no --> declare["Report: Narrative docs N/A + reason"]
  narrative --> report["Report: sections updated + trigger IDs"]
  declare --> report
```

**Narrative triggers** — update if **any** applies (when in doubt, update):

| ID | Trigger | Typical DEVELOPMENT sections |
| --- | --- | --- |
| T1 | User-visible UI: menus, views, dialogs, labels, shortcuts, editability | §2 row, §5 |
| T2 | Data pipeline: load, ingest, split, cache, recognition, rollups | §2 row, §3.3–3.5, §4 |
| T3 | Schema / persistence: `db.py`, new columns/tables, migration version | §4, §7.5, §7.6 |
| T4 | Public entry points: new module, mixin, service API in §8.6 scope | §2 row, §8.6, §0.5 table |
| T5 | Permissions, formulas, field keys (also update matching `docs/ui_redesign/` doc) | §2, §4, §10.5 + redesign doc |
| T6 | Tests: new test file or materially new coverage area | §9 matrix row |
| T7 | Repo layout, paths, bootstrap, quality gate / hooks / CI | §6, §7, §10 |

**Narrative N/A allowed** only when **all** of the following are true:

- No trigger T1–T7 applies.
- Observable behavior and contracts are unchanged (refactor, rename private
  symbols, performance-only, comments/formatting).
- Autogen (§3.0) and tests (§2) still run and pass.

**Anti-lazy rule:** Do not classify a change as "small" to skip narrative updates.
Use the trigger list above. If unsure whether a trigger applies, treat it as
triggered and update the minimum narrative delta.

**Minimum narrative delta when triggered:** the smallest edit that restores
accuracy (e.g. one §2 table row, one paragraph, one §8.6 row) — not a full
document rewrite.

## 4. Run the quality gate and auto-fix

Run the one-button gate:

```
powershell -File scripts/check.ps1
```

It must end with "All gating checks passed." (compile + full pytest + ruff on
`tests/` + **gen_docs --check**). Step 4 verifies §8 and `SYMBOLS.md` match
`costflow/`; it does **not** write files — run `python scripts/gen_docs.py`
first if check fails.

**One-time setup (recommended):** install git pre-commit hooks so stale docs are
caught before commit:

```
pip install -r requirements-dev.txt
pre-commit install
```

Hooks are defined in [`.pre-commit-config.yaml`](.pre-commit-config.yaml).
**Remote CI** (`.github/workflows/ci.yml`) runs the same checks on every push/PR.

### 4.1 Encoding safety

Windows PowerShell default text pipelines are not safe for source rewrites in
this repository. Do not rewrite source/docs with commands such as
`Get-Content | Set-Content`, `Out-File`, or `-replace` unless the command
explicitly reads and writes UTF-8 and is followed by the encoding guard.

Allowed edit paths:
- `apply_patch` for manual edits.
- A Python mechanical rewrite that uses `read_text(encoding="utf-8")` and
  `write_text(..., encoding="utf-8", newline="\n")`.

After any mechanical rewrite or any repair involving Chinese text, run:

```
python scripts/phase9_encoding_guard.py --all
```

The guard fails when source/docs are not valid UTF-8, contain UTF-16/NUL-byte
damage, contain common mojibake markers, or edited Python files do not compile.
Phase 9 release sanity also runs this guard across the default source/docs roots.

If anything fails:

1. Read the failure, fix the root cause (do not delete tests to make them pass).
2. Re-run the gate.
3. Repeat until green. Only then is the change complete.

Linting: keep new/edited code clean for `ruff` rules `E/W/F/I/B/UP`. Do not
mass-reformat legacy modules; fix only what you touch.

## 5. Report back

When done, report:

- What changed and why, and where it lives (module/mixin and placement rationale).
- Test result (`check.ps1` output summary or equivalent).

Include a **Documentation** block in every completion message:

```markdown
### Documentation
- Autogen: ran gen_docs.py; SYMBOLS.md + §8 committed (or unchanged)
- Narrative: updated §X, §Y (triggers T2, T4) | N/A — no T1–T7; reason: ...
```

Use trigger IDs from §3.1. If narrative is N/A, state which triggers you checked
and why none apply — do not omit this block.

## 6. Coding behavior

These guidelines complement §0 (project constraints). They bias toward caution
over speed; use judgment on trivial tasks.

1. **Think before coding** — State assumptions explicitly. If uncertain, ask. If
   a simpler approach exists, say so. Do not pick silently among multiple
   interpretations. (This restates §0 rule 0 — the iron rule: no arbitrary
   re-interpretation, no over-interpretation, confirm with the user on any doubt.)
2. **Simplicity first** — Implement only what was requested. No abstractions for
   single-use code. No error handling for impossible scenarios. If the diff is
   much larger than needed, simplify.
3. **Surgical changes** — Touch only code that traces directly to the request.
   Match existing style. Do not "improve" adjacent code, comments, or formatting.
   Remove dead code only when **your** changes made it unused; do not delete
   pre-existing dead code unless asked.
4. **Goal-driven execution** — Turn tasks into verifiable goals (e.g. "write a
   failing test, then fix the bug"). For multi-step work, list brief steps with
   a verify check for each.

### 6.1 Bug-fix acceptance discipline (mandatory)

These rules are the repository-level durable memory for bug-fix work. They are
mandatory for every AI assistant and developer changing CostFlow.

1. **User-path acceptance criteria (always):** Before coding a bug fix, write
   the exact user operation path being repaired, including the view/dialog/menu,
   action, row/cell type, expected persistence, expected repaint and any
   sync/import effect.
2. **User-entry verification (conditional):** If the bug is triggered through a
   button, right-click menu, dropdown, dialog, table edit, import/export,
   download, sync, or other UI entry point, verification must cover that entry
   path or explicitly report that only lower-layer logic was verified. A UI bug
   with only direct service/function tests is **not** done.
3. **No silent no-ops (conditional):** For click, save, delete, sync, download,
   import/export and other user actions, failures or stale-row misses must be
   observable through a user message, status update, audit/perf log, or explicit
   test assertion. The code should log enough identifiers and row counts to find
   the failed branch later.
4. **Layered verification report (always):** Completion reports for bug fixes
   must state which layers were verified: data/service, UI entry, repaint/live
   refresh, sync/import, and diagnostics/logging. Missing layers must be named
   as residual risk instead of being implied fixed.
5. **Clarification gate (conditional):** Ask the user before coding when the
   object, authority rule, overwrite rule, permission rule, sync/import
   precedence, or UI behavior has more than one plausible reading. Do not choose
   silently.

Conditions:
- Rules 1 and 4 apply to every bug fix.
- Rule 2 applies whenever the reported failure is experienced through a visible
  UI/user entry point or a file import/export/download path.
- Rule 3 applies whenever the user action can otherwise appear to do nothing.
- Rule 5 applies whenever the literal request does not uniquely determine the
  behavior, especially around cloud-vs-local authority, source overwrite,
  permissions and shared source fields.

### 6.2 Collect-all 与 evidence 状态门纪律

1. 用户或计划冻结的 ID、allowlist、预算和状态不得由执行者创建的
   manifest 自行扩张、合并、删除或改名。
2. discovery fan-in 冻结前不得修改 tracked files、数据库、fixture 或
   execution checkpoint。
3. helper 或 wrapper 测试不能证明真实 runner；任何支持 GREEN 的 guard
   必须同时有正式非测试调用点和真实 entrypoint 测试。仅调用正式函数名
   后立即进入测试专用提前返回分支，不属于真实入口覆盖。
4. 只有定义和测试调用、没有非测试调用的 guard 一律视为未接入。
5. checkpoint rejection 必须由实际 checkpoint transition owner 调用；
   测试直接调用 helper 不构成运行时互锁。
6. 原始 `str(exc)` 不得直接写入 artifact；必须通过统一 secret redaction
   边界后才能持久化稳定代码、异常类型和脱敏消息。
7. 在既有测试文件中增加 materially new coverage 同样触发 narrative
   documentation trigger T6。
8. 任一范围、真实调用、集合、秘密或文档合同不成立时必须停止；不得
   宣称 Gate GREEN，也不得在现场扩展 scope。

## 7. Code intelligence and MCP (optional)

### 7.1 CodeGraph index

This project has CodeGraph initialized at `.codegraph/`.

For architecture, "where is X", call-chain, impact, or navigation questions,
prefer CodeGraph MCP tools before broad file scans (see also
[`docs/DEVELOPMENT.md` §0.5](docs/DEVELOPMENT.md#05-ai-and-contributor-onboarding)):

- `codegraph_context` — focused context for a task or feature area
- `codegraph_search` — find symbols by name
- `codegraph_callers`, `codegraph_callees`, `codegraph_trace`, `codegraph_impact`
  — dependency and change-impact analysis

Use raw file reads only when CodeGraph lacks enough detail or when verifying a
precise implementation detail.

Keep the index fresh: run `codegraph sync` after notable edits, or
`codegraph index --force` after large refactors. Adjust the command path to your
local CodeGraph install.

### 7.2 MCP server configuration (Cursor)

If you use Cursor with CodeGraph MCP, create or update `.cursor/mcp.json` (paths
are machine-specific):

```json
{
  "mcpServers": {
    "codegraph": {
      "command": "<path-to>/codegraph.cmd",
      "args": ["serve", "--mcp"]
    }
  }
}
```

Example on this machine: `C:\Users\thuai\AppData\Local\codegraph\current\bin\codegraph.cmd`.

AI tools without MCP can still navigate via `.codegraph/` and normal file search;
MCP is an optional enhancement.

---

## Agent skills

### Issue tracker

Issues are tracked in GitHub Issues for `justintanghx/CostFlow`; external PRs
are not a triage request surface. See `docs/agents/issue-tracker.md`.

### Triage labels

Use the default mattpocock/skills triage label vocabulary: `needs-triage`,
`needs-info`, `ready-for-agent`, `ready-for-human`, `wontfix`. See
`docs/agents/triage-labels.md`.

### Domain docs

This repo uses a single-context domain-doc layout: root `CONTEXT.md` plus
`docs/adr/` when those files exist. See `docs/agents/domain.md`.

---

## Definition of done (checklist)

- [ ] Code placed in the correct module per the decision tree (no logic in `CostFlow.py`).
- [ ] Paths go through `costflow/paths.py`.
- [ ] Tests added/updated and headless/offline.
- [ ] `python scripts/gen_docs.py` run; `docs/SYMBOLS.md` and §8 committed with the code.
- [ ] Narrative docs: updated per §3.1 triggers **or** explicit N/A with reason in report (§5).
- [ ] `python scripts/gen_docs.py --check` and `scripts/check.ps1` are green.
- [ ] Change summary reported to the user.
- [ ] CodeGraph index synced if the change was structural or a large refactor.
