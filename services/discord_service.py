"""
Core scan logic — called by the /scan slash command.
Orchestrates: message fetch → parse → sheet lookup → update → record.
"""

from __future__ import annotations

import difflib
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone

import discord

import config
from models.player import ParsedLog, ScanIssue, ScanResult
from parser.log_parser import parse_log, parse_logs
from parser.names import clean_name, name_key
from services import database_service as db
from services import sheets_service as sheets

logger = logging.getLogger("bot.scan")

# ── Blacklisted players (case-insensitive) ───────────────────────
BLACKLISTED_USERNAMES: set[str] = set()
BLACKLISTED_LORE_NAMES: set[str] = set()

# ── Max stats per log entry ──────────────────────────────────────
MAX_STAT_PER_LOG = 5


def _name_key(text: str) -> str:
    """Lowercase and drop accents, so "Förscher" and "Forscher" compare equal."""
    text = unicodedata.normalize("NFKD", text)
    return "".join(c for c in text if not unicodedata.combining(c)).casefold()


def lore_matches(log_lore: str, sheet_lore: str) -> bool:
    """
    Loose check that the lore name in a log belongs to the sheet's player.
    The username already matched, so this only catches clearly different
    names. Accepts spacing/accent differences, small typos, a middle name
    added or left out, first or last name only, and short forms (Vast → Vastku).
    """
    log_words = re.findall(r"\w+", _name_key(log_lore))
    sheet_words = re.findall(r"\w+", _name_key(sheet_lore))
    if not log_words or not sheet_words:
        return True
    log_c, sheet_c = "".join(log_words), "".join(sheet_words)
    if log_c == sheet_c:
        return True
    short, long = sorted((log_c, sheet_c), key=len)
    if len(short) >= 3 and long.startswith(short):
        return True
    if set(log_words) <= set(sheet_words) or set(sheet_words) <= set(log_words):
        return True
    return difflib.SequenceMatcher(None, log_c, sheet_c).ratio() >= 0.85


def _username_options(username: str) -> list[str]:
    """
    Names to try for a log's username, best guess first.

    People sometimes paste their whole Discord nickname ("Lore Name | Username"),
    add their lore name in brackets ("Smaxhy (Jessica)"), or use a dash
    ("Smaxhy - Jessica"). Try the whole thing, then each part.
    """
    options = [username]

    def add(name: str) -> None:
        name = clean_name(name)
        if name and name_key(name) not in {name_key(o) for o in options}:
            options.append(name)

    if "|" in username:
        options = []  # the whole "A | B" string is never a real username
        for part in reversed(username.split("|")):
            add(part)
    bracket = re.match(r"^(.*?)\s*[(\[](.*?)[)\]]\s*$", username)
    if bracket:
        add(bracket.group(1))  # bracket usually holds the lore name — don't search it as a username
    if re.search(r"\s[-–—/]\s", username):
        for part in re.split(r"\s[-–—/]\s", username):
            add(part)
    return options or [username]


def _extract_text(message: discord.Message) -> str:
    """
    Get all readable text from a message:
    - Regular message content
    - Embed descriptions
    - Embed field names and values
    """
    parts = []

    # Regular text content. A pinged player shows up as "<@123>" in the raw
    # text, so swap each ping for that member's server nickname.
    if message.content:
        content = message.content
        for user in getattr(message, "mentions", None) or []:
            name = getattr(user, "display_name", None) or getattr(user, "name", "")
            if name:
                content = re.sub(rf"<@!?{user.id}>", lambda _m, n=name: n, content)
        parts.append(content)

    # Embeds (some bots post logs as embeds)
    for embed in message.embeds:
        if embed.description:
            parts.append(embed.description)
        for field in embed.fields:
            if field.name and field.value:
                parts.append(f"{field.name}: {field.value}")

    return "\n".join(parts)


DONE, FLAG = "✅", "⚠️"

