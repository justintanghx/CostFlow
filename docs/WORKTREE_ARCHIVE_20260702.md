# Worktree And Old Folder Cleanup - 2026-07-02

## Scope checked

Checked registered Git worktrees from the CostFlow common repository and local
runtime folders:

- active main worktree: `C:\Users\thuai\Code_project\CostFlow`
- active release-candidate worktree: `C:\tmp\CostFlow-syncfix`
- historical Claude/Codex worktrees under
  `C:\Users\thuai\Code_project\CostFlow\.claude\worktrees`
- top-level historical CostFlow worktrees:
  `C:\Users\thuai\Code_project\CostFlow-560b`,
  `C:\Users\thuai\Code_project\CostFlow-lagfix`,
  `C:\Users\thuai\Code_project\CostFlow-sync`
- runtime data folders under `%APPDATA%\CostFlow` and `%LOCALAPPDATA%\CostFlow`

Live app/data were not moved:

- `C:\Users\thuai\AppData\Local\CostFlow\current`
- `C:\Users\thuai\AppData\Local\CostFlow\packages`
- `C:\Users\thuai\AppData\Roaming\CostFlow\costflow.db`
- `costflow.db-wal` / `costflow.db-shm`
- logs, downloads, state, Chrome profile, and bundles

## Already completed earlier in this investigation

- Old root DB backup files were moved from
  `C:\Users\thuai\AppData\Roaming\CostFlow\` to
  `C:\Users\thuai\AppData\Roaming\CostFlow\backups\manual_archive_20260702_syncfix\`.
- Old D-drive Inno residue was renamed from
  `D:\Program Files (x86)\CostFlow` to
  `D:\Program Files (x86)\CostFlow.old-inno-20260702`.

## Worktree status

Dirty worktrees must not be archived or removed without review:

- main worktree: `dirty:45`
- active release candidate: `dirty:16`
- `claude/ai-quota-config`: `dirty:1`
- `claude/frosty-saha-0ff953`: `dirty:55`
- `claude/audit-cloud-redo`: `dirty:10`
- `claude/quizzical-goldwasser-f2c771`: `dirty:2`
- `claude/sharp-proskuriakova-5ec875`: `dirty:5`
- `claude/sync-outbox-occ`: `dirty:2`
- `claude/web-version`: `dirty:6`

Clean historical worktrees were identified, but `git worktree move` failed with
`Permission denied` even under elevated execution for the first clean worktree
(`about-window`). The cleanup did not fall back to manual `Move-Item`, because
manual directory moves would break Git worktree metadata.

Safe next cleanup action, if explicitly approved later:

```powershell
git worktree remove <clean-worktree-path>
```

This deletes the clean working directory but keeps the branch and commits in the
repository. It should only be used after confirming the branch no longer needs a
physical checkout.

