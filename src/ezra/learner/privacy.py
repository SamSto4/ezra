"""What Learner must never keep (shared rules with Clicker).

- Secrets: API keys, tokens, passwords, private keys, card numbers. Text that looks like one
  is redacted before it's logged, and a fact containing one is refused.
- Text read off the screen is never learned from (channel "screen").
"""

from __future__ import annotations

import re
from collections.abc import Callable

NEVER_LEARN_CHANNELS = frozenset({"screen"})

_KEYWORD = (r"(?:password|passwd|pwd|passcode|secret|api[_ -]?key|access[_ -]?key|token|"
            r"private[_ -]?key)")


def _luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch) * (2 if i % 2 else 1)
        total += d - 9 if d > 9 else d
    return total % 10 == 0


def _is_card(match: re.Match[str]) -> bool:
    """A 13-19 digit run is a card number only if its check digit adds up, so dates, ISBNs and
    long ids are mostly left alone."""
    digits = re.sub(r"\D", "", match.group())
    return 13 <= len(digits) <= 19 and _luhn(digits)


_PATTERNS: list[tuple[re.Pattern[str], Callable[[re.Match[str]], bool] | None]] = [
    (re.compile(r"sk-[A-Za-z0-9_\-]{16,}"), None),                 # Anthropic / OpenAI keys
    (re.compile(r"[sr]k_(?:live|test)_[A-Za-z0-9]{10,}"), None),   # Stripe keys
    (re.compile(r"AIza[0-9A-Za-z_\-]{30,}"), None),                # Google API keys
    (re.compile(r"ya29\.[0-9A-Za-z_\-]{20,}"), None),              # Google OAuth access tokens
    (re.compile(r"gh[pousr]_[A-Za-z0-9]{30,}"), None),             # GitHub tokens
    (re.compile(r"xox[abprs]-[A-Za-z0-9\-]{10,}"), None),          # Slack tokens
    (re.compile(r"AKIA[0-9A-Z]{16}"), None),                       # AWS access key ids
    # A whole private key block, from BEGIN to END (or to the end if it's cut off).
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)",
                re.S), None),
    (re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"), None),
    (re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)"), _is_card),  # card numbers
    # `password: x`, `DB_PASSWORD=x`, `"api_key": "x"`, `client_secret = x`, `the pin is x`:
    # everything after the label to the end of the line is blanked.
    (re.compile(r"(?i)(?<![A-Za-z0-9])(?:[A-Za-z0-9]+[_-])*" + _KEYWORD
                + r"(?:[_-][A-Za-z0-9]+)*[\"']?[ \t]*(?:\bis\b|=|:)[ \t]*[^\s][^\n]*"), None),
    (re.compile(r"(?i)\bpin\b[ \t]*(?:\bis\b|=|:)[ \t]*\d+"), None),
]
REDACTED = "[redacted]"


def has_secret(text: str) -> bool:
    return any(ok is None or ok(m) for p, ok in _PATTERNS for m in p.finditer(text))


def redact(text: str) -> str:
    for p, ok in _PATTERNS:
        if ok is None:
            text = p.sub(REDACTED, text)
        else:
            text = p.sub(lambda m, ok=ok: REDACTED if ok(m) else m.group(), text)
    return text