# Words that mean a message is meant to be a log, even if it can't be parsed
_LOG_WORDS = re.compile(r"\b(ep|tp|mp|username|user\s*name|lore\s*name|ign)\b|\d+\s*(ep|tp|mp)\b", re.IGNORECASE)


def _flag(result, message, kind: str, text: str) -> None:
    """Record a problem: as a line (flagged_messages) and grouped by kind for the report."""
    result.flagged_messages.append(text)
    result.flags.append({"kind": kind, "text": text, "message_id": getattr(message, "id", None),
                         "link": getattr(message, "jump_url", "") if message is not None else ""})


def _looks_like_log(text: str) -> bool:
    return bool(_LOG_WORDS.search(text or ""))


def _reacted(message, emoji: str) -> bool:
    """Has the bot itself put *emoji* on this message?"""
    return any(getattr(r, "me", False) and str(r.emoji) == emoji
               for r in (getattr(message, "reactions", None) or []))


async def _mark(message, emoji: str, bot_member) -> None:
    """Leave ✅ (all counted) or ⚠️ (something flagged) on a log; never fails the scan."""
    other = FLAG if emoji == DONE else DONE
    try:
        if not _reacted(message, emoji) and hasattr(message, "add_reaction"):
            await message.add_reaction(emoji)
        if _reacted(message, other) and bot_member is not None and hasattr(message, "remove_reaction"):
            await message.remove_reaction(other, bot_member)
    except discord.HTTPException:
        logger.warning("Couldn't react to message %s (missing Add Reactions?).", getattr(message, "id", "?"))


