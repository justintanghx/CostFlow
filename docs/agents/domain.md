# Domain Docs

This repository uses a single-context domain documentation layout.

## Before exploring, read these when they exist

- `CONTEXT.md` at the repository root
- `docs/adr/` for architectural decision records that touch the area being
  changed

If either path does not exist, proceed silently. Do not stop work just because
domain docs have not been created yet.

## Expected layout

```text
/
|-- CONTEXT.md
|-- docs/
|   `-- adr/
`-- costflow/
```

## Vocabulary rule

When output names a domain concept in an issue title, refactor proposal,
hypothesis, or test name, prefer the term used in `CONTEXT.md` once that file
exists.

If the concept is not documented yet, treat that as a possible domain-modeling
gap rather than inventing new vocabulary silently.

## ADR conflict rule

If a proposed change contradicts an existing ADR, surface that contradiction
explicitly before implementing the change.
