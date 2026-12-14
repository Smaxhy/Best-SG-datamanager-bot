"""
/fieldpromo — promote a player without checking the point requirements.

Usage:
    /fieldpromo username:Smaxhy rank:PFC
        → field-promotes Smaxhy to PFC where they are; points are kept as-is

    /fieldpromo username:Smaxhy rank:PVT detachment:Rook subdivision:Charlie
        → moves them from Ancillary into Rook Charlie as PVT, keeping all points

Staff and NCO only. Rank locks still apply. Every use is logged and announced.
"""

from __future__ import annotations

import discord
from discord import app_commands

import config
from commands.promote import _blocked_by_ranklock
from services import database_service as db
from services import role_service
from commands import choices
from services import sheets_service as sheets



def _has_permission(interaction: discord.Interaction) -> bool:
    """Staff or NCO — field promotions skip the rules, so Data Managers alone can't."""
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in getattr(interaction.user, "roles", [])}
    return config.STAFF_ROLE_ID in role_ids or config.NCO_ROLE_ID in role_ids


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="fieldpromo", description="Promote a player without the point requirements (Staff/NCO)")
    @app_commands.describe(
        username="The player's in-game username",
        rank="New rank",
        detachment="(Optional) Move them into this detachment",
        subdivision="(With detachment) Which squadron",
        reason="(Optional) Why — shown in the log and the announcement",
    )
    @app_commands.choices(
        rank=choices.rank_choices(),
        detachment=choices.detachment_choices(),
        subdivision=choices.squad_choices(choices.squad_tabs()),
    )
    async def fieldpromo_command(
        interaction: discord.Interaction,
        username: str,
        rank: app_commands.Choice[str],
        detachment: app_commands.Choice[str] | None = None,
        subdivision: app_commands.Choice[str] | None = None,
        reason: str | None = None,
    ):
        if not _has_permission(interaction):
            await interaction.response.send_message(
                "❌ Only Staff or NCOs can field-promote.", ephemeral=True
            )
            return
        if bool(detachment) != bool(subdivision):
            await interaction.response.send_message(
                "❌ Pick both a detachment and a subdivision, or neither.", ephemeral=True
            )
            return
        if detachment and subdivision.value not in choices.squads_of(detachment.value):
            await interaction.response.send_message(
                f"❌ **{subdivision.name}** doesn't belong to **{detachment.name}**.", ephemeral=True
            )
            return

        await interaction.response.defer()

        player = await sheets.find_player(username)
        if player is None:
            await interaction.followup.send(f"❌ Player **{username}** not found.")
            return
        if await _blocked_by_ranklock(interaction, username, player):
            return

        old_rank = (player.rank or "").strip().upper() or sheets.lowest_rank()
        new_rank = rank.value
        if not detachment and old_rank == new_rank:
            await interaction.followup.send(f"ℹ️ **{player.username}** is already **{new_rank}**.")
            return

        try:
            if detachment:
                result = await sheets.transfer_player(
                    player,
                    dest_sheet=detachment.value,
                    subdivision=subdivision.value,
                    new_rank=new_rank,
                    force=True,
                )
                points = (result["new_ep"], result["new_tp"], result["new_mp"])
                where = f"**{player.sheet_name}** → **{detachment.name} / {subdivision.name}**"
            else:
                await sheets.promote_rank(player, new_rank, force=True)
                points = (player.ep, player.tp, player.mp)
                where = f"**{player.sheet_name}**"
        except Exception as exc:
            await interaction.followup.send(f"❌ Field promotion failed: {exc}")
            return

        ep, tp, mp = points
        await db.log_command(
            interaction.user.id, str(interaction.user), "fieldpromo",
            details=(
                f"{player.username} {old_rank} → {new_rank} in {player.sheet_name}"
                + (f" → {detachment.name}/{subdivision.name}" if detachment else "")
                + f" | EP {ep} TP {tp} MP {mp} kept"
                + (f" | reason: {reason}" if reason else "")
            ),
            channel_name=getattr(interaction.channel, "name", None),
        )

        embed = discord.Embed(
            title="🎖️ Field Promotion",
            description=(
                f"**{player.username}** ({player.lore_name}) **{old_rank}** → **{new_rank}**\n"
                f"Sheet: {where}\n"
                f"Requirements skipped — points kept: EP {ep} · TP {tp} · MP {mp}"
            ),
            colour=discord.Colour.gold(),
        )
        if reason:
            embed.add_field(name="Reason", value=reason[:1024], inline=False)
        embed.add_field(name="By", value=interaction.user.mention)
        await interaction.followup.send(embed=embed)
        await role_service.report(interaction, [player.username], f"/fieldpromo by {interaction.user}")

        await db.increment_dm_score(interaction.user.id, str(interaction.user), logs=1)

        try:
            announce_ch = bot.get_channel(config.PROMOTION_CHANNEL_ID)
            if announce_ch:
                await announce_ch.send(
                    f"🎖️ **{player.username}** ({player.lore_name}) field promoted "
                    f"**{old_rank}** → **{new_rank}**"
                    + (f" into **{detachment.name}**" if detachment else "")
                    + (f" — {reason}" if reason else ""),
                    allowed_mentions=discord.AllowedMentions.none(),
                )
        except Exception:
            pass