async def _check_player(parsed, message, channel, dm_user, excluded_names, force, cache, result, scan_id):
    """
    Run one player of a log through every check. Returns "flag" (needs a
    human), "done" (already handled / skipped), or (player, key) to credit.
    """
    logger.info("Parsed log: user='%s', lore='%s', EP=%s TP=%s MP=%s (msg %s)",
                parsed.username, parsed.lore_name, parsed.ep, parsed.tp, parsed.mp, message.id)

    name_options = _username_options(parsed.username)
    option_keys = {name_key(n) for n in name_options}
    key = name_key(parsed.username)

    # ── Blacklist check ──────────────────────────────────────
    if option_keys & BLACKLISTED_USERNAMES:
        return "done"
    if parsed.lore_name and name_key(parsed.lore_name) in BLACKLISTED_LORE_NAMES:
        return "done"

    # ── Exclude check (per-scan exclusion) ─────────────────
    if excluded_names:
        if option_keys & excluded_names:
            _flag(result, message, "excluded", f"⏭️ **{parsed.username}** excluded from this scan.")
            return "flag"
        if parsed.lore_name and name_key(parsed.lore_name) in excluded_names:
            _flag(result, message, "excluded", f"⏭️ **{parsed.lore_name}** excluded from this scan.")
            return "flag"

    # ── Stat limit check ─────────────────────────────────────
    over_limit = [f"{label}: {value}" for label, value in (("EP", parsed.ep), ("TP", parsed.tp), ("MP", parsed.mp))
                  if abs(value) > MAX_STAT_PER_LOG]
    if over_limit:
        result.invalid_logs += 1
        _flag(result, message, "over_limit",
            f"🚫 **{parsed.username}** — Rejected: {', '.join(over_limit)} exceeds "
            f"the max of {MAX_STAT_PER_LOG} per log. Please alert an NCO."
        )
        return "flag"

    result.valid_logs += 1

    # ── Duplicate check (per player in this message) ─────────
    status = await db.entry_status(message.id, key)
    if status == "success" or (status and not force):
        result.already_processed += 1
        return "done" if status == "success" else "held"
    if status:  # force: re-check a player skipped for a rank lock / training ban
        await db.delete_entry(message.id, key)

    # ── Find player in sheets (pass lore name for disambiguation) ──
    try:
        player = None
        for name in name_options:
            player = await sheets.find_player(name, parsed.lore_name, cache=cache)
            if player is not None:
                if name != parsed.username:
                    logger.info("  Matched '%s' using '%s'", parsed.username, name)
                    parsed.username = name
                break
    except Exception as exc:
        logger.exception("Sheets error while looking up '%s'.", parsed.username)
        result.errors += 1
        _flag(result, message, "error", f"⚠️ Google Sheets error for **{parsed.username}**: {exc}")
        return "flag"

    if player is None:
        result.players_not_found += 1
        try:
            close = await sheets.suggest_usernames(parsed.username, cache=cache)
        except Exception:
            close = []
        hint = (" — closest on sheet: " + ", ".join(f"**{n}**" for n in close)) if close else ""
        _flag(result, message, "not_found", f"❌ Player not found — Username: **{parsed.username}**{hint}")
        result.issues.append(ScanIssue(
            kind="not_found", username=parsed.username, lore_name=parsed.lore_name,
            message_id=message.id, jump_url=getattr(message, "jump_url", ""), suggestions=close,
        ))
        return "flag"

    async def skipped(status_name: str) -> str:
        await db.record_entry(
            message_id=message.id, channel_id=channel.id, scan_id=scan_id, player_key=key,
            username=player.username, lore_name=parsed.lore_name, sheet_name=player.sheet_name,
            ep=0, tp=0, mp=0, status=status_name, dm_id=dm_user.id, dm_name=str(dm_user),
        )
        return "held"  # not credited on purpose — keep the log so it can be re-checked later

    # ── Ranklock / training ban — recorded so the log isn't flagged again ──
    lock = await db.is_ranklocked(player.username)
    if lock:
        _flag(result, message, "held",
            f"🔒 **{parsed.username}** is rank-locked" + (f" ({lock.reason})" if lock.reason else "")
            + " — EP/TP/MP skipped."
        )
        return await skipped("skipped_ranklocked")

    tban = await db.is_trainingbanned(player.username)
    if tban:
        _flag(result, message, "held",
            f"🚫 **{parsed.username}** is training banned" + (f" ({tban.reason})" if tban.reason else "")
            + " — EP/TP/MP skipped."
        )
        return await skipped("skipped_trainingban")

    # ── Lore name validation (accepts partial/first-name matches) ──
    if parsed.lore_name and player.lore_name and not lore_matches(parsed.lore_name, player.lore_name):
        result.lore_mismatches += 1
        _flag(result, message, "lore",
            f"⚠️ Lore mismatch for **{parsed.username}** — "
            f"Sheet: *{player.lore_name}* / Log: *{parsed.lore_name}*"
        )
        result.issues.append(ScanIssue(
            kind="lore_mismatch", username=parsed.username, lore_name=parsed.lore_name,
            message_id=message.id, jump_url=getattr(message, "jump_url", ""), player=player,
        ))
        return "flag"

    if player.rank and player.rank.upper() not in config.VALID_RANKS:
        logger.warning("Player %s has unexpected rank '%s' in sheet '%s'.",
                       player.username, player.rank, player.sheet_name)
    return (player, key)


LOG_ALERT_KEY = "log_alert"
DEFAULT_LOG_ALERT = {"max": 10, "hours": 24}   # a heads-up only — points are never blocked
_alerted: dict[str, int] = {}   # player → how many logs they had when we last warned


async def log_alert_settings() -> dict:
    import json
    try:
        return {**DEFAULT_LOG_ALERT, **json.loads(await db.get_setting(LOG_ALERT_KEY, "{}") or "{}")}
    except ValueError:
        return dict(DEFAULT_LOG_ALERT)


