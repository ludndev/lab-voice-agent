"""Block Kit payloads and text escaping. Pure functions, no Slack client."""

from __future__ import annotations

import re
from typing import Any

CARD_TEXT = "Appel vocal Voicelab"
FALLBACK_BUTTON_LABEL = "Rejoindre l'appel"
MAX_TITLE_CHARS = 120
MAX_TEXT_CHARS = 3000
# Control characters plus zero-width, bidi and other invisible format characters.
_CONTROL = re.compile(
    "["
    + "".join(chr(c) for c in (*range(0x20), *range(0x7F, 0xA0)))
    + "".join(chr(c) for c in range(0x200B, 0x2010))
    + "".join(chr(c) for c in range(0x2028, 0x202F))
    + "".join(chr(c) for c in range(0x2060, 0x2070))
    + chr(0xFEFF)
    + "]+"
)
# Single angle quotation marks (U+2039, U+203A) stand in for < and > in call titles.
_LT = chr(0x2039)
_GT = chr(0x203A)


def escape_mrkdwn(text: str) -> str:
    """Escape the three characters Slack treats specially (`&`, `<`, `>`), so user text can
    never become a mention (`<!channel>`, `<@U123>`), a link or a channel reference.
    `&` first, otherwise the entities produced for `<` and `>` would be escaped again."""
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def clean_text(text: str, limit: int = MAX_TEXT_CHARS) -> str:
    """Control and format characters replaced by spaces, spaces collapsed, length bounded."""
    return re.sub(r"\s+", " ", _CONTROL.sub(" ", text)).strip()[:limit]


def call_title(title: str) -> str:
    """Title sent to `calls.add` (plain text). Angle brackets are neutralised in case Slack
    renders the title as mrkdwn: `<!channel>` must never ring the whole channel."""
    cleaned = clean_text(title, MAX_TITLE_CHARS).replace("<", _LT).replace(">", _GT)
    return cleaned or "Voicelab"


def call_block(call_id: str) -> dict[str, Any]:
    return {"type": "call", "call_id": call_id}


def fallback_blocks(url: str) -> list[dict[str, Any]]:
    """Message with a button opening `url` (the join page) when no Slack call exists."""
    return [
        {"type": "section", "text": {"type": "mrkdwn", "text": f"*{CARD_TEXT}*"}},
        {
            "type": "actions",
            "elements": [
                {
                    "type": "button",
                    "text": {"type": "plain_text", "text": FALLBACK_BUTTON_LABEL},
                    "style": "primary",
                    "url": url,
                    "action_id": "join_call",
                }
            ],
        },
    ]
