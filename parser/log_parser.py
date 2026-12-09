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

# ── Labels ───────────────────────────────────────────────────────────
# Between a label and its value people write ":", "=", " - ", "->", or nothing but a space
# after a colon-less label is NOT accepted for names (too easy to misread a sentence).
_SEP = r"[ \t]*(?:[:=]|->|→|[ \t][-–—>])[ \t]*"
_LINE_START = r"^[^\w\n]*(?:\d+[.)][ \t]*)?"

_USER_LABEL = (r"(?:(?:roblox|rblx|rbx)[ \t]*)?"
               r"(?:user[ \t]*name|username|user|ign|in[- \t]?game(?:[ \t]*name)?|player|roblox|rblx|rbx)")
_LORE_LABEL = (r"(?:lore[ \t]*(?:name)?|character(?:[ \t]*name)?|char[ \t]*name|rp[ \t]*name"
               r"|in[- \t]?character(?:[ \t]*name)?)")
_LIST_LABEL = r"(?:attendees|attended|participants|present|players|members|usernames|users|recruits)"

_RE_USERNAME = re.compile(_LINE_START + _USER_LABEL + _SEP + r"(.+)", re.IGNORECASE | re.MULTILINE)
_RE_LORE = re.compile(_LINE_START + _LORE_LABEL + _SEP + r"(.+)", re.IGNORECASE | re.MULTILINE)
_RE_LIST = re.compile(_LINE_START + _LIST_LABEL + r"[ \t]*(?:\(\d+\))?" + _SEP + r"(.+)",
                      re.IGNORECASE | re.MULTILINE)

# Any label word, used to split one-line logs: "Username: X | Lore: Y | EP: 2"
_ANY_LABEL = (rf"(?:{_USER_LABEL}|{_LORE_LABEL}|{_LIST_LABEL}|ep|tp|mp|proof|notes?|rank|reason|"
              r"event|date|time|host(?:ed)?(?:[ \t]*by)?)")
_INLINE_SPLIT = re.compile(rf"[ \t]+[|/;•·][ \t]+(?={_ANY_LABEL}\b)", re.IGNORECASE)
_URL = re.compile(r"(?:https?://|www\.)\S+", re.IGNORECASE)

# ── Stats ────────────────────────────────────────────────────────────
_NUM = r"([+-]?\d+(?:[.,]\d+)?)"
_FILLER = r"(?:[ \t]+(?:earned|gained|given|awarded|amount|total|points?|pts|received|recieved|added|gain))?"
_LABEL_FIRST = {
    k: re.compile(rf"\b{k}\b{_FILLER}[ \t]*(?:[:=]|->|→|[ \t][-–—][ \t])?[ \t]*(?:[x×][ \t]*)?{_NUM}", re.IGNORECASE)
    for k in ("EP", "TP", "MP")
}
_NUMBER_FIRST = {k: re.compile(rf"(?:(?<![\w.])|(?<=[x×])){_NUM}[ \t]*(?:[x×][ \t]*)?{k}\b", re.IGNORECASE)
                 for k in ("EP", "TP", "MP")}
# kept for callers that only want to know whether a line holds a stat
_RE_EP = re.compile(rf"\bEP\b|\dEP\b", re.IGNORECASE)
_RE_TP = re.compile(rf"\bTP\b|\dTP\b", re.IGNORECASE)
_RE_MP = re.compile(rf"\bMP\b|\dMP\b", re.IGNORECASE)


def _number(text: str):
    value = float(text.replace(",", "."))
    return int(value) if value.is_integer() else value


def _find_stats(text: str) -> dict:
    """
    EP/TP/MP in *text*; the first value found for each wins. Each line is read
    in ONE direction — "EP: 2 TP: 1" (number after label) or "2 EP 1 TP"
    (number before label) — whichever the line starts with. Half points
    ("TP: 0.5") are kept.
    """
    found: dict = {"EP": None, "TP": None, "MP": None}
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
                found[k] = _number(m.group(1))
    return found


def _has_stats(stats: dict) -> bool:
    return any(v is not None for v in stats.values())


# ── Unlabelled logs ("Smaxhy\nJessica Cruz\nEP 2") ───────────────────
_SKIP_START = re.compile(r"^(ep|tp|mp|proof|rank|screenshot|image|http|www\.|\[|\!)", re.IGNORECASE)
_SKIP_EXACT = re.compile(
    r"^(bastion|rook|ancillary|ancilliary|charlie|delta|alpha|bravo"
    r"|peacekeeper|medical|research|cannoneer|valkyrie"
    r"|training|event|scouted|exam|promo|squadron|detachment|command)$",
    re.IGNORECASE,
)
# A title line ("Training Log", "Rook Patrol Log", "Event: Raid") is never a player
_HEADER_WORDS = re.compile(
    r"\b(log|logs|training|patrol|event|raid|session|host|hosted|attendance|report|shift|"
    r"date|time|notes?|summary|results?|debrief|tryout|drill|lesson|deployment)\b",
    re.IGNORECASE,
)
_ROBLOX_NAME = re.compile(r"^(?=.{3,20}$)[A-Za-z0-9]+(?:_[A-Za-z0-9]+)?$")


