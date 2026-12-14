"""
Per-bot settings, changeable from Discord with /settings (NCOs and server admins).

Every server runs its own copy of this bot (own token, own database, own
Google Sheet). Everything that differs between servers lives here: the sheet,
its tabs, the ranks and their point requirements, squads, which Discord roles
count as Data Manager / Staff / NCO, the channels, the Discord role names the
bot syncs, and which commands are switched on.

Defaults are the original server's setup (and the Railway variables), so a bot
that never touches /settings behaves exactly as before.

Values are stored as text in the bot's database and pushed into the modules
that use them (config, sheets_service, role_service) whenever they change.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from typing import Callable

import config

logger = logging.getLogger("bot.settings")

PREFIX = "cfg:"

# What the bot started with (Railway variables), before any /settings change
_ENV = {
    "spreadsheet_id": config.GOOGLE_SPREADSHEET_ID,
    "player_tabs": ", ".join(config.DETACHMENT_SHEETS),
    "data_manager_role": str(config.DATA_MANAGER_ROLE_ID or ""),
    "staff_role": str(config.STAFF_ROLE_ID or 1475334068265685143),
    "nco_role": str(config.NCO_ROLE_ID or 1475334068265685146),
    "scan_hours": str(config.SCAN_HOURS),
    "scan_channels": ", ".join(str(c) for c in config.ALLOWED_CHANNEL_IDS),
}


@dataclass
class Spec:
    key: str
    kind: str          # text | int | channel | role | list | channels | map | squads | reqs
    help: str
    default: Callable[[], str]
    rebuild: bool = False   # changes the commands' options → commands are re-registered
    store: str | None = None

    @property
    def db_key(self) -> str:
        return self.store or PREFIX + self.key


SPECS = [
    Spec("spreadsheet_id", "text", "Google Sheet ID (the long code in the sheet's link)",
         lambda: _ENV["spreadsheet_id"]),
    Spec("player_tabs", "list", "Tabs players can be on, comma-separated (exact tab names)",
         lambda: _ENV["player_tabs"], rebuild=True),
    Spec("recruit_tab", "text", "The tab new recruits are added to (no squads, everyone the lowest rank)",
         lambda: "[C] ANCILLARY", rebuild=True),
    Spec("unit_tabs", "map", "Tabs kept in rank order and role-synced, each = its Discord role. "
         "Format: Tab=Role; Tab=Role",
         lambda: "[C] ANCILLARY=Ancillary Company; [D] ROOK=Rook Detachment; [D] BASTION=Bastion Detachment",
         rebuild=True),
    Spec("squads", "squads", "Squads on each tab. Format: Tab=Squad,Squad; Tab=Squad,Squad",
         lambda: "[D] ROOK=Charlie,Delta; [D] BASTION=Alpha,Bravo; [U] VALKYRIE=Aether,Helios", rebuild=True),
    Spec("squad_role_format", "text", "Discord role name for a squad ({squad} = the squad's name)",
         lambda: "{squad} Squad"),
    Spec("ranks", "list", "Ranks from LOWEST to highest, comma-separated", lambda: "RCT, PVT, PFC, LCPL",
         rebuild=True),
    Spec("rank_requirements", "reqs", "Points needed to reach each rank (EP/TP/MP). Format: PVT=4/1/0; PFC=9/4/0",
         lambda: "PVT=4/1/0; PFC=9/4/0; LCPL=10/6/2"),
    Spec("first_promotion_note", "text", "Extra requirement shown for the first promotion",
         lambda: "Scouted + Exam (verify manually)"),
    Spec("rank_roles", "map", "Discord role for each rank. Format: RCT=Recruit; PVT=Private",
         lambda: "RCT=Recruit; PVT=Private; PFC=Private First Class; LCPL=Lance Corporal"),
    Spec("data_manager_role", "role", "Role that counts as Data Manager", lambda: _ENV["data_manager_role"]),
    Spec("staff_role", "role", "Role that counts as Staff", lambda: _ENV["staff_role"]),
    Spec("nco_role", "role", "Role that counts as NCO (can also change these settings)", lambda: _ENV["nco_role"]),
    Spec("promotion_channel", "channel", "Where promotions are announced", lambda: "1511781917693972601"),
    Spec("training_channel", "channel", "Channel hidden from training-banned players", lambda: "1475334069259735112"),
    Spec("training_log_channel", "channel", "Where training bans are posted", lambda: "1475334069259735113"),
    Spec("audit_channel", "channel", "Where every bot change and auto-scan result is posted",
         lambda: "", store="audit_channel_id"),
    Spec("scan_hours", "int", "How far back /scan looks, in hours", lambda: _ENV["scan_hours"]),
    Spec("scan_channels", "channels", "Only these channels may be scanned (empty = any)",
         lambda: _ENV["scan_channels"]),
    Spec("disabled_commands", "list", "Commands switched off in this server, comma-separated (e.g. say, purge)",
         lambda: "", rebuild=True),
    Spec("server_id", "int", "The server this bot belongs to (set automatically; 0 = any)", lambda: "0"),
    Spec("bot_nickname", "text", "The bot's name in this server (empty = its normal name)", lambda: ""),
    Spec("bot_avatar_url", "text", "Link to the bot's profile picture in this server", lambda: ""),
    Spec("bot_bio", "text", "The bot's About me in this server", lambda: ""),
    Spec("bot_status", "text", "online, idle, dnd (do not disturb) or invisible", lambda: "online"),
    Spec("bot_activity", "text", "What it shows it's doing, e.g. 'watching: the logs', 'playing: Roblox', "
         "'custom: Counting points' (empty = nothing)", lambda: ""),
]
PROFILE_KEYS = {"bot_nickname", "bot_avatar_url", "bot_bio"}
PRESENCE_KEYS = {"bot_status", "bot_activity"}
BY_KEY = {s.key: s for s in SPECS}

_values: dict[str, str] = {}   # raw text saved in the database


# ── parsing ──────────────────────────────────────────────────────────

def _id(text: str) -> int:
    m = re.search(r"\d{5,25}", text or "")
    return int(m.group()) if m else 0


def _pairs(text: str) -> list[tuple[str, str]]:
    out = []
    for part in (text or "").split(";"):
        if "=" in part:
            k, v = part.split("=", 1)
            if k.strip():
                out.append((k.strip(), v.strip()))
    return out


def parse(spec: Spec, raw: str):
    raw = (raw or "").strip()
    if spec.kind == "text":
        return raw
    if spec.kind == "int":
        return int(raw or 0)
    if spec.kind in ("channel", "role"):
        return _id(raw)
    if spec.kind == "list":
        return [x.strip() for x in raw.split(",") if x.strip()]
    if spec.kind == "channels":
        return [_id(x) for x in raw.split(",") if _id(x)]
    if spec.kind == "map":
        return dict(_pairs(raw))
    if spec.kind == "squads":
        return {k: [s.strip() for s in v.split(",") if s.strip()] for k, v in _pairs(raw)}
    if spec.kind == "reqs":
        reqs = {}
        for k, v in _pairs(raw):
            nums = [float(n) for n in re.findall(r"\d+(?:\.\d+)?", v)] + [0, 0, 0]
            reqs[k.upper()] = tuple(int(n) if n.is_integer() else n for n in nums[:3])
        return reqs
    raise ValueError(spec.kind)


def validate(key: str, raw: str) -> str | None:
    """Why *raw* isn't a valid value for *key*, or None if it's fine."""
    spec = BY_KEY[key]
    try:
        value = parse(spec, raw)
    except ValueError:
        return f"**{key}** needs a whole number."
    if spec.kind in ("channel", "role") and raw.strip() and not value:
        return f"**{key}** needs a {spec.kind} — mention it or paste its ID."
    if key == "ranks" and len(value) < 2:
        return "List at least two ranks, lowest first."
    if spec.kind in ("map", "squads", "reqs") and raw.strip() and not value:
        return f"Couldn't read that. Format: {spec.help.split('Format: ')[-1]}"
    if key == "bot_status" and raw.strip().lower() not in ("online", "idle", "dnd", "invisible"):
        return "Status must be online, idle, dnd or invisible."
    if key == "bot_avatar_url" and raw.strip() and not raw.strip().lower().startswith(("http://", "https://")):
        return "Paste a link starting with https:// (or upload with /setup → Bot profile)."
    if key == "bot_nickname" and len(raw.strip()) > 32:
        return "Nicknames can be at most 32 characters."
    return None


def raw(key: str) -> str:
    spec = BY_KEY[key]
    return _values.get(spec.db_key, spec.default())


def get(key: str):
    return parse(BY_KEY[key], raw(key))


def is_custom(key: str) -> bool:
    return BY_KEY[key].db_key in _values


# ── loading / saving ─────────────────────────────────────────────────

async def load() -> None:
    """Read every saved setting and apply them. Call at start-up."""
    from services import database_service as db
    _values.clear()
    for spec in SPECS:
        value = await db.get_setting(spec.db_key, None)
        if value is not None:
            _values[spec.db_key] = value
    apply()


async def save(key: str, value: str | None) -> None:
    """Set (or with None, reset to default) one setting, then apply everything."""
    from services import database_service as db
    spec = BY_KEY[key]
    await db.set_setting(spec.db_key, value)
    if value is None:
        _values.pop(spec.db_key, None)
    else:
        _values[spec.db_key] = value
    apply()


# ── pushing values into the bot ──────────────────────────────────────

def unit_key(tab: str) -> str:
    """"[D] ROOK" → "ROOK": a short name for a tab, used internally."""
    return re.sub(r"[^A-Z0-9]", "", re.sub(r"^\s*\[[^\]]*\]\s*", "", tab.upper())) or tab.upper()


def apply() -> None:
    """Push the current settings into config, sheets_service and role_service."""
    from services import role_service, sheets_service

    config.GOOGLE_SPREADSHEET_ID = get("spreadsheet_id")
    config.DETACHMENT_SHEETS = get("player_tabs")
    config.DATA_MANAGER_ROLE_ID = get("data_manager_role")
    config.STAFF_ROLE_ID = get("staff_role")
    config.NCO_ROLE_ID = get("nco_role")
    config.PROMOTION_CHANNEL_ID = get("promotion_channel")
    config.TRAINING_CHANNEL_ID = get("training_channel")
    config.TRAINING_BAN_LOG_CHANNEL_ID = get("training_log_channel")
    config.SCAN_HOURS = get("scan_hours") or 48
    config.ALLOWED_CHANNEL_IDS = get("scan_channels")
    config.DISABLED_COMMANDS = {c.lstrip("/").lower() for c in get("disabled_commands")}
    config.HOME_SERVER_ID = get("server_id")

    ranks = [r.upper() for r in get("ranks")]
    config.VALID_RANKS = set(ranks)
    sheets_service.RANK_ORDER.clear()
    sheets_service.RANK_ORDER.update({r: i for i, r in enumerate(reversed(ranks))})
    reqs = get("rank_requirements")
    sheets_service.RANK_REQUIREMENTS.clear()
    for i, rank in enumerate(ranks[1:], start=1):
        ep, tp, mp = reqs.get(rank, (0, 0, 0))
        sheets_service.RANK_REQUIREMENTS[rank] = {
            "from": ranks[i - 1], "ep": ep, "tp": tp, "mp": mp,
            "extra": (get("first_promotion_note") or None) if i == 1 else None,
        }

    recruit_tab = get("recruit_tab")
    sheets_service.RECRUIT_TAB[0] = recruit_tab
    units = get("unit_tabs")
    sheets_service.UNIT_TABS.clear()
    sheets_service.UNIT_TABS.update({tab: unit_key(tab) for tab in units})

    default_cols = {"Charlie": 6, "Delta": 15, "Alpha": 6, "Bravo": 15, "Aether": 6, "Helios": 15}
    sheets_service.SUBDIVISION_MAP.clear()
    for tab, squads in get("squads").items():
        sheets_service.SUBDIVISION_MAP[tab] = {s: default_cols.get(s) for s in squads}

    fmt = get("squad_role_format") or "{squad}"
    role_service.RANK_ROLES.clear()
    role_service.RANK_ROLES.update({k.upper(): v for k, v in get("rank_roles").items()})
    role_service.UNIT_ROLES.clear()
    role_service.UNIT_ROLES.update({unit_key(tab): role for tab, role in units.items() if role})
    role_service.SQUAD_ROLES.clear()
    for tab, squads in get("squads").items():
        if unit_key(tab) in role_service.UNIT_ROLES:
            for s in squads:
                role_service.SQUAD_ROLES[s] = fmt.replace("{squad}", s)
    role_service.MANAGED.clear()
    role_service.MANAGED.update(set(role_service.RANK_ROLES.values()) | set(role_service.UNIT_ROLES.values())
                                | set(role_service.SQUAD_ROLES.values()))
    role_service.RANK_LADDER[:] = [role_service.RANK_ROLES[r] for r in ranks if r in role_service.RANK_ROLES]


def display(key: str, guild=None) -> str:
    """A setting's current value, readable (roles and channels by name)."""
    spec = BY_KEY[key]
    value = get(key)
    if spec.kind == "channel":
        return f"<#{value}>" if value else "—"
    if spec.kind == "role":
        return f"<@&{value}>" if value else "—"
    if spec.kind == "channels":
        return ", ".join(f"<#{c}>" for c in value) or "any"
    if spec.kind == "reqs":
        return "; ".join(f"{k} = {e:g} EP / {t:g} TP / {m:g} MP" for k, (e, t, m) in value.items()) or "—"
    if spec.kind == "squads":
        return "; ".join(f"{k}: {', '.join(v)}" for k, v in value.items()) or "—"
    if spec.kind == "map":
        return "; ".join(f"{k} → {v}" for k, v in value.items()) or "—"
    if spec.kind == "list":
        return ", ".join(value) or "—"
    return str(value) if value not in ("", None) else "—"
