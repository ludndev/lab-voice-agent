# T-038 — Production /join page: mic, level meter, mute, hangup, captions

- **Milestone:** M3 · Phase 2 — Voice without Slack
- **Type:** pr  <!-- pr = delivered by a pull request; manual = needs the user or a real environment -->
- **Depends on:** T-031, T-035
- **Branch:** `feat/t-038-join-page`
- **Status:** todo

## Scope
livekit-client page; the join key is consumed only on click, never on load; captions from live transcription.

## Acceptance
Works from out/ without Node; key not consumed on load.

## Definition of done
- Tests written and passing; `make check` green.
- Official docs read before coding and URLs noted in `docs/`.
- PR merged only after the adversarial review loop returns APPROVE.

## Notes
- Rooms allow one human identity (`max_participants=1`; agents are not counted). When LiveKit refuses a join because the room is full, the page shows a clear French message (for example "Cet appel est déjà en cours dans un autre onglet ou appareil") instead of a generic error.
