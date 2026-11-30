# lab-voice-agent

Lab: voice AI agent callable from Slack (FastAPI + LiveKit + Next.js admin).

Work is tracked in `.project/` and lands on `main` only through reviewed pull requests.

## Run the stack with Docker

```bash
make env      # creates .env from .env.example: fill in the keys
make up       # builds the images, starts livekit, agent and api, waits until healthy
# API, admin (/admin/), join page (/join/) and docs (/scalar): http://localhost:8000
make down
```

See `docs/docker.md` (images, ports, volumes, hardening, memory sizing, HTTPS) and `make help`.