def _plain_lines(text: str) -> list[str]:
    out = []
    for line in text.splitlines():
        stripped = line.strip().rstrip(":").strip()
        if not stripped or _SKIP_START.match(stripped) or _SKIP_EXACT.match(stripped):
            continue
        if _has_stats(_find_stats(stripped)):
            continue
        if _RE_USERNAME.match(stripped) or _RE_LORE.match(stripped) or _RE_LIST.match(stripped):
            continue
        if line.strip().endswith(":") or _HEADER_WORDS.search(stripped):
            continue
        out.append(stripped)
    return out


def _guess_names(text: str) -> tuple[str | None, str | None]:
    """(username, lore) from an unlabelled log. Roblox usernames have no spaces,
    so a single-word line is preferred as the username, wherever it is."""
    lines = _plain_lines(text)
    if not lines:
        return None, None
    # "Smaxhy - Jessica Cruz" / "Jessica Cruz | Smaxhy" on one line → two parts
    if len(lines) == 1 and re.search(r"\s[-–—|/]\s", lines[0]):
        parts = [p.strip() for p in re.split(r"\s[-–—|/]\s", lines[0]) if p.strip()]
        if any(_ROBLOX_NAME.match(p) for p in parts):
            lines = parts
    user = next((l for l in lines if _ROBLOX_NAME.match(l)), lines[0])
    others = [l for l in lines if l != user]
    lore = next((l for l in others if " " in l), others[0] if others else None)
    return user, lore


# ── Preparing the text ───────────────────────────────────────────────

def _prepare(content: str) -> str:
    """Drop markdown and links; put one-line logs ("A: x | B: y") on separate lines."""
    text = strip_markdown(content)
    text = _URL.sub(" ", text)
    return _INLINE_SPLIT.sub("\n", text)


def _clamp(value: int, limit: int) -> int:
    """Clamp a value between -limit and +limit."""
    if value > limit:
        return limit
    if value < -limit:
        return -limit
    return value


def _make(username: str | None, lore: str | None, stats: dict) -> ParsedLog | None:
    username = clean_name(username or "")
    if not username or len(username.split()) > 4:   # a sentence, not a name
        return None
    return ParsedLog(
        username=username,
        lore_name=(clean_name(lore) or None) if lore else None,
        ep=stats["EP"] or 0,
        tp=stats["TP"] or 0,
        mp=stats["MP"] or 0,
    )


def _parse_one(text: str) -> ParsedLog | None:
    stats = _find_stats(text)
    if not _has_stats(stats):
        return None
    m_user = _RE_USERNAME.search(text)
    m_lore = _RE_LORE.search(text)
    if m_user:
        return _make(m_user.group(1), m_lore.group(1) if m_lore else None, stats)
    user, lore = _guess_names(text)
    if m_lore:
        lore = m_lore.group(1)
    return _make(user, lore, stats)


def parse_log(content: str) -> ParsedLog | None:
    """
    One player's log from a Discord message, or None if it isn't a log.
    Needs a username (labelled, or guessed from an unlabelled line) and at
    least one of EP / TP / MP.
    """
    if not content or len(content) < 5:
        return None
    return _parse_one(_prepare(content))


def _list_names(value: str) -> list[str]:
    """Names from "A, B and C" / "A B C" / "@A, @B"."""
    parts = re.split(r"[,\n]|\band\b|[ \t]+", value)
    names = []
    for part in parts:
        name = clean_name(part)
        if name and _ROBLOX_NAME.match(name) and name not in names:
            names.append(name)
    return names


def parse_logs(content: str) -> list[ParsedLog]:
    """
    Every player in a message:
      • one player (labelled or unlabelled) — same as parse_log;
      • several "Username:" sections, each with its own EP/TP/MP; stats
        written before the first "Username:" apply to anyone without their own;
      • an attendee list — "Attendees: A, B, C" — everyone gets the log's stats.
    """
    if not content or len(content) < 5:
        return []
    text = _prepare(content)

    m_list = _RE_LIST.search(text)
    if m_list and not _RE_USERNAME.search(text):
        stats = _find_stats(text[: m_list.start()] + "\n" + text[m_list.end():])
        names = _list_names(m_list.group(1))
        if names and _has_stats(stats):
            return [ParsedLog(username=n, lore_name=None, ep=stats["EP"] or 0, tp=stats["TP"] or 0,
                              mp=stats["MP"] or 0) for n in names]

    starts = [m.start() for m in _RE_USERNAME.finditer(text)]
    if len(starts) <= 1:
        single = _parse_one(text)
        return [single] if single else []

    shared = _find_stats(text[: starts[0]])
    logs: list[ParsedLog] = []
    for i, start in enumerate(starts):
        block = text[start: starts[i + 1] if i + 1 < len(starts) else len(text)]
        own = _find_stats(block)
        stats = own if _has_stats(own) else shared
        if not _has_stats(stats):
            continue
        m_lore = _RE_LORE.search(block)
        log = _make(_RE_USERNAME.search(block).group(1), m_lore.group(1) if m_lore else None, stats)
        if log:
            logs.append(log)
    return logs
