# M6 · Phase 5 — Lightweight local models

**Goal.** Local profile with small models: French default, English supported.

**Gate.** One full call on the local profile, or a report explaining the hardware block; comparison table cloud vs local committed in docs/.

| ID | Title | Type | Depends on | Status |
| --- | --- | --- | --- | --- |
| [T-060](T-060-local-stack.md) | Local models compose overlay: Ollama + faster-whisper (Speaches) + Piper/Kokoro | pr | T-000, T-032, T-037 | todo |
| [T-061](T-061-local-presets.md) | Provider presets cloud-start / local / mixed + switching without restart | pr | T-060 | todo |
| [T-062](T-062-bench-latency.md) | scripts/bench_latency.py comparative table | pr | T-032 | todo |
| [T-063](T-063-local-call-run.md) | Full call on local profile + cloud-vs-local bench table | manual | T-036, T-052, T-053, T-061, T-062 | todo |
