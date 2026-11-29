# Backlog

A backlog item is a **low-severity** finding from a PR review (see rule 5.3 of `../README.md`). Only high and medium findings block a merge; low findings are recorded here and delivered later, in a PR of their own or inside the ticket that touches the same area.

One file per item: `F-xxx-slug.md` (numbering is sequential, never reused).

## Format

```
# F-xxx Title

- Source: PR or review the finding came from
- Severity: low
- Status: todo | in-progress | done | wontfix

## Description
What is wrong or missing, and why it matters.

## Suggested fix
The smallest change that resolves it.
```

The PR that fixes an item sets its status to `done`.
