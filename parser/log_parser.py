"""
Log parser for Discord Data Manager bot.

Supports two formats:

Format A (labelled):
    Username: Smaxhy
    Lore name: Jessica Cruz
    EP: 2
    TP: 1
    Proof: [screenshot]

Format B (unlabelled — first line is username, second is lore name):
    Smaxhy
    Jessica Cruz
    EP: 2
    TP: 1

Values are returned as written. Logs with any stat above 5 (or below -5)
are rejected by the scan, not clamped here.
"""

from __future__ import annotations

import re
from models.player import ParsedLog
from parser.names import clean_name, strip_markdown

MAX_EP_PER_LOG = 5
MAX_TP_PER_LOG = 5
MAX_MP_PER_LOG = 5

# ── Compiled patterns (case-insensitive) ─────────────────────────────
# Accepts "Username: X", "User name - X", "Roblox username = X", "IGN: X", "User: X"
_RE_USERNAME = re.compile(
    r"^[^\w\n]*(?:\d+[.)][ \t]*)?(?:roblox[ \t]*)?(?:user[ \t]*name|user|ign)[ \t]*(?:[:=]|[ \t][-–—])[ \t]*(.+)",
    re.IGNORECASE | re.MULTILINE,
)
# Accepts "Lore name: X", "Lorename - X", "Lore: X"
_RE_LORE     = re.compile(
    r"^[^\w\n]*(?:\d+[.)][ \t]*)?lore[ \t]*(?:name)?[ \t]*(?:[:=]|[ \t][-–—])[ \t]*(.+)",
    re.IGNORECASE | re.MULTILINE,
)

# Match both "EP: 2" / "EP 2" AND "2 EP" / "2EP" (same line only)
_RE_EP       = re.compile(r"(?:\bEP[ \t]*:?[ \t]*([+-]?\d+)|([+-]?\d+)[ \t]*EP\b)", re.IGNORECASE)
_RE_TP       = re.compile(r"(?:\bTP[ \t]*:?[ \t]*([+-]?\d+)|([+-]?\d+)[ \t]*TP\b)", re.IGNORECASE)
_RE_MP       = re.compile(r"(?:\bMP[ \t]*:?[ \t]*([+-]?\d+)|([+-]?\d+)[ \t]*MP\b)", re.IGNORECASE)


def _extract_stat(match) -> int:
    """Get the number from whichever group matched (group 1 or group 2)."""
    if match is None:
        return 0
    return int(match.group(1) or match.group(2))


_LABEL_FIRST = {k: re.compile(rf"\b{k}[ \t]*:?[ \t]*([+-]?\d+)", re.IGNORECASE) for k in ("EP", "TP", "MP")}
_NUMBER_FIRST = {k: re.compile(rf"([+-]?\d+)[ \t]*{k}\b", re.IGNORECASE) for k in ("EP", "TP", "MP")}


def _find_stats(text: str) -> dict[str, int | None]:
    """
    EP/TP/MP in *text*; the first value found for each wins. Each line is read
    in ONE direction — "EP: 2 TP: 1" (number after label) or "2 EP 1 TP"
    (number before label) — whichever the line starts with. Mixing both on a
    line used to read "EP: 2 TP: 1" as TP 2.
    """
    found: dict[str, int | None] = {"EP": None, "TP": None, "MP": None}
    for line in text.splitlines():
        after = {k: r.search(line) for k, r in _LABEL_FIRST.items()}
        before = {k: r.search(line) for k, r in _NUMBER_FIRST.items()}
        first_after = min((m.start() for m in after.values() if m), default=None)
        first_before = min((m.start() for m in before.values() if m), default=None)
        if first_after is None and first_before is None:
            continue
        use = after if first_before is None or (first_after is not None and first_after <= first_before) else before
        for k, m in use.items():
            if m and found[k] is None:
                found[k] = int(m.group(1))
    return found

# Lines to skip when guessing username/lore from unlabelled format
# _SKIP_START: skip if line STARTS with these (urls, stat labels, etc)
_SKIP_START = re.compile(
    r"^(ep|tp|mp|proof|rank|screenshot|image|http|www\.|\[|\!)",
    re.IGNORECASE,
)
# _SKIP_EXACT: skip if line IS exactly one of these keywords
_SKIP_EXACT = re.compile(
    r"^(bastion|rook|ancillary|ancilliary"
    r"|charlie|delta|alpha|bravo"
    r"|peacekeeper|medical|research|cannoneer|valkyrie"
    r"|training|event|scouted|exam|promo"
    r"|squadron|detachment|command)$",
    re.IGNORECASE,
)


