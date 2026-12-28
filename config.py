"""
Configuration module — loads all settings from environment variables.
Never hard-code secrets or IDs here.
"""

import os
from dotenv import load_dotenv

load_dotenv()


def _int_env(name: str, default: int = 0) -> int:
    """Read an int env var; treat blank values (allowed on Railway) as unset."""
    raw = (os.getenv(name) or "").strip()
    return int(raw) if raw else default

# ── Discord ──────────────────────────────────────────────────────────
DISCORD_TOKEN = os.getenv("DISCORD_TOKEN", "")
DATA_MANAGER_ROLE_ID = _int_env("DATA_MANAGER_ROLE_ID")
STAFF_ROLE_ID = _int_env("STAFF_ROLE_ID")
NCO_ROLE_ID = _int_env("NCO_ROLE_ID")

# Optional: restrict which channels can be scanned (comma-separated IDs)
# Leave empty to allow any channel the bot can read.
ALLOWED_CHANNEL_IDS_RAW = os.getenv("ALLOWED_CHANNEL_IDS", "")
ALLOWED_CHANNEL_IDS: list[int] = (
    [int(cid.strip()) for cid in ALLOWED_CHANNEL_IDS_RAW.split(",") if cid.strip()]
    if ALLOWED_CHANNEL_IDS_RAW
    else []
)

# ── Google Sheets ────────────────────────────────────────────────────
GOOGLE_SPREADSHEET_ID = os.getenv("GOOGLE_SPREADSHEET_ID", "")
GOOGLE_SERVICE_ACCOUNT_FILE = os.getenv("GOOGLE_SERVICE_ACCOUNT_FILE", "service_account.json")
# If the JSON is supplied directly as an env var (for cloud hosts):
GOOGLE_SERVICE_ACCOUNT_JSON = os.getenv("GOOGLE_SERVICE_ACCOUNT_JSON", "")

# Player tabs to search (comma-separated in env).
# Default covers every player tab; tabs that don't exist are simply skipped.
_DEFAULT_SHEETS = (
    "[D] ROOK,[D] BASTION,[C] ANCILLARY,[S] PEACEKEEPER,[U] MEDICAL,[U] RESEARCH,"
    "[U] CANNONEER,[U] VALKYRIE,COMMAND,J. COMMAND,QUARTERMASTER,DEVICE WIELDERS"
)
_SHEETS_RAW = (os.getenv("PLAYER_SHEETS") or "").strip() or _DEFAULT_SHEETS
DETACHMENT_SHEETS: list[str] = [s.strip() for s in _SHEETS_RAW.split(",") if s.strip()]

# ── Channels and switches (changeable per bot with /settings) ────────
PROMOTION_CHANNEL_ID = _int_env("PROMOTION_CHANNEL_ID", 1511781917693972601)
TRAINING_CHANNEL_ID = _int_env("TRAINING_CHANNEL_ID", 1475334069259735112)
TRAINING_BAN_LOG_CHANNEL_ID = _int_env("TRAINING_BAN_LOG_CHANNEL_ID", 1475334069259735113)
DISABLED_COMMANDS: set[str] = set()
HOME_SERVER_ID = 0   # the server this bot belongs to; 0 = not set yet

# ── Scan settings ────────────────────────────────────────────────────
SCAN_HOURS = _int_env("SCAN_HOURS", 48)

# ── Database ─────────────────────────────────────────────────────────
# On Railway with a volume attached, keep the SQLite file on the volume so it
# survives redeploys (RAILWAY_VOLUME_MOUNT_PATH is set by Railway).
_VOLUME = (os.getenv("RAILWAY_VOLUME_MOUNT_PATH") or "").strip()
_DEFAULT_DB = f"sqlite+aiosqlite:///{_VOLUME.rstrip('/')}/bot.db" if _VOLUME else "sqlite+aiosqlite:///./data/bot.db"
DATABASE_URL = (os.getenv("DATABASE_URL") or "").strip() or _DEFAULT_DB
# Railway/Heroku hand out plain postgres:// URLs; the bot needs the async driver.
for _prefix in ("postgres://", "postgresql://"):
    if DATABASE_URL.startswith(_prefix):
        DATABASE_URL = "postgresql+asyncpg://" + DATABASE_URL[len(_prefix):]
        break


BACKUP_DB_NOTE = ""   # set when the main database refused and the bot fell back to its own file


def storage_status() -> tuple[bool, str]:
    """(survives redeploys?, plain description) — shown by /sheetcheck and logged at start-up."""
    if BACKUP_DB_NOTE:
        return False, BACKUP_DB_NOTE
    if DATABASE_URL.startswith("postgresql"):
        return True, "Postgres database — survives redeploys ✅"
    on_railway = bool(os.getenv("RAILWAY_ENVIRONMENT") or os.getenv("RAILWAY_PROJECT_ID"))
    if _VOLUME and _VOLUME in DATABASE_URL:
        return True, f"SQLite on the Railway volume ({_VOLUME}) — survives redeploys ✅"
    if on_railway:
        return False, ("SQLite with NO Railway volume — the bot's memory (counted logs, rank locks, "
                       "training bans, DM leaderboard) is wiped on every redeploy ⚠️")
    return True, "SQLite file (local)"

# ── Valid game constants ─────────────────────────────────────────────
VALID_RANKS = {"RCT", "PVT", "PFC", "LCPL"}
