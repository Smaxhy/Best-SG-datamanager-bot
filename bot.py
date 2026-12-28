"""
Discord Data Manager Bot — main entry point.

Connects to Discord, registers slash commands, initialises the DB.
"""

from __future__ import annotations

import asyncio
import logging
import os
import sys

import discord
from discord import app_commands
from discord.ext import tasks

import config
from services.database_service import DatabaseUnavailable, init_db
from commands import scan, stats, leaderboard, promote, say, listscan, logs, manage, deathlog, examcheck, purge, trainingban, addlog, fix, repairsheet, sheetcheck, fieldpromo, sortranks, syncroles, insights, undoscan, admin, settings as settings_cmd, setup as setup_cmd
from services import profile_service, settings_service

# ── Logging ──────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(name)-20s  %(message)s",
    handlers=[logging.StreamHandler(sys.stdout)],
)
logger = logging.getLogger("bot")

# Suppress noisy libs
logging.getLogger("discord.gateway").setLevel(logging.WARNING)
logging.getLogger("gspread_asyncio").setLevel(logging.WARNING)


# ── Bot setup ────────────────────────────────────────────────────────
intents = discord.Intents.default()
intents.message_content = True   # required to read log messages
intents.members = True           # needed to resolve member roles


COMMAND_MODULES = [scan, stats, leaderboard, promote, say, listscan, logs, manage, deathlog, examcheck, purge,
                   trainingban, addlog, fix, repairsheet, sheetcheck, fieldpromo, sortranks, syncroles,
                   insights, undoscan, admin, settings_cmd, setup_cmd]


class HomeServerTree(app_commands.CommandTree):
    """Every server runs its own copy of the bot: refuse commands from any other server."""

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        home = config.HOME_SERVER_ID
        if home and interaction.guild_id and interaction.guild_id != home:
            await interaction.response.send_message(
                "❌ This bot is set up for a different server. Each server needs its own copy of the bot "
                "— ask whoever runs it (see SETUP.md).", ephemeral=True)
            return False
        return True


def register_all(tree: app_commands.CommandTree, client: discord.Client) -> None:
    """Register every command, then drop the ones this server switched off."""
    for module in COMMAND_MODULES:
        module.register(tree, client)
    for name in config.DISABLED_COMMANDS - settings_cmd.PROTECTED:
        tree.remove_command(name)


class DataManagerBot(discord.Client):
    def __init__(self) -> None:
        super().__init__(intents=intents)
        self.tree = HomeServerTree(self)
        self.tree.on_error = self.on_app_command_error
        self._guild_commands_cleared = False

    @tasks.loop(minutes=5)
    async def housekeeping(self) -> None:
        """Every 5 minutes: lift expired training bans, and run any auto-scans that are due."""
        try:
            await trainingban.expire_training_bans(self)
        except Exception:
            logger.exception("Training ban clean-up failed.")
        try:
            await admin.run_due_autoscans(self)
        except Exception:
            logger.exception("Auto-scans failed.")

    @housekeeping.before_loop
    async def _before_housekeeping(self) -> None:
        await self.wait_until_ready()

    async def on_app_command_error(
        self, interaction: discord.Interaction, error: app_commands.AppCommandError
    ) -> None:
        """Reply when a command crashes, instead of leaving it stuck on "thinking…"."""
        if isinstance(error, app_commands.CheckFailure):
            text = "❌ You can't use this command here."
        else:
            name = interaction.command.name if interaction.command else "command"
            logger.error("Error in /%s", name, exc_info=error)
            text = "💥 Something went wrong running that command. Please try again — if it keeps happening, check the bot logs."
        try:
            if interaction.response.is_done():
                await interaction.followup.send(text, ephemeral=True)
            else:
                await interaction.response.send_message(text, ephemeral=True)
        except discord.HTTPException:
            logger.warning("Could not tell the user about the error (interaction expired).")

    async def setup_hook(self) -> None:
        # Ensure data directory exists (for SQLite)
        os.makedirs("data", exist_ok=True)

        # Init database
        await init_db()

        # This bot's settings (sheet, ranks, roles, channels…) before the commands are built
        await settings_service.load()

        # Register commands
        register_all(self.tree, self)
        admin.install_audit_hook(self)

        self.housekeeping.start()
        ok, storage = config.storage_status()
        (logger.info if ok else logger.warning)("Storage: %s", storage)

        # Sync globally only
        await self.tree.sync()
        logger.info("Slash commands synced globally.")

    async def rebuild_commands(self) -> None:
        """Re-register every command after a /settings change to ranks, tabs, squads or switched-off commands."""
        self.tree.clear_commands(guild=None)
        register_all(self.tree, self)
        await self.tree.sync()
        logger.info("Commands rebuilt after a settings change.")

    async def on_ready(self) -> None:
        # Status / activity aren't remembered by Discord — set them on every connect
        await profile_service.apply_presence(self)
        # Remember which server this copy of the bot belongs to
        if not config.HOME_SERVER_ID and len(self.guilds) == 1:
            await settings_service.save("server_id", str(self.guilds[0].id))
            logger.info("This bot now belongs to %s.", self.guilds[0].name)
        elif not config.HOME_SERVER_ID and len(self.guilds) > 1:
            logger.warning("The bot is in %d servers and none is set as its home — run /settings set server_id.",
                           len(self.guilds))
        # Clear leftover guild-specific commands (fixes duplicates).
        # on_ready fires again after every reconnect; syncing each time
        # hits Discord's rate limits, so only do it once per start.
        if not self._guild_commands_cleared:
            self._guild_commands_cleared = True
            for guild in self.guilds:
                self.tree.clear_commands(guild=guild)
                await self.tree.sync(guild=guild)
                logger.info("Cleared guild commands for %s", guild.name)
        logger.info("Bot is online as %s (ID: %s)", self.user, self.user.id)


def main() -> None:
    if not config.DISCORD_TOKEN:
        logger.critical("DISCORD_TOKEN is not set. Exiting.")
        sys.exit(1)
    if not config.GOOGLE_SPREADSHEET_ID:
        logger.warning("GOOGLE_SPREADSHEET_ID is not set — set the sheet with /settings set spreadsheet_id.")

    bot = DataManagerBot()
    try:
        bot.run(config.DISCORD_TOKEN, log_handler=None)
    except DatabaseUnavailable as exc:
        logger.critical("%s", exc)
        sys.exit(1)


if __name__ == "__main__":
    main()
