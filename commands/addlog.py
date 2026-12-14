"""
/addlog command — add a new player to a sheet.

Usage:
    /addlog username:Smaxhy lorename:Jessica Cruz sheet:Ancillary
    /addlog username:Smaxhy lorename:Jessica Cruz sheet:Rook subdivision:Charlie
    /addlog username:Smaxhy lorename:Jessica Cruz sheet:Device Wielders device_status:Active sourced_by:NCO
"""

from __future__ import annotations

import discord
from discord import app_commands

import config
from commands import choices
from services import sheets_service as sheets
from services import database_service as db
from services import role_service


def _has_permission(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    role_ids = {r.id for r in interaction.user.roles}
    return (
        config.DATA_MANAGER_ROLE_ID in role_ids
        or config.STAFF_ROLE_ID in role_ids
        or config.NCO_ROLE_ID in role_ids
    )


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="addlog", description="Add a new player to a sheet")
    @app_commands.describe(
        username="The player's in-game username",
        lorename="The player's lore name (first and last)",
        sheet="Which sheet to add them to",
        subdivision="(Rook/Bastion/Valkyrie only) Which subdivision",
        rank="Rank to assign (default: the lowest rank)",
        device_status="(Device Wielders only) Device status",
        sourced_by="(Device Wielders only) Who sourced the device",
    )
    @app_commands.choices(sheet=choices.sheet_choices())
    @app_commands.choices(subdivision=choices.squad_choices())
    @app_commands.choices(device_status=[
        app_commands.Choice(name="Active", value="Active"),
        app_commands.Choice(name="Inactive", value="Inactive"),
        app_commands.Choice(name="Pending", value="Pending"),
        app_commands.Choice(name="Revoked", value="Revoked"),
    ])
    @app_commands.choices(rank=choices.rank_choices())
    async def addlog_command(
        interaction: discord.Interaction,
        username: str,
        lorename: str,
        sheet: app_commands.Choice[str],
        subdivision: app_commands.Choice[str] | None = None,
        rank: app_commands.Choice[str] | None = None,
        device_status: app_commands.Choice[str] | None = None,
        sourced_by: str | None = None,
    ):
        if not _has_permission(interaction):
            await interaction.response.send_message(
                "❌ You do not have permission to use this command.",
                ephemeral=True,
            )
            return

        # Stray/double spaces break later lookups by name
        username = username.strip()
        lorename = " ".join(lorename.split())
        if not username or not lorename:
            await interaction.response.send_message(
                "❌ Username and lore name can't be blank.",
                ephemeral=True,
            )
            return

        is_device = sheet.value == "DEVICE WIELDERS"

        # Tabs with squads (Rook/Bastion/Valkyrie by default) need one
        squads = choices.squads_of(sheet.value)
        if squads and subdivision is None:
            await interaction.response.send_message(
                f"❌ **{sheet.name}** requires a subdivision ({', '.join(sorted(squads))}).",
                ephemeral=True,
            )
            return

        if subdivision and not squads:
            await interaction.response.send_message(
                f"❌ **{sheet.name}** doesn't have subdivisions — leave that option empty.",
                ephemeral=True,
            )
            return

        if subdivision and subdivision.value not in squads:
            await interaction.response.send_message(
                f"❌ {sheet.name} only has {' or '.join(sorted(squads))}, not {subdivision.name}.",
                ephemeral=True,
            )
            return

        await interaction.response.defer()

        # Build extra fields for Device Wielders
        extra_fields = {}
        if is_device:
            if device_status:
                extra_fields["DEVICE STATUS"] = device_status.value
            if sourced_by:
                extra_fields["SOURCED BY"] = sourced_by

        try:
            result_msg = await sheets.add_player_to_sheet(
                username=username,
                lore_name=lorename,
                sheet_name=sheet.value,
                subdivision=subdivision.value if subdivision else None,
                rank=rank.value if rank else sheets.lowest_rank(),
                extra_fields=extra_fields,
            )
        except sheets.PlayerAlreadyExists as exc:
            # Only blocks if they're already on the SAME tab
            # (a player CAN be in Bastion AND Device Wielders simultaneously)
            await interaction.followup.send(f"⚠️ {exc}")
            return
        except Exception as exc:
            await interaction.followup.send(f"❌ Failed to add player: {exc}")
            return

        await db.log_command(
            interaction.user.id, str(interaction.user), "addlog",
            details=f"Added {username} ({lorename}) to {sheet.name}"
                    + (f" → {subdivision.name}" if subdivision else ""),
            channel_name=interaction.channel.name,
        )

        embed = discord.Embed(
            title="✅ Player Added",
            description=result_msg,
            colour=discord.Colour.green(),
        )
        embed.add_field(name="By", value=interaction.user.mention)
        await interaction.followup.send(embed=embed)
        await role_service.report(interaction, [username], f"/addlog by {interaction.user}")
