## Ticket

<!-- Link to the ticket file, e.g. .project/milestones/M0-bootstrap/T-004-pr-workflow.md -->

## Summary

<!-- What changes and why, in a few lines. -->

## Test plan

- [ ] `make check` is green locally
- [ ] New or changed behaviour is covered by tests
- [ ] `openapi.json` and `uv.lock` regenerated (not hand-merged) if touched
- [ ] No secret, token, key or transcript text in code, logs or fixtures
- [ ] No drift from the build brief (or the change of scope was agreed with the owner)
- [ ] User-facing docs and UI are in French; code and commits are in English
- [ ] Official docs consulted and URLs noted in `docs/` (if an external API is involved)

## Risks

<!-- Security, compatibility, migrations, rollback. Write "none" if none. -->

## Review

- [ ] Adversarial review verdict (APPROVE) posted as a PR comment
- [ ] `ci-ok` is green
