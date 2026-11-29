# M7 · Docker, compose and deployment

**Goal.** Containers and runbook usable on a Hetzner box behind Traefik.

**Gate.** `make up` boots api, agent, livekit healthy.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-070](T-070-dockerfile-admin-stage.md) | Add the Next.js build stage to Dockerfile.api and the docker CI job | pr | T-053, T-037 | todo |
| [T-071](T-071-traefik-hardening.md) | traefik.example.yml, volumes/backups notes, TURN/443 guidance | pr | T-070 | todo |
| [T-072](T-072-runbook-readme.md) | README.fr.md, runbook.md, HTTPS/tunnel procedure | pr | T-071 | todo |
