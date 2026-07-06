# Issue tracker: GitHub

Issues and PRDs for this repo live as GitHub issues. Use the `gh` CLI for issue
tracker operations.

## Repository

- GitHub repository: `justintanghx/CostFlow`
- Remote URL: `https://github.com/justintanghx/CostFlow.git`

## Conventions

- Create an issue: `gh issue create --title "..." --body "..."`
- Read an issue: `gh issue view <number> --comments`
- List issues: `gh issue list --state open --json number,title,body,labels,comments`
- Comment on an issue: `gh issue comment <number> --body "..."`
- Apply labels: `gh issue edit <number> --add-label "..."`
- Remove labels: `gh issue edit <number> --remove-label "..."`
- Close an issue: `gh issue close <number> --comment "..."`

Run `gh` commands from inside this clone so the CLI can infer the repository
from `git remote -v`.

## Pull requests as a triage surface

PRs as a request surface: no.

Do not include external pull requests in the mattpocock/skills triage queue
unless this file is changed later.

## Skill instructions

When a skill says "publish to the issue tracker", create a GitHub issue.

When a skill says "fetch the relevant ticket", run
`gh issue view <number> --comments`.
