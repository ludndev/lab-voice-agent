# T-033 — LiveKit agent worker: AgentSession, tools, greeting, session end

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-031, T-032
- **Branch:** `feat/t-033-agent-worker`
- **Status:** todo

## Scope
agent/worker.py (name voice-agent, explicit dispatch), end_call + get_current_time tools, greeting with reason in agent_profile.language (fr default, en supported; STT language follows), interruptions, 10s-after-last-human end, max_duration warning. Read current livekit-agents docs; no code from memory. Pin the exact livekit-agents version; prove AgentSession + explicit dispatch with a hello run early. Model downloads (silero, turn detector) via download-files step. Publishes live transcription so /join captions can show it.

## Acceptance
Tests without audio (tools, prompt, session end) using LiveKit testing utilities if documented.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.

## Notes
- The dispatch metadata carries `reason` (user-provided text, sanitised but still untrusted). Pass it to the model as quoted user data (for example a clearly delimited user message), never concatenated into the system prompt (prompt-injection mitigation).
- The agent is dispatched at call creation and joins at once, so the room is never empty and LiveKit's `empty_timeout` never closes it. The worker must therefore leave the room (end its session) when no human joins within about 60 s, and at `max_duration_s`. The API sweep also reconciles `call-*` rooms of terminal or unknown calls, but only at startup.
