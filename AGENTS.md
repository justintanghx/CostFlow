# AGENTS.md — CostFlow

1. GitHub `main` is authoritative; verify branch/dirty state before editing and never discard user work, run `git clean` / `git reset --hard`, or rewrite tags/releases/evidence.
2. Ask when ambiguous business choices change product behavior. Never expose secrets or local user paths in errors, logs, or commits. Production writes/deploys require explicit approval.
3. Do not weaken real tests. Run focused `pytest`, `ruff check`, and `python scripts/gen_docs.py` after `costflow/` changes.
