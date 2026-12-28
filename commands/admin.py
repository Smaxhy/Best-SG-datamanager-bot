"""
/setaudit [channel]          — post every sheet change the bot makes to a staff channel (empty = off)
/autoscan add channel every [report_channel] — scan a log channel automatically
                              (every 10 min … 24 h); results go to report_channel or the audit channel
/autoscan remove channel
/autoscan list               — channels, timing, and what the last run did (or why it failed)
/autoscan run channel        — run it now and see the result straight away
/logalert max hours           — big heads-up in the audit channel when a player gets more than `max`
                                logs counted within `hours` (default 10 in 24h; max 0 = off).
                                Nothing is ever blocked.

With delete_counted (on by default) logs that were fully counted (✅) are
deleted after each auto-scan. Logs that went wrong (⚠️) or had someone skipped
for a rank lock / training ban are kept.

Staff/NCO only. An auto-scan only posts when logs were newly counted or newly
flagged, so a frequent scan doesn't repeat itself. Logs counted by an automatic
scan don't add to anyone's DM leaderboard score.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

import config
from commands.scan import _scans_running, chunk_lines
from services import database_service as db
from services.discord_service import run_scan
from services.scan_report import breakdown

logger = logging.getLogger("bot.cmd.admin")

AUDIT_KEY = "audit_channel_id"
AUTOSCAN_KEY = "autoscan"


def _staff(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in getattr(interaction.user, "roles", [])}
    return config.STAFF_ROLE_ID in role_ids or config.NCO_ROLE_ID in role_ids


# The auto-scan list, kept in memory after the first read. The 5-minute check reads
# this copy, so the database is only woken up when an auto-scan is actually due —
# free database plans (e.g. Neon) charge for every minute the database is awake.
_autoscan_cache: dict | None = None


def forget_cache() -> None:
    global _autoscan_cache
    _autoscan_cache = None


async def load_autoscans() -> dict[str, dict]:
    global _autoscan_cache
    if _autoscan_cache is None:
        try:
            _autoscan_cache = json.loads(await db.get_setting(AUTOSCAN_KEY, "{}")) or {}
        except ValueError:
            _autoscan_cache = {}
    return json.loads(json.dumps(_autoscan_cache))   # a copy: callers may change it


async def save_autoscans(data: dict) -> None:
    global _autoscan_cache
    await db.set_setting(AUTOSCAN_KEY, json.dumps(data) if data else None)
    _autoscan_cache = json.loads(json.dumps(data or {}))


def install_audit_hook(bot: discord.Client) -> None:
    """Route db.audit() / every logged command to the audit channel, if one is set."""
    async def post(text: str) -> None:
        cid = int(await db.get_setting(AUDIT_KEY, "0") or 0)
        channel = bot.get_channel(cid) if cid else None
        if channel is not None:
            await channel.send(text[:1900], allowed_mentions=discord.AllowedMentions.none())
    db.audit_hook = post


INTERVALS = [  # (label, minutes)
    ("10 minutes", 10), ("20 minutes", 20), ("30 minutes", 30), ("1 hour", 60), ("2 hours", 120),
    ("3 hours", 180), ("6 hours", 360), ("12 hours", 720), ("24 hours", 1440),
]


def interval_minutes(cfg: dict) -> int:
    """Older entries were saved in hours."""
    return int(cfg.get("minutes") or cfg.get("hours", 6) * 60)


def interval_label(minutes: int) -> str:
    if minutes % 60:
        return f"{minutes} min"
    return f"{minutes // 60}h"


async def delete_counted(channel, messages) -> int:
    """Delete fully counted logs. Bulk delete first, one by one if that fails. Returns how many went."""
    deleted = 0
    for i in range(0, len(messages), 100):
        batch = messages[i:i + 100]
        try:
            if hasattr(channel, "delete_messages"):  # handles a single message too
                await channel.delete_messages(batch)
                deleted += len(batch)
                continue
        except discord.HTTPException:
            logger.warning("Bulk delete failed in #%s; deleting one by one.", getattr(channel, "name", "?"))
        for message in batch:
            try:
                await message.delete()
                deleted += 1
            except discord.NotFound:
                deleted += 1  # already gone
            except discord.HTTPException:
                logger.warning("Couldn't delete log %s (missing Manage Messages?).", getattr(message, "id", "?"))
    return deleted


def report_lines(channel_name: str, result, deleted: int = 0) -> list[str]:
    """
    Everything an auto-scan did, as the same clean breakdown /scan uses —
    only logs credited or flagged for the first time, plus deletions.
    Empty when the run changed nothing (so a 10-minute scan isn't noisy).
    """
    if not (result.credit_rows or result.new_flag_ids or deleted):
        return []
    lines = breakdown(result, only_new=True)
    if deleted:
        lines += ["", f"🗑️ **Deleted {deleted} counted log(s)**"]
    return lines


def summary(channel_name: str, result, deleted: int = 0) -> str | None:
    """The report as one string, or None if there's nothing to say."""
    lines = report_lines(channel_name, result, deleted)
    return "\n".join([f"🤖 Auto-scan **#{channel_name}**"] + lines) if lines else None


def status_text(result, deleted: int) -> str:
    """One line for /autoscan list: what the last run did."""
    parts = []
    if result.credit_rows:
        parts.append(f"credited {len(result.credit_rows)}")
    if result.new_flag_ids:
        parts.append(f"{len(result.new_flag_ids)} new to look at")
    if deleted:
        parts.append(f"deleted {deleted}")
    return ", ".join(parts) or "nothing new"


async def _find_channel(bot, cid: int):
    channel = bot.get_channel(cid)
    if channel is None and hasattr(bot, "fetch_channel"):
        try:
            channel = await bot.fetch_channel(cid)
        except discord.HTTPException:
            channel = None
    return channel


async def run_autoscan(bot: discord.Client, cid: str, cfg: dict) -> tuple[str, list[str], object]:
    """
    Run one channel's auto-scan and post what it did. Returns
    (status for /autoscan list, report lines, scan result or None).
    """
    channel = await _find_channel(bot, int(cid))
    if channel is None:
        msg = f"⚠️ Auto-scan can't see <#{cid}> — check the bot can view that channel."
        await db.audit(msg)
        return "can't see the channel", [msg], None
    if int(cid) in _scans_running:
        return "skipped — a scan of it was already running", [], None
    _scans_running.add(int(cid))
    try:
        result = await run_scan(channel, bot.user)
        deleted = await delete_counted(channel, result.deletable) if cfg.get("delete") else 0
        lines = report_lines(channel.name, result, deleted)
        if lines:
            # Everything goes to the audit channel; the report channel (if set) gets a copy
            chunks = chunk_lines(f"🤖 Auto-scan **#{channel.name}**", lines, limit=1900)
            for chunk in chunks:
                await db.audit(chunk)
            report = await _find_channel(bot, int(cfg["report"])) if cfg.get("report") else None
            audit_id = int(await db.get_setting(AUDIT_KEY, "0") or 0)
            if report is not None and getattr(report, "id", None) != audit_id:
                for chunk in chunks:
                    await report.send(chunk, allowed_mentions=discord.AllowedMentions.none())
        return status_text(result, deleted), lines, result
    except Exception as exc:
        logger.exception("Auto-scan of %s failed.", cid)
        msg = f"💥 Auto-scan of <#{cid}> failed: {type(exc).__name__}: {str(exc)[:300]}"
        await db.audit(msg)
        return f"failed — {type(exc).__name__}: {str(exc)[:120]}", [msg], None
    finally:
        _scans_running.discard(int(cid))


async def _record_run(cid: str, now: datetime, status: str) -> None:
    """Save when a channel last ran and how it went — re-reading the settings first,
    so a channel removed or changed while the scan ran isn't brought back."""
    data = await load_autoscans()
    if cid in data:
        data[cid]["last"] = now.isoformat()
        data[cid]["status"] = status
        await save_autoscans(data)


async def run_due_autoscans(bot: discord.Client, now: datetime | None = None) -> int:
    """Scan every auto-scan channel whose time has come. Returns how many ran."""
    now = now or datetime.now(timezone.utc)
    ran = 0
    for cid, cfg in list((await load_autoscans()).items()):
        last = datetime.fromisoformat(cfg["last"]) if cfg.get("last") else None
        # 2-minute slack: the check runs every 5 minutes, so "20 min" shouldn't slip to 25
        if last and now - last < timedelta(minutes=interval_minutes(cfg) - 2):
            continue
        cfg = (await load_autoscans()).get(cid)   # may have changed while an earlier channel ran
        if cfg is None:
            continue
        status, _, result = await run_autoscan(bot, cid, cfg)
        if result is not None:
            ran += 1
        await _record_run(cid, now, status)
    return ran


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="setaudit", description="Post every sheet change the bot makes to a channel (leave empty to turn off)")
    @app_commands.describe(channel="Staff channel for the audit log — leave empty to turn it off")
    async def setaudit_command(interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        from services import settings_service
        await settings_service.save("audit_channel", str(channel.id) if channel else None)
        await interaction.response.send_message(
            f"📝 Audit log will be posted in {channel.mention}." if channel else "📝 Audit log turned off.",
            ephemeral=True)
        if channel:
            await db.audit(f"📝 Audit log started here by **{interaction.user}**.")

    group = app_commands.Group(name="autoscan", description="Scan log channels automatically (Staff/NCO)")

    @group.command(name="add", description="Scan a log channel automatically, as often as you choose")
    @app_commands.describe(
        channel="Log channel to scan",
        every="How often to scan it",
        report_channel="(Optional) Also post results here — they always go to the audit channel",
        delete_counted="Delete logs once they're fully counted (✅); logs that went wrong are kept",
    )
    @app_commands.choices(every=[app_commands.Choice(name=label, value=mins) for label, mins in INTERVALS])
    async def autoscan_add(interaction: discord.Interaction, channel: discord.TextChannel,
                           every: app_commands.Choice[int],
                           report_channel: discord.TextChannel | None = None,
                           delete_counted: bool = True):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        data = await load_autoscans()
        entry = {"minutes": every.value, "last": data.get(str(channel.id), {}).get("last"), "delete": delete_counted}
        if report_channel:
            entry["report"] = str(report_channel.id)
        data[str(channel.id)] = entry
        await save_autoscans(data)
        audit_on = bool(int(await db.get_setting(AUDIT_KEY, "0") or 0))
        await interaction.response.send_message(
            f"🤖 {channel.mention} will be scanned every **{every.name}**."
            + (" Counted logs (✅) will be deleted; logs that went wrong are kept." if delete_counted else "")
            + (" Everything it does is logged in the audit channel" if audit_on else "")
            + (f" and {report_channel.mention}." if report_channel and audit_on else
               f" Results go to {report_channel.mention}." if report_channel else "." if audit_on else "")
            + ("" if audit_on else "\n⚠️ No audit channel set — use `/setaudit` so everything it does is logged."),
            ephemeral=True)
        await db.log_command(interaction.user.id, str(interaction.user), "autoscan",
                             details=f"add #{channel.name} every {every.name}"
                                     + (" (deletes counted logs)" if delete_counted else "")
                                     + (f" → #{report_channel.name}" if report_channel else ""),
                             channel_name=getattr(interaction.channel, "name", ""))

    @group.command(name="remove", description="Stop scanning a channel automatically")
    async def autoscan_remove(interaction: discord.Interaction, channel: discord.TextChannel):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        data = await load_autoscans()
        removed = data.pop(str(channel.id), None)
        await save_autoscans(data)
        await interaction.response.send_message(
            f"🛑 {channel.mention} won't be auto-scanned any more." if removed
            else f"ℹ️ {channel.mention} wasn't being auto-scanned.", ephemeral=True)
        if removed:
            await db.log_command(interaction.user.id, str(interaction.user), "autoscan",
                                 details=f"remove #{channel.name}",
                                 channel_name=getattr(interaction.channel, "name", ""))

    @group.command(name="list", description="Channels being scanned automatically")
    async def autoscan_list(interaction: discord.Interaction):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can see this.", ephemeral=True)
            return
        data = await load_autoscans()
        if not data:
            await interaction.response.send_message("No channels are auto-scanned. Add one with `/autoscan add`.",
                                                    ephemeral=True)
            return
        lines = []
        for cid, cfg in data.items():
            last = f"<t:{int(datetime.fromisoformat(cfg['last']).timestamp())}:R>" if cfg.get("last") else "not yet"
            where = "audit channel" + (f" + <#{cfg['report']}>" if cfg.get("report") else "")
            lines.append(f"• <#{cid}> every **{interval_label(interval_minutes(cfg))}** → {where}"
                         + (" · 🗑️ deletes counted logs" if cfg.get("delete") else "") + f" — last run {last}"
                         + (f": {cfg['status']}" if cfg.get("status") else ""))
        await interaction.response.send_message("🤖 **Auto-scans**\n" + "\n".join(lines), ephemeral=True)

    @group.command(name="run", description="Run a channel's auto-scan right now and see exactly what it does")
    async def autoscan_run(interaction: discord.Interaction, channel: discord.TextChannel):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can do this.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        data = await load_autoscans()
        cfg = data.get(str(channel.id), {"delete": False})
        status, lines, result = await run_autoscan(interaction.client if hasattr(interaction, "client") else bot,
                                                   str(channel.id), cfg)
        if str(channel.id) in data:
            await _record_run(str(channel.id), datetime.now(timezone.utc), status)
        if result is not None and not lines:
            lines = breakdown(result)          # nothing new — show the full picture instead
        header = f"🤖 Auto-scan of {channel.mention} ran now — {status}"
        for chunk in chunk_lines(header, lines or ["Nothing to report."], limit=1900):
            await interaction.followup.send(chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none(),
                                            suppress_embeds=True)

    tree.add_command(group)

    @tree.command(name="logalert", description="Heads-up in the audit channel when a player gets lots of logs (never blocks)")
    @app_commands.describe(max="Alert when a player has more than this many logs… (0 = off)", hours="…within this many hours")
    async def logalert_command(interaction: discord.Interaction, max: app_commands.Range[int, 0, 100],
                               hours: app_commands.Range[int, 1, 168] = 24):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        from services.discord_service import LOG_ALERT_KEY
        await db.set_setting(LOG_ALERT_KEY, json.dumps({"max": max, "hours": hours}))
        await interaction.response.send_message(
            ("🚨 Alerts off." if not max else
             f"🚨 You'll get a big heads-up in the audit channel when a player has more than **{max}** logs "
             f"counted within **{hours}h**. Nothing is blocked."),
            ephemeral=True)
        await db.log_command(interaction.user.id, str(interaction.user), "logalert",
                             details=f"max {max} per {hours}h", channel_name=getattr(interaction.channel, "name", ""))