def _clamp(value: int, limit: int) -> int:
    """Clamp a value between -limit and +limit."""
    if value > limit:
        return limit
    if value < -limit:
        return -limit
    return value


def parse_log(content: str) -> ParsedLog | None:
    """
    Attempt to parse a Discord message into a structured log.

    Returns a ParsedLog on success or None if the message isn't
    a recognisable player-activity log.

    Minimum requirements for a valid log:
        - Username present (labelled or first line)
        - At least one of EP / TP / MP present
    """
    if not content or len(content) < 5:
        return None

    # "**Username:** Smaxhy" / "__EP:__ 2" — drop Discord formatting first,
    # otherwise the markdown ends up inside the name or hides the stat.
    content = strip_markdown(content)

    # At least one stat must be present for this to be a log
    stats = _find_stats(content)
    if all(v is None for v in stats.values()):
        return None

    # ── Try Format A: labelled "Username: xxx" ───────────────────
    m_user = _RE_USERNAME.search(content)
    m_lore = _RE_LORE.search(content)

    username = None
    lore_name = None

    if m_user:
        username = m_user.group(1).strip()
        lore_name = m_lore.group(1).strip() if m_lore else None
    else:
        # ── Format B: unlabelled — guess from plain lines ────────
        # Get non-empty lines that aren't stat lines or URLs
        lines = content.strip().split("\n")
        plain_lines = []
        for line in lines:
            stripped = line.strip()
            if not stripped:
                continue
            if _SKIP_START.match(stripped):
                continue
            if _SKIP_EXACT.match(stripped):
                continue
            # Skip lines that are just stats like "EP: 2" or "1 ep 1 tp"
            if re.match(r"^([+-]?\d+\s*[A-Z]{2}|[A-Z]{2}\s*:?\s*[+-]?\d+)$", stripped, re.IGNORECASE):
                continue
            # Skip lines containing any EP/TP/MP pattern (even mixed like "1 ep 1 tp")
            if _RE_EP.search(stripped) or _RE_TP.search(stripped) or _RE_MP.search(stripped):
                continue
            # Skip lines that look like labelled fields
            if _RE_USERNAME.match(stripped) or _RE_LORE.match(stripped):
                continue
            plain_lines.append(stripped)

        if plain_lines:
            username = plain_lines[0]
            if len(plain_lines) >= 2:
                lore_name = plain_lines[1]

    if not username:
        return None

    # Clean up — stray "@", quotes, trailing colons, extra whitespace
    username = clean_name(username)
    lore_name = clean_name(lore_name) or None if lore_name else None
    if not username:
        return None

    # Skip if username looks like a sentence (too many words = probably chat)
    if len(username.split()) > 4:
        return None

    ep = stats["EP"] or 0
    tp = stats["TP"] or 0
    mp = stats["MP"] or 0

    return ParsedLog(
        username=username,
        lore_name=lore_name,
        ep=ep,
        tp=tp,
        mp=mp,
    )


def parse_logs(content: str) -> list[ParsedLog]:
    """
    Every player in a message. A log can list several players, each starting
    with their own "Username:" line:

        Username: Smaxhy        ← player 1
        Lore name: Jessica Cruz
        EP: 2
        Username: Foxy          ← player 2
        EP: 1  TP: 1

    Stats written before the first "Username:" line apply to every player who
    has none of their own (a shared "EP: 2 / TP: 1" header for an event).
    A message with one (or no) "Username:" line is read exactly as parse_log.
    """
    if not content or len(content) < 5:
        return []
    text = strip_markdown(content)
    starts = [m.start() for m in _RE_USERNAME.finditer(text)]
    if len(starts) <= 1:
        single = parse_log(content)
        return [single] if single else []

    header = text[: starts[0]]
    shared = _find_stats(header)
    logs: list[ParsedLog] = []
    for i, start in enumerate(starts):
        block = text[start: starts[i + 1] if i + 1 < len(starts) else len(text)]
        own = _find_stats(block)
        stats = own if any(v is not None for v in own.values()) else shared
        if all(v is None for v in stats.values()):
            continue  # no points for this player anywhere
        username = clean_name(_RE_USERNAME.search(block).group(1))
        if not username or len(username.split()) > 4:
            continue
        m_lore = _RE_LORE.search(block)
        logs.append(ParsedLog(
            username=username,
            lore_name=(clean_name(m_lore.group(1)) or None) if m_lore else None,
            ep=stats["EP"] or 0,
            tp=stats["TP"] or 0,
            mp=stats["MP"] or 0,
        ))
    return logs
