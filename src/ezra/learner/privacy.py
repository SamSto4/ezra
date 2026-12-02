"""What Learner must never keep (shared rules with Clicker).

- Secrets: API keys, tokens, passwords, private keys, card numbers. Text that looks like one
  is redacted before it's logged, and a fact containing one is refused.
- Text read off the screen is never learned from (channel "screen").
"""

from __future__ import annotations

import re

NEVER_LEARN_CHANNELS = frozenset({"screen"})

_PATTERNS = [
    re.compile(r"sk-[A-Za-z0-9_\-]{16,}"),                    # Anthropic / OpenAI style keys
    re.compile(r"AIza[0-9A-Za-z_\-]{30,}"),                   # Google API keys
    re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}"),                 # Google OAuth access tokens
    re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"),                # GitHub tokens
    re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"),             # Slack tokens
    re.compile(r"AKIA[0-9A-Z]{16}"),                          # AWS access key ids
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),  # JWTs
    re.compile(r"\b(?:\d[ -]?){13,19}\b"),                    # card-like digit runs
    re.compile(r"(?i)\b(password|passwd|pwd|passcode|pin|secret|api[_ ]?key|token)\b"
               r"\s*(?:is|=|:)\s*\S+"),
]
REDACTED = "[redacted]"


def has_secret(text: str) -> bool:
    return any(p.search(text) for p in _PATTERNS)


def redact(text: str) -> str:
    for p in _PATTERNS:
        text = p.sub(REDACTED, text)
    return text