async def check_log_alerts(usernames: list[str]) -> list[str]:
    """
    Post a big 🚨 heads-up to the audit channel for players with more logs
    counted in the window than the alert level (default: more than 10 in 24
    hours). Busy event days are normal, so nothing is blocked — it's just so
    staff notice. A player is only flagged again if their count goes up.
    """
    cfg = await log_alert_settings()
    if not cfg.get("max"):
        return []
    since = datetime.now(timezone.utc) - timedelta(hours=cfg["hours"])
    posted = []
    for name in usernames:
        credits = await db.credits_since(since, name)
        count = len(credits)
        if count <= cfg["max"] or count <= _alerted.get(name.lower(), 0):
            continue
        _alerted[name.lower()] = count
        ep = sum(c["ep"] for c in credits)
        tp = sum(c["tp"] for c in credits)
        mp = sum(c["mp"] for c in credits)
        dms = sorted({c["dm"] for c in credits})
        text = (f"# 🚨 High log activity\n"
                f"**{name}** has had **{count} logs** counted in the last **{cfg['hours']}h** "
                f"(alert level: {cfg['max']})\n"
                f"> EP +{ep:g} · TP +{tp:g} · MP +{mp:g}\n"
                f"> Scanned by: {', '.join(dms)}\n"
                f"-# Just a heads-up — nothing was blocked. Details: `/logcount username:{name}`")
        await db.audit(text)
        posted.append(text)
    return posted


