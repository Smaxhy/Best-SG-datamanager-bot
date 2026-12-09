"""
/syncroles — bring everyone's Discord roles in line with Ancillary, Rook and
Bastion (rank, unit and squad roles only). Shows a preview first; nothing
changes until Apply is pressed. Staff/NCO only.
"""

from __future__ import annotations

import logging

import discord
from discord import app_commands

import config
from commands.scan import _send, chunk_lines
from services import database_service as db
from services import role_service

logger = logging.getLogger("bot.cmd.syncroles")

REASON = "Synced with the sheet (/syncroles)"


def _has_permission(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in getattr(interaction.user, "roles", [])}
    return config.STAFF_ROLE_ID in role_ids or config.NCO_ROLE_ID in role_ids


def preview_lines(changes, missing, ambiguous) -> list[str]:
    todo = [c for c in changes if c.changes]
    problems = [c for c in changes if c.problem and not c.changes]
    lines = [f"**{len(todo)}** member{'s' if len(todo) != 1 else ''} to update · "
             f"{len(changes) - len(todo) - len(problems)} already correct"]
    if todo:
        lines.append("")
        lines += [c.describe() for c in todo[:40]]
        if len(todo) > 40:
            lines.append(f"… and {len(todo) - 40} more")
    if problems:
        lines.append("")
        lines.append(f"**Skipped ({len(problems)})**")
        lines += [c.describe() for c in problems[:15]]
    if missing:
        lines.append("")
        lines.append(f"**Not found in Discord ({len(missing)})** — nickname should end in \"| Username\":")
        lines.append(", ".join(missing[:60]) + (" …" if len(missing) > 60 else ""))
    if ambiguous:
        lines.append("")
        lines.append(f"**More than one member matches ({len(ambiguous)}):** " + ", ".join(ambiguous[:30]))
    return lines


class ApplyView(discord.ui.View):
    def __init__(self, invoker_id: int, changes):
        super().__init__(timeout=14 * 60)
        self.invoker_id = invoker_id
        self.changes = [c for c in changes if c.changes]

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.invoker_id:
            await interaction.response.send_message(
                "❌ Only the person who ran `/syncroles` can use these buttons.", ephemeral=True)
            return False
        return True

    def _done(self):
        for item in self.children:
            item.disabled = True
        self.stop()

    @discord.ui.button(label="Apply", style=discord.ButtonStyle.green)
    async def apply_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(view=self)
        done, failed = 0, []
        for change in self.changes:
            await role_service.apply(change, REASON)
            if change.problem:
                failed.append(change.describe())
            else:
                done += 1
        await db.log_command(
            interaction.user.id, str(interaction.user), "syncroles",
            details=f"{done} members updated, {len(failed)} failed",
            channel_name=getattr(interaction.channel, "name", None),
        )
        lines = [f"✅ Updated roles for **{done}** member{'s' if done != 1 else ''}."] + failed[:30]
        for chunk in chunk_lines("**🎭 Role sync done**", lines):
            await _send(interaction, chunk)

    @discord.ui.button(label="Cancel", style=discord.ButtonStyle.grey)
    async def cancel_button(self, interaction: discord.Interaction, button: discord.ui.Button):
        self._done()
        await interaction.response.edit_message(
            content=(interaction.message.content if interaction.message else "") + "\n\n✋ Cancelled — no roles changed.",
            view=self)


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="syncroles", description="Match Discord rank/unit/squad roles to Ancillary, Rook & Bastion")
    async def syncroles_command(interaction: discord.Interaction):
        if not _has_permission(interaction):
            await interaction.response.send_message("❌ Only Staff or NCOs can sync roles.", ephemeral=True)
            return
        await interaction.response.defer()
        try:
            changes, missing, ambiguous = await role_service.plan_changes(interaction.guild)
        except Exception:
            logger.exception("syncroles failed")
            await _send(interaction, "💥 Couldn't read the sheet. Check the logs.")
            return

        chunks = chunk_lines("**🎭 Role sync preview** — nothing has changed yet",
                             preview_lines(changes, missing, ambiguous))
        for chunk in chunks[:-1]:
            await _send(interaction, chunk)
        if any(c.changes for c in changes):
            view = ApplyView(interaction.user.id, changes)
            await interaction.followup.send(chunks[-1] + "\n\nPress **Apply** to make these changes.",
                                            view=view, allowed_mentions=discord.AllowedMentions.none())
        else:
            await _send(interaction, chunks[-1])
