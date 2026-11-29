# F-015 make regen target is referenced before it exists

- Source: Earlier plan review rounds
- Severity: low
- Status: todo

## Description
Rule 7 of `.project/README.md` refers to `make regen`, which is only created by T-035.

## Suggested fix
Create the target in T-035, or reword rule 7 until then.
