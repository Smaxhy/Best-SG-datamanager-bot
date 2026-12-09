"""
/undoscan channel — take back the points the most recent scan of a channel
added. Shows what will be undone first; nothing changes until Confirm.
The ✅ on those logs is removed so they can be scanned again, and the DM's
weekly log count is corrected.
"""

from __future__ import annotations

import logging
from datetime import timezone

import discord
from discord import app_commands

from commands.scan import _scans_running, _send, chunk_lines, has_required_role
from services import database_service as db
from services import sheets_service as sheets
from services.discord_service import DONE

logger = logging.getLogger("bot.cmd.undoscan")


def _utc(when):
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


async def last_undoable_scan(channel_id: int):
    """(scan, its credited entries) for the most recent scan of this channel that added points."""
    for scan in await db.recent_scans(channel_id):
        entries = [e for e in await db.entries_for_scan(scan.id) if e.status == "success"]
        if entries:
            return scan, entries
    return None, []


async def undo(channel, scan, entries) -> tuple[list[str], list[str]]:
    """Subtract the points, forget the entries, un-tick the logs. Returns (done, problems)."""
    done, problems, changes = [], [], []
    for e in entries:
        player = await sheets.find_player(e.username)
        if player is None:
            problems.append(f"⚠️ **{e.username}** isn't on the sheet any more — EP {e.ep} TP {e.tp} MP {e.mp} not taken back")
            continue
        changes.append((e, player))
    errors = await sheets.apply_stat_changes([(p, -e.ep, -e.tp, -e.mp) for e, p in changes])
    for (e, p), err in zip(changes, errors):
        if err:
            problems.append(f"⚠️ **{e.username}** — {err}")
        else:
            done.append(f"↩️ **{e.username}** EP −{e.ep:g} TP −{e.tp:g} MP −{e.mp:g}")

    await db.delete_entries_for_scan(scan.id)
    messages = sorted({e.message_id for e in entries})
    if scan.data_manager_id and messages:
        await db.add_dm_logs(scan.data_manager_id, scan.data_manager_name, -len(messages))

    me = getattr(getattr(channel, "guild", None), "me", None)
    for mid in messages:
        try:
            msg = await channel.fetch_message(mid)
            await msg.remove_reaction(DONE, me)
        except discord.HTTPException:
            pass
    return done, problems


class ConfirmUndo(discord.ui.View):
    def __init__(self, invoker_id: int, channel, scan, entries):
        super().__init__(timeout=10 * 60)
        self.invoker_id, self.channel, self.scan, self.entries = invoker_id, channel, scan, entries

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message("❌ Only the person who ran `/undoscan` can confirm it.", ephemeral=True)
            return False
        return True

    def _done(self):
        for item in self.children:
            item.disabled = True
        self.stop()

    @discord.ui.button(label="Undo these points", style=discord.ButtonStyle.danger)
    async def confirm_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(view=self)
        if self.channel.id in _scans_running:
            await _send(interaction, f"⏳ {self.channel.mention} is being scanned — try again when it's done.")
            return
        _scans_running.add(self.channel.id)
        try:
            done, problems = await undo(self.channel, self.scan, self.entries)
        finally:
            _scans_running.discard(self.channel.id)
        await db.log_command(
            interaction.user.id, str(interaction.user), "undoscan",
            details=f"#{self.channel.name}: scan {self.scan.id} undone ({len(done)} credits taken back)",
            channel_name=getattr(interaction.channel, "name", None),
        )
        for chunk in chunk_lines("**↩️ Scan undone**", done + problems):
            await _send(interaction, chunk, allowed_mentions=discord.AllowedMentions.none())

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(
            content=(interaction.message.content if interaction.message else "") + "\n\n✋ Cancelled — nothing changed.",
            view=self)


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="undoscan", description="Take back the points from the last scan of a channel")
    @app_commands.describe(channel="The log channel whose last scan should be undone")
    async def undoscan_command(interaction: discord.Interaction, channel: discord.TextChannel):
        if not has_required_role(interaction):
            await interaction.response.send_message("❌ You do not have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        scan, entries = await last_undoable_scan(channel.id)
        if scan is None:
            await interaction.followup.send(f"ℹ️ No recent scan of {channel.mention} added any points.")
            return
        lines = [f"• **{e.username}** EP {e.ep:g} TP {e.tp:g} MP {e.mp:g}" for e in entries[:40]]
        if len(entries) > 40:
            lines.append(f"… and {len(entries) - 40} more")
        header = (f"**↩️ Undo scan of #{channel.name}** by {scan.data_manager_name} "
                  f"(<t:{int(_utc(scan.scan_started).timestamp())}:R>) — {len(entries)} credit(s) will be taken back:")
        chunks = chunk_lines(header, lines)
        for chunk in chunks[:-1]:
            await _send(interaction, chunk, allowed_mentions=discord.AllowedMentions.none())
        await interaction.followup.send(chunks[-1], view=ConfirmUndo(interaction.user.id, channel, scan, entries),
                                        allowed_mentions=discord.AllowedMentions.none())
