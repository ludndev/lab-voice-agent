# T-061 — Provider presets cloud-start / local / mixed + switching without restart

- **Milestone:** M6 · Phase 5 — Lightweight local models
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-060
- **Branch:** `feat/t-061-local-presets`
- **Status:** todo

## Scope
Local default values for the presets (the preset field itself exists since T-022); FR default, EN selectable for STT language and voice.

## Acceptance
Scenario D automated with fake endpoints; real OpenRouter-to-Ollama switch proven in T-063.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.
