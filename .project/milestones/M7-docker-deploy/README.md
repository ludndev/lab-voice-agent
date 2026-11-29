# M7 · Docker, compose and deployment

**Goal.** Containers and runbook usable on a Hetzner box behind Traefik.

**Gate.** `make up` boots api, agent, livekit healthy.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-070](T-070-dockerfiles.md) | Multi-stage Dockerfiles (api+admin build, agent) with healthchecks | pr | T-053, T-033 | todo |
| [T-071](T-071-compose-livekit.md) | docker-compose.yml, livekit.yaml, traefik.example.yml | pr | T-070 | todo |
| [T-072](T-072-runbook-readme.md) | README.fr.md, runbook.md, HTTPS/tunnel procedure | pr | T-071 | todo |
