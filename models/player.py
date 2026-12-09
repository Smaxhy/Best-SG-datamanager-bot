"""Lightweight data objects used between services — not ORM models."""

from dataclasses import dataclass, field


@dataclass
class ParsedLog:
    """Result of parsing a single Discord message."""
    username: str
    lore_name: str | None = None
    ep: int = 0
    tp: int = 0
    mp: int = 0


@dataclass
class PlayerRow:
    """A player as read from Google Sheets."""
    sheet_name: str       # detachment sheet the player lives in
    row_index: int        # 1-based row number in that sheet
    username: str
    lore_name: str
    rank: str
    ep: int
    tp: int
    mp: int
    # column letters/indices resolved at read-time
    col_ep: int = 0
    col_tp: int = 0
    col_mp: int = 0


@dataclass
class ScanIssue:
    """A log the scan couldn't credit, kept in structured form so /fix can act on it."""
    kind: str                       # "not_found" | "lore_mismatch"
    username: str                   # as written in the log (after cleanup)
    lore_name: str | None           # as written in the log
    message_id: int = 0
    jump_url: str = ""
    player: "PlayerRow | None" = None          # sheet row (lore_mismatch only)
    suggestions: list = field(default_factory=list)  # close usernames (not_found only)


@dataclass
class ScanResult:
    """Aggregated numbers for the final summary embed."""
    channel_name: str = ""
    messages_checked: int = 0
    valid_logs: int = 0
    new_processed: int = 0
    already_processed: int = 0
    players_updated: int = 0
    players_not_found: int = 0
    invalid_logs: int = 0
    lore_mismatches: int = 0
    errors: int = 0
    ep_added: int = 0
    tp_added: int = 0
    mp_added: int = 0
    new_flags: int = 0   # logs that got ⚠️ for the first time this scan
    unreadable: int = 0  # messages that looked like logs but couldn't be read
    deletable: list = field(default_factory=list)  # logs fully counted (✅), nothing held back — safe to delete
    credited: list = field(default_factory=list)   # "Bob +2 EP +1 TP" for each new credit
    credited_players: list = field(default_factory=list)  # sheet usernames credited this scan
    credit_rows: list = field(default_factory=list)  # {"username", "ep", "tp", "mp", "message_id", "link"}
    flags: list = field(default_factory=list)        # {"kind", "text", "message_id", "link"}
    new_flag_ids: list = field(default_factory=list) # message ids flagged ⚠️ for the first time
    new_flag_lines: list = field(default_factory=list)  # what went wrong, for logs flagged for the first time
    flagged_messages: list = field(default_factory=list)
    issues: list = field(default_factory=list)  # list[ScanIssue]
