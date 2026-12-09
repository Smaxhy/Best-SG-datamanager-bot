"""
/setaudit [channel]          — post every sheet change the bot makes to a staff channel (empty = off)
/autoscan add channel [hours] — scan a log channel automatically every N hours (default 6)
/autoscan remove channel
/autoscan list

Staff/NCO only. Auto-scan summaries go to the audit channel. Logs counted by an
automatic scan don't add to anyone's DM leaderboard score.
"""

from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

import config
from commands.scan import _scans_running
from services import database_service as db
from services.discord_service import run_scan

logger = logging.getLogger("bot.cmd.admin")

AUDIT_KEY = "audit_channel_id"
AUTOSCAN_KEY = "autoscan"


def _staff(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in getattr(interaction.user, "roles", [])}
    return config.STAFF_ROLE_ID in role_ids or config.NCO_ROLE_ID in role_ids


async def load_autoscans() -> dict[str, dict]:
    try:
        return json.loads(await db.get_setting(AUTOSCAN_KEY, "{}")) or {}
    except ValueError:
        return {}


async def save_autoscans(data: dict) -> None:
    await db.set_setting(AUTOSCAN_KEY, json.dumps(data) if data else None)


def install_audit_hook(bot: discord.Client) -> None:
    """Route db.audit() / every logged command to the audit channel, if one is set."""
    async def post(text: str) -> None:
        cid = int(await db.get_setting(AUDIT_KEY, "0") or 0)
        channel = bot.get_channel(cid) if cid else None
        if channel is not None:
            await channel.send(text[:1900], allowed_mentions=discord.AllowedMentions.none())
    db.audit_hook = post


def summary(channel_name: str, result) -> str:
    text = (f"🤖 Auto-scan **#{channel_name}**: {result.new_processed} log(s) credited "
            f"(EP +{result.ep_added:g}, TP +{result.tp_added:g}, MP +{result.mp_added:g})")
    flagged = len(result.flagged_messages)
    if flagged:
        text += f" · {flagged} flagged:\n" + "\n".join(result.flagged_messages[:10])
        if flagged > 10:
            text += f"\n… and {flagged - 10} more — run /scan there to see them all"
    return text


async def run_due_autoscans(bot: discord.Client, now: datetime | None = None) -> int:
    """Scan every auto-scan channel whose time has come. Returns how many ran."""
    now = now or datetime.now(timezone.utc)
    data = await load_autoscans()
    ran = 0
    for cid, cfg in list(data.items()):
        last = datetime.fromisoformat(cfg["last"]) if cfg.get("last") else None
        if last and now - last < timedelta(hours=cfg.get("hours", 6)):
            continue
        channel = bot.get_channel(int(cid))
        if channel is None or int(cid) in _scans_running:
            continue
        _scans_running.add(int(cid))
        try:
            result = await run_scan(channel, bot.user)
            if result.new_processed or result.flagged_messages:
                await db.audit(summary(channel.name, result))
            ran += 1
        except Exception:
            logger.exception("Auto-scan of %s failed.", cid)
            await db.audit(f"💥 Auto-scan of <#{cid}> failed — check the bot logs.")
        finally:
            _scans_running.discard(int(cid))
        cfg["last"] = now.isoformat()
        data[cid] = cfg
        await save_autoscans(data)
    return ran


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="setaudit", description="Post every sheet change the bot makes to a channel (leave empty to turn off)")
    @app_commands.describe(channel="Staff channel for the audit log — leave empty to turn it off")
    async def setaudit_command(interaction: discord.Interaction, channel: discord.TextChannel | None = None):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        await db.set_setting(AUDIT_KEY, str(channel.id) if channel else None)
        await interaction.response.send_message(
            f"📝 Audit log will be posted in {channel.mention}." if channel else "📝 Audit log turned off.",
            ephemeral=True)
        if channel:
            await db.audit(f"📝 Audit log started here by **{interaction.user}**.")

    group = app_commands.Group(name="autoscan", description="Scan log channels automatically (Staff/NCO)")

    @group.command(name="add", description="Scan a channel automatically every few hours")
    @app_commands.describe(channel="Log channel to scan", hours="How often, in hours (default 6)")
    async def autoscan_add(interaction: discord.Interaction, channel: discord.TextChannel,
                           hours: app_commands.Range[int, 1, 48] = 6):
        if not _staff(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can change this.", ephemeral=True)
            return
        data = await load_autoscans()
        data[str(channel.id)] = {"hours": hours, "last": data.get(str(channel.id), {}).get("last")}
        await save_autoscans(data)
        audit_on = bool(int(await db.get_setting(AUDIT_KEY, "0") or 0))
        await interaction.response.send_message(
            f"🤖 {channel.mention} will be scanned every **{hours}h**."
            + ("" if audit_on else "\n⚠️ No audit channel set — use `/setaudit` so you can see what auto-scans do."),
            ephemeral=True)
        await db.log_command(interaction.user.id, str(interaction.user), "autoscan",
                             details=f"add #{channel.name} every {hours}h",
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
            lines.append(f"• <#{cid}> every **{cfg.get('hours', 6)}h** — last run {last}")
        await interaction.response.send_message("🤖 **Auto-scans**\n" + "\n".join(lines), ephemeral=True)

    tree.add_command(group)