async def run_scan(
    channel: discord.TextChannel,
    dm_user: discord.Member,
    excluded_names: set[str] | None = None,
    force: bool = False,
) -> ScanResult:
    """
    Scan *channel* for logs in the last SCAN_HOURS, update sheets,
    and return an aggregated ScanResult for the summary embed.
    """
    result = ScanResult(channel_name=channel.name)
    cutoff = datetime.now(timezone.utc) - timedelta(hours=config.SCAN_HOURS)

    # Create audit record
    scan_id = await db.create_scan_record(
        dm_id=dm_user.id,
        dm_name=str(dm_user),
        channel_id=channel.id,
        channel_name=channel.name,
    )

    players_touched: set[str] = set()

    # Read each player tab once for the whole scan instead of once per log
    cache = sheets.SheetCache()
    for tab, exc in (await cache.preload()).items():
        result.errors += 1
        _flag(result, None, "error",
              f"⚠️ Could not read sheet **{tab}**: {exc} — players on it will show as not found.")

    # Players that passed every check; their points are written in one batch at the end
    pending: list[tuple[discord.Message, ParsedLog, object, str]] = []
    messages: dict[int, dict] = {}   # message id → {"message", "flagged", "new"}

    async for message in channel.history(after=cutoff, oldest_first=True, limit=None):
        result.messages_checked += 1

        # Skip bot messages
        if message.author.bot:
            continue

        # Extract text from content + embeds
        full_text = _extract_text(message)
        if not full_text:
            continue

        logs = parse_logs(full_text)
        if not logs:
            # Looks like a log but couldn't be read → say so instead of skipping it silently
            if _looks_like_log(full_text) and not _reacted(message, DONE):
                preview = " ".join(full_text.split())[:80]
                line = f"❓ Couldn't read this log: “{preview}”"
                result.unreadable += 1
                _flag(result, message, "unreadable", line)
                messages[message.id] = {"message": message, "flagged": True, "held": False, "new": 0,
                                        "lines": [line]}
            continue

        # A ✅ from the bot means every player in this log was already handled —
        # this holds even if the bot's database was reset by a redeploy.
        if not force and _reacted(message, DONE):
            result.valid_logs += len(logs)
            result.already_processed += len(logs)
            if not await db.message_has_skips(message.id):
                result.deletable.append(message)
            continue

        state = messages.setdefault(message.id, {"message": message, "flagged": False, "held": False, "new": 0,
                                                 "lines": []})
        before = len(result.flagged_messages)
        for parsed in logs:
            outcome = await _check_player(parsed, message, channel, dm_user, excluded_names, force,
                                          cache, result, scan_id)
            if outcome == "flag":
                state["flagged"] = True
            elif outcome == "held":
                state["held"] = True
            elif isinstance(outcome, tuple):
                pending.append((message, parsed, outcome[0], outcome[1]))
        state["lines"] += result.flagged_messages[before:]

    # ── Update Google Sheets (one read + one write per tab) ─────
    errors = await sheets.apply_stat_changes(
        [(player, parsed.ep, parsed.tp, parsed.mp) for _, parsed, player, _ in pending]
    )

    for (message, parsed, player, key), exc in zip(pending, errors):
        state = messages[message.id]
        if exc is not None:
            logger.error("Failed to update sheets for '%s': %s", parsed.username, exc)
            result.errors += 1
            line = f"⚠️ Sheet update failed for **{parsed.username}**: {exc}"
            _flag(result, message, "error", line)
            state["lines"].append(line)
            state["flagged"] = True
            continue

        recorded = await db.record_entry(
            message_id=message.id, channel_id=channel.id, scan_id=scan_id, player_key=key,
            username=player.username, lore_name=parsed.lore_name, sheet_name=player.sheet_name,
            ep=parsed.ep, tp=parsed.tp, mp=parsed.mp, status="success",
            dm_id=dm_user.id, dm_name=str(dm_user),
        )
        if not recorded:
            logger.warning("Message %s / %s already recorded — skipping.", message.id, key)
            result.already_processed += 1
            continue

        state["new"] += 1
        result.credited_players.append(player.username)
        result.credit_rows.append({"username": player.username, "ep": parsed.ep, "tp": parsed.tp,
                                   "mp": parsed.mp, "message_id": message.id,
                                   "link": getattr(message, "jump_url", "")})
        result.credited.append(f"**{player.username}** " + " ".join(
            f"+{v:g} {k}" for k, v in (("EP", parsed.ep), ("TP", parsed.tp), ("MP", parsed.mp)) if v) or "+0")
        result.new_processed += 1
        result.ep_added += parsed.ep
        result.tp_added += parsed.tp
        result.mp_added += parsed.mp
        players_touched.add(parsed.username.lower())

    # ── DM credit (one per log message) and ✅ / ⚠️ on each log ──
    bot_member = getattr(getattr(channel, "guild", None), "me", None)
    for state in messages.values():
        if state["new"] and not getattr(dm_user, "bot", False):
            await db.increment_dm_score(dm_user.id, str(dm_user), logs=1)
        if state["flagged"] and not _reacted(state["message"], FLAG):
            result.new_flags += 1
            result.new_flag_ids.append(state["message"].id)
            link = getattr(state["message"], "jump_url", "")
            result.new_flag_lines += [line + (f" — {link}" if link else "") for line in state["lines"]]
        await _mark(state["message"], FLAG if state["flagged"] else DONE, bot_member)
        if not state["flagged"] and not state["held"]:
            result.deletable.append(state["message"])

    result.players_updated = len(players_touched)

    # 🚨 Anyone credited now who has had too many logs counted recently?
    try:
        await check_log_alerts(sorted(set(result.credited_players)))
    except Exception:
        logger.exception("Log alert check failed.")

    # Finalise scan audit (automatic scans by the bot don't go on the DM leaderboard)
    if not getattr(dm_user, "bot", False):
        await db.increment_dm_scans(dm_user.id, str(dm_user))
    await db.finish_scan_record(
        scan_id,
        messages_checked=result.messages_checked,
        logs_found=result.valid_logs,
        logs_processed=result.new_processed,
        already_processed=result.already_processed,
        players_updated=result.players_updated,
        players_not_found=result.players_not_found,
        invalid_logs=result.invalid_logs,
        lore_mismatches=result.lore_mismatches,
        errors=result.errors,
        ep_total=result.ep_added,
        tp_total=result.tp_added,
        mp_total=result.mp_added,
    )

    return result
