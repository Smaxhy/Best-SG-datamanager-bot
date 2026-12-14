"""
/settings view            — every setting and its current value
/settings set setting value
/settings reset setting   — back to the default

Only NCOs and server admins (Manage Server / Administrator) can use it.
Settings that change command options (ranks, tabs, squads, switched-off
commands) re-register the commands straight away.
"""

from __future__ import annotations

import discord
from discord import app_commands

import config
from commands.scan import chunk_lines
from services import database_service as db
from services import settings_service as settings

PROTECTED = {"settings", "setup"}   # can't be switched off


def can_change_settings(interaction: discord.Interaction) -> bool:
    if interaction.guild is None:
        return False
    perms = getattr(interaction.user, "guild_permissions", None)
    if perms is not None and (perms.administrator or perms.manage_guild):
        return True
    return config.NCO_ROLE_ID in {r.id for r in getattr(interaction.user, "roles", [])}


async def setting_autocomplete(interaction: discord.Interaction, current: str):
    current = (current or "").lower()
    return [app_commands.Choice(name=s.key, value=s.key) for s in settings.SPECS
            if current in s.key or current in s.help.lower()][:25]


def _key(setting) -> str:
    return getattr(setting, "value", setting)


async def save_settings(bot, interaction: discord.Interaction, changes: dict[str, str | None]) -> list[str]:
    """
    Save several settings at once, then do what they need: rebuild the commands
    (ranks, tabs, squads, switched-off commands), update the bot's name/picture
    in this server, or its status. Logged to the audit channel.
    Returns problems to show (empty = all done).
    """
    from services import profile_service
    for key, value in changes.items():
        await settings.save(key, value)
    problems = []
    if any(settings.BY_KEY[k].rebuild for k in changes) and hasattr(bot, "rebuild_commands"):
        await bot.rebuild_commands()
    if set(changes) & settings.PROFILE_KEYS and interaction.guild is not None:
        problems += await profile_service.apply_profile(interaction.guild)
    if set(changes) & settings.PRESENCE_KEYS and hasattr(bot, "change_presence"):
        await profile_service.apply_presence(bot)
    details = "; ".join(f"{k} = {v if v is not None else '(default)'}" for k, v in changes.items())
    await db.log_command(interaction.user.id, str(interaction.user), "settings", details=details[:400],
                         channel_name=getattr(interaction.channel, "name", ""))
    return problems


def view_lines() -> list[str]:
    lines = []
    for spec in settings.SPECS:
        mark = "" if settings.is_custom(spec.key) else " *(default)*"
        lines.append(f"**{spec.key}**{mark}: {settings.display(spec.key)}")
        lines.append(f"-# {spec.help}")
    return lines


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:
    group = app_commands.Group(name="settings", description="Set this server's bot up (NCOs and admins)")

    async def refuse(interaction: discord.Interaction) -> bool:
        if can_change_settings(interaction):
            return False
        await interaction.response.send_message(
            "❌ Only NCOs and server admins can change the bot's settings.", ephemeral=True)
        return True

    @group.command(name="view", description="See every setting and its current value")
    async def settings_view(interaction: discord.Interaction):
        if await refuse(interaction):
            return
        chunks = chunk_lines("**⚙️ Bot settings** — change with `/settings set`", view_lines(), limit=1900)
        await interaction.response.send_message(chunks[0], ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
        for chunk in chunks[1:]:
            await interaction.followup.send(chunk, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="set", description="Change a setting")
    @app_commands.describe(setting="Which setting (start typing)", value="The new value (see /settings view for the format)")
    @app_commands.autocomplete(setting=setting_autocomplete)
    async def settings_set(interaction: discord.Interaction, setting: str, value: str):
        if await refuse(interaction):
            return
        key = _key(setting)
        if key not in settings.BY_KEY:
            await interaction.response.send_message(f"❌ There's no setting called **{key}** — see `/settings view`.",
                                                    ephemeral=True)
            return
        problem = settings.validate(key, value)
        if problem:
            await interaction.response.send_message(f"❌ {problem}", ephemeral=True)
            return
        if key == "disabled_commands":
            blocked = {c.strip().lstrip("/").lower() for c in value.split(",")} & PROTECTED
            if blocked:
                await interaction.response.send_message("❌ /settings and /setup can't be switched off.",
                                                        ephemeral=True)
                return
        await interaction.response.defer(ephemeral=True)
        problems = await save_settings(bot, interaction, {key: value})
        note = ("\n-# Commands updated — give Discord a minute (or Ctrl+R) to show the new options."
                if settings.BY_KEY[key].rebuild else "")
        note += "".join(f"\n⚠️ {p}" for p in problems)
        await interaction.followup.send(f"✅ **{key}** is now: {settings.display(key)}{note}", ephemeral=True,
                                        allowed_mentions=discord.AllowedMentions.none())

    @group.command(name="reset", description="Put a setting back to its default")
    @app_commands.describe(setting="Which setting (start typing)")
    @app_commands.autocomplete(setting=setting_autocomplete)
    async def settings_reset(interaction: discord.Interaction, setting: str):
        if await refuse(interaction):
            return
        key = _key(setting)
        if key not in settings.BY_KEY:
            await interaction.response.send_message(f"❌ There's no setting called **{key}**.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True)
        await save_settings(bot, interaction, {key: None})
        await interaction.followup.send(f"↩️ **{key}** is back to its default: {settings.display(key)}",
                                        ephemeral=True, allowed_mentions=discord.AllowedMentions.none())

    tree.add_command(group)
