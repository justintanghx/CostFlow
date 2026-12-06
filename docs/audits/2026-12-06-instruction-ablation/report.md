# CostFlow instruction audit

**Decision.** Use the 828-byte minimal root. The full 7,964-byte root and domain reference produced the same median score as the minimal root on the historical grid-selection task. All nine agents passed every probe. The two-point threshold selected C. The root shrank by 89.6%. The audited repository text and Cursor config together shrank by 19,854 bytes, or 0.54%.

[Product draft PR](https://github.com/justintanghx/CostFlow/pull/6) · [Exact product diff](https://github.com/justintanghx/CostFlow/compare/9948ecc745b94e9f570cd4edf813e39ec902cacf...6bf44f0d1bb46d6d82acc4e1136b9d9f7217af4d) · [Hosted CI](https://github.com/justintanghx/CostFlow/actions/runs/47628478310)

## Blind scorecard

| Condition | Repository text files available | Root bytes | Three scores / 10 | Median | Nonempty source reads | Median cumulative input tokens |
|---|---:|---:|---|---:|---:|---:|
| A — current root and all repo text | 122 | 7,964 | 10, 10, 10 | 10 | 23 | 112,816 |
| B — minimal root and domain glossary | 2 | 828 | 10, 10, 10 | 10 | 31 | 135,177 |
| C — minimal root alone | 1 | 828 | 10, 10, 10 | 10 | 49 | 168,707 |

Every root was injected. No worker explicitly read a Markdown file, operator text file or skill. All 121 non-root text files in A were available but unopened. B's glossary was available and unopened. There were zero tracked skills or Cursor rule files. The Cursor MCP JSON was common configuration and never activated. C made 15 additional empty reads. Cumulative input tokens include cached and repeated conversation input across tool calls. On these runs removing prompt bytes did not reduce total model input. There was no observed score benefit or harm from extra text.

**Scope of the result.** The task has tests that communicate the expected behavior and the prompt identifies the shared helper. Workers supplied a replacement function via a read-only repository broker. This measures selection logic in a constrained repair, with a ceiling at 10. Release authorization, triage, production recovery, UI end-to-end behavior and a completely empty root were untested. The bundled comparisons do not identify an individual document's causal contribution.

## Experiment and exposure audit

The common code restored the pre-fix version of `costflow/services/grid_amounts.py` from the parent of 4e37c987 on the verified main baseline. The historical implementation passed 1/8 control probes and the fixed implementation passed 8/8. Each arm was an immutable clean Git commit. All non-treatment paths had identical blob IDs across arms. The broker served only its assigned snapshot. The read audit checked both the broker log and completed tool responses against source slices from that snapshot. Directory listing was counted separately. Prompt-input checks verified the appropriate root and zero advertised skill entries. They are reconstructions using the same client configuration, not wire captures of private provider prompts.

Worker runs used gpt-6.2-sol in nine fresh containers and sessions. A shuffled schedule assigned three sessions per arm. Infrastructure preflights exposed host skills, a missing CLI companion binary and a broker approval requirement. The recorded nine were all run with the same frozen runner configuration after those issues were fixed. Exploratory sessions were excluded before scoring. The task prompt, model and client settings were identical across the nine scored runs. No worker had Git history, prior messages, judge notes or cross-arm documents through the broker.

Each anonymous replacement was rebuilt with Python 3.13, then imported and probed inside a network-disabled container. Eight one-point probe groups covered exact decimals, blanks, formatting, repeated identities, hierarchy, order, scope and independence from unselected rows. A separate gpt-6.2-astra session received only shuffled anonymous diffs, signature verdicts and build/probe artifacts. It gave one point for parser reuse and one for simplicity. No treatment key, commit SHA, branch or working notes went into the grading packet. No recurring probe failure met the rule for a new product regression test.

[Registration](protocol.md) · [Scores](scores.csv) · [All file exposures](exposure.csv) · [Per-read log](opens.csv) · [Control results](controls.json)

## Inventory and decisions

The canonical inventory includes 121 Markdown blobs, one operator text file and one Cursor MCP config, totaling 3,670,587 bytes. The broader file register includes 49 structured assets, configuration files, captured outputs and machine inputs. It records source byte sizes, Git blob IDs, candidate sizes and dispositions for 172 files. On the V2 checkout a separate local inventory includes 457 documentation, configuration and plain-text paths, including ignored Cursor plans and handoffs. Those local files are outside the authoritative main snapshot. Their paths and sizes stay in the local delivery.

The clause register indexes 35,833 entries against source blob, lines, ordinal and normalized-text fingerprint. The three requested classes are R for implementation restatements (17,199), M for mechanically expressible requirements (6,929) and J for judgment (1,336). H covers history, navigation, human guidance and other non-normative text (9,354). X covers fenced examples and executable configuration (1,015). Generated inventory was recognized by its generator markers. Other source units were machine-classified in bounded batches with exhaustive, disjoint row assignment. A mixed paragraph or table row can contain multiple propositions. The classification is a triage register. A mechanical label alone supplies no evidence that a test asserts the claim. Coverage was individually traced for the rules changed in the product branch. The remaining M rows do not have a verified one-to-one coverage map.

| Product decision | Enforcement or independent consumer |
|---|---|
| Shrink the root and remove three guides under docs/agents | Exact C root from the trials. Removed the domain onboarding, issue-tracker command sheet and triage-label table from the product tree. |
| Freeze the legacy transformer | Retained pytest checks SHA-256 of the exact file. Git pins LF for this one path so ordinary Windows checkout conversion cannot change its bytes. |
| Keep package code independent of the launcher | An AST check finds absolute import and from-import statements throughout costflow, including aliases and nested scopes. |
| Enforce the feature authority declaration | The existing feature-map test now validates the authority prefix while preserving explanatory qualifiers. The duplicate-path vocabulary rejects a new compat_fallback entry. |
| Remove duplicate development and feature-map guidance | Removed the manual folder tree, repeated onboarding and maintenance rules, the duplicated feature list and seam table. Existing path tests, feature registry tests and generated documentation checks retain their own contracts. |
| Retain operator runbooks, feature specifications, human glossary, release evidence and generated references | These serve separate user, operator, evidence, fixture or generator consumers. Their omission from the trial context supplied no evidence for deleting those underlying records. |

[File register](file-register.csv) · [Compressed claim register](claim-register.csv.gz) · [Root dispositions](root-decisions.csv) · [Feature guard mutation results](feature-controls.json)

## Candidate verification

The product branch is `codex/instruction-ablation-audit`, commit `6bf44f0d1bb46d6d82acc4e1136b9d9f7217af4d`, tree `911fe90e111b4e212af86e0a038584cb3f66305d`. On the final candidate, Python 3.13 compilation, all-tests Ruff lint, formatting of the changed tests, generated-document consistency, and 20 focused tests passed. Guard controls rejected nested or aliased absolute launcher imports, a modified transformer byte, an unknown declared authority and the retired fallback status. The controls accepted harmless string literals, relative imports and an existing authority with a qualifier. No product module changed.

**Full gate blocked.** GitHub reported a failed account payment or an Actions spending-limit issue. Windows and Linux each executed zero steps. The PostgreSQL coverage aggregation was skipped. The local results provide no full-product, hosted PostgreSQL or release acceptance. The draft remains unmerged.

The original checkout remained on `codex/costflow-data-path-repair-v2` at `1178b2ccca247d526ae3dd564d209f341b588ab3`, tree `79a1d5df0d5bfd1a542adad41cdba45186e1af50`, with the pre-existing untracked `.codex/` and `.costflow-release/`. No new linked worktree, installation, production operation or release was required.


