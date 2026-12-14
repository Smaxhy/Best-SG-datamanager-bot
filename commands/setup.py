"""
/setup — a control panel for setting the bot up in this server, one button
per part. Roles and channels are picked from Discord's own pickers, the sheet's
real tab names are offered to tick, and every text box starts with the current
value. NCOs and server admins only. (Everything is also in /settings.)

/setup avatar:<image> — upload the bot's profile picture for this server directly.
"""

from __future__ import annotations

import json
import re

import discord
from discord import app_commands

import config
from commands.settings import can_change_settings, save_settings
from services import profile_service
from services import settings_service as settings
from services import sheets_service as sheets

ALWAYS_ON = {"settings", "setup"}


def service_account_email() -> str:
    try:
        if config.GOOGLE_SERVICE_ACCOUNT_JSON:
            return json.loads(config.GOOGLE_SERVICE_ACCOUNT_JSON).get("client_email", "")
        with open(config.GOOGLE_SERVICE_ACCOUNT_FILE) as f:
            return json.load(f).get("client_email", "")
    except Exception:
        return ""


def sheet_id_from(text: str) -> str:
    """A Google Sheet link or a bare ID → the ID."""
    m = re.search(r"/spreadsheets/d/([A-Za-z0-9_-]{20,})", text or "")
    if m:
        return m.group(1)
    m = re.fullmatch(r"\s*([A-Za-z0-9_-]{20,})\s*", text or "")
    return m.group(1) if m else ""


def _mark(done: bool) -> str:
    return "✅" if done else "⚪"


def checklist() -> list[str]:
    roles = [("Data Manager", "data_manager_role"), ("Staff", "staff_role"), ("NCO", "nco_role")]
    chans = [("Promotions", "promotion_channel"), ("Training", "training_channel"),
             ("Training bans", "training_log_channel"), ("Audit", "audit_channel")]
    off = settings.get("disabled_commands")
    profile = [settings.get(k) for k in ("bot_nickname", "bot_avatar_url", "bot_bio", "bot_activity")]
    return [
        f"{_mark(bool(settings.get('spreadsheet_id')))} **Google Sheet** — "
        + ("connected" if settings.get("spreadsheet_id") else "not set"),
        f"{_mark(settings.is_custom('player_tabs') or settings.is_custom('unit_tabs'))} **Tabs** — "
        f"{len(settings.get('player_tabs'))} player tab(s), recruits on *{settings.get('recruit_tab')}*",
        f"{_mark(all(settings.get(k) for _, k in roles))} **Staff roles** — "
        + ", ".join(f"{n} {settings.display(k)}" for n, k in roles),
        f"{_mark(all(settings.get(k) for _, k in chans))} **Channels** — "
        + ", ".join(f"{n} {settings.display(k)}" for n, k in chans),
        f"{_mark(settings.is_custom('ranks') or settings.is_custom('rank_requirements'))} **Ranks** — "
        + " → ".join(settings.get("ranks")),
        f"{_mark(settings.is_custom('squads') or settings.is_custom('unit_tabs'))} **Squads & unit roles** — "
        + (settings.display("squads")[:120]),
        f"{_mark(bool(off))} **Commands switched off** — " + (", ".join(off) or "none"),
        f"{_mark(any(profile))} **Bot profile** — " + (settings.get("bot_nickname") or "default name")
        + (f" · {settings.get('bot_activity')}" if settings.get("bot_activity") else ""),
    ]


def panel_text() -> str:
    return ("## ⚙️ Bot setup\nPress a button to set each part up. ⚪ = still the original server's default.\n\n"
            + "\n".join(checklist())
            + "\n\n-# When it's done, run /sheetcheck to make sure the bot reads the sheet.")


def all_command_names() -> list[str]:
    """Every command the bot has, including ones switched off right now."""
    import bot as bot_module   # at run time: the bot module imports the command modules
    tree = app_commands.CommandTree(discord.Client(intents=discord.Intents.none()))
    for module in bot_module.COMMAND_MODULES:
        module.register(tree, None)
    return sorted(c.name for c in tree.get_commands() if c.name not in ALWAYS_ON)


class _Guarded(discord.ui.View):
    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if can_change_settings(interaction):
            return True
        await interaction.response.send_message("❌ Only NCOs and server admins can change the bot's setup.",
                                                ephemeral=True)
        return False


async def _report(interaction: discord.Interaction, done: str, problems: list[str]) -> None:
    text = done + "".join(f"\n⚠️ {p}" for p in problems)
    if interaction.response.is_done():
        await interaction.followup.send(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())
    else:
        await interaction.response.send_message(text, ephemeral=True, allowed_mentions=discord.AllowedMentions.none())


def _validate_all(changes: dict[str, str]) -> str | None:
    for key, value in changes.items():
        problem = settings.validate(key, value)
        if problem:
            return problem
    return None


# ── forms (text) ─────────────────────────────────────────────────────

class _SettingsModal(discord.ui.Modal):
    """A form whose boxes are settings, pre-filled with their current values."""

    FIELDS: list[tuple[str, str, bool]] = []   # (setting, label, long?)

    def __init__(self, bot):
        super().__init__(title=self.TITLE)
        self.bot = bot
        self.boxes = {}
        for key, label, long in self.FIELDS:
            box = discord.ui.TextInput(label=label[:45], default=settings.raw(key)[:4000] or None, required=False,
                                       style=discord.TextStyle.paragraph if long else discord.TextStyle.short,
                                       max_length=4000 if long else 400)
            self.boxes[key] = box
            self.add_item(box)

    def changes(self) -> dict[str, str]:
        return {k: (box.value or "").strip() for k, box in self.boxes.items()}

    async def on_submit(self, interaction: discord.Interaction):
        changes = self.changes()
        problem = _validate_all(changes)
        if problem:
            await interaction.response.send_message(f"❌ {problem}\nNothing was saved — press the button again.",
                                                    ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        problems = await save_settings(self.bot, interaction, changes)
        await _report(interaction, f"✅ **{self.TITLE}** saved.", problems)


class RanksModal(_SettingsModal):
    TITLE = "Ranks"
    FIELDS = [("ranks", "Ranks, LOWEST first (comma-separated)", False),
              ("rank_requirements", "Points to reach each rank: PVT=4/1/0; PFC=9/4/0", True),
              ("rank_roles", "Discord role per rank: RCT=Recruit; PVT=Private", True),
              ("first_promotion_note", "Extra need for the first promotion", False)]


class SquadsModal(_SettingsModal):
    TITLE = "Squads & unit roles"
    FIELDS = [("squads", "Squads per tab: Tab=Squad,Squad; Tab=Squad", True),
              ("unit_tabs", "Unit tab = its Discord role: Tab=Role; Tab=Role", True),
              ("squad_role_format", "Squad role name ({squad} = squad's name)", False)]


class ProfileModal(_SettingsModal):
    TITLE = "Bot profile"
    FIELDS = [("bot_nickname", "Name in this server (empty = normal name)", False),
              ("bot_avatar_url", "Profile picture link (or /setup avatar:)", False),
              ("bot_bio", "About me in this server", True),
              ("bot_activity", "Activity, e.g. watching: the logs", False),
              ("bot_status", "Status: online, idle, dnd or invisible", False)]


class SheetModal(discord.ui.Modal, title="Google Sheet"):
    link = discord.ui.TextInput(label="Google Sheet link (or its ID)", required=True, max_length=400)

    def __init__(self, bot):
        super().__init__()
        self.bot = bot
        self.link.default = settings.get("spreadsheet_id") or None

    async def on_submit(self, interaction: discord.Interaction):
        sheet_id = sheet_id_from(self.link.value)
        if not sheet_id:
            await interaction.response.send_message("❌ That isn't a Google Sheet link.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        await save_settings(self.bot, interaction, {"spreadsheet_id": sheet_id})
        try:
            titles = await sheets.all_tab_titles()
        except Exception:
            email = service_account_email()
            await _report(interaction, "⚠️ Saved, but the bot can't open the sheet yet. Share it as **Editor** with "
                          + (f"`{email}`" if email else "the bot's Google service account") + ", then press Tabs.", [])
            return
        await _report(interaction, f"✅ Sheet connected — found **{len(titles)}** tabs: " + ", ".join(titles[:25])
                      + "\nNext: press **Tabs** to pick which ones the bot uses.", [])


# ── pickers ──────────────────────────────────────────────────────────

class TabsView(_Guarded):
    """Tick the sheet's real tabs: which have players, which is for recruits, which are units."""

    def __init__(self, bot, titles: list[str]):
        super().__init__(timeout=600)
        self.bot = bot
        titles = titles[:25]
        current_players = set(settings.get("player_tabs"))
        current_units = settings.get("unit_tabs")
        self.players = [t for t in titles if t in current_players]
        self.recruit = settings.get("recruit_tab")
        self.units = [t for t in titles if t in current_units]

        def options(selected):
            return [discord.SelectOption(label=t[:100], value=t, default=t in selected) for t in titles]

        self.players_select = discord.ui.Select(placeholder="Tabs with players on them", min_values=1,
                                                max_values=len(titles), options=options(self.players), row=0)
        self.recruit_select = discord.ui.Select(placeholder="Tab new recruits go on", min_values=1, max_values=1,
                                                options=options({self.recruit}), row=1)
        self.units_select = discord.ui.Select(placeholder="Tabs kept in rank order & role-synced (units)",
                                              min_values=0, max_values=len(titles), options=options(self.units),
                                              row=2)
        for sel, attr in ((self.players_select, "players"), (self.recruit_select, "recruit"),
                          (self.units_select, "units")):
            sel.callback = self._remember(sel, attr)
            self.add_item(sel)

    def _remember(self, select, attr):
        async def callback(interaction: discord.Interaction):
            setattr(self, attr, select.values[0] if attr == "recruit" else list(select.values))
            await interaction.response.defer()
        return callback

    def changes(self) -> dict[str, str]:
        roles = settings.get("unit_tabs")
        units = list(dict.fromkeys(self.units + ([self.recruit] if self.recruit else [])))
        return {
            "player_tabs": ", ".join(dict.fromkeys(self.players + units)),
            "recruit_tab": self.recruit,
            "unit_tabs": "; ".join(f"{t}={roles.get(t, '')}" for t in units),
        }

    @discord.ui.button(label="Save tabs", style=discord.ButtonStyle.green, row=3)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        problems = await save_settings(self.bot, interaction, self.changes())
        await _report(interaction, "✅ **Tabs** saved. Units without a Discord role yet can get one under "
                      "**Squads & unit roles**.", problems)


class RolesView(_Guarded):
    PICKS = [("data_manager_role", "Data Manager role"), ("staff_role", "Staff role"), ("nco_role", "NCO role")]

    def __init__(self, bot):
        super().__init__(timeout=600)
        self.bot = bot
        for row, (key, label) in enumerate(self.PICKS):
            sel = discord.ui.RoleSelect(placeholder=f"{label} — now: {self._name(key)}", min_values=1, max_values=1,
                                        row=row)
            sel.callback = self._save(sel, key, label)
            self.add_item(sel)

    @staticmethod
    def _name(key):
        return "not set" if not settings.get(key) else "set"

    def _save(self, select, key, label):
        async def callback(interaction: discord.Interaction):
            role = select.values[0]
            await interaction.response.defer(ephemeral=True, thinking=True)
            problems = await save_settings(self.bot, interaction, {key: str(role.id)})
            await _report(interaction, f"✅ **{label}** is now {role.mention}.", problems)
        return callback


class ChannelsView(_Guarded):
    PICKS = [("promotion_channel", "Promotions announced in"), ("training_channel", "Training channel"),
             ("training_log_channel", "Training bans posted in"), ("audit_channel", "Audit log (every change)")]

    def __init__(self, bot):
        super().__init__(timeout=600)
        self.bot = bot
        for row, (key, label) in enumerate(self.PICKS):
            sel = discord.ui.ChannelSelect(placeholder=label, min_values=1, max_values=1, row=row,
                                           channel_types=[discord.ChannelType.text, discord.ChannelType.news])
            sel.callback = self._save(sel, key, label)
            self.add_item(sel)

    def _save(self, select, key, label):
        async def callback(interaction: discord.Interaction):
            channel = select.values[0]
            await interaction.response.defer(ephemeral=True, thinking=True)
            problems = await save_settings(self.bot, interaction, {key: str(channel.id)})
            await _report(interaction, f"✅ **{label}**: <#{channel.id}>", problems)
        return callback


class CommandsView(_Guarded):
    """Untick nothing / tick what to switch off. Two lists because Discord allows 25 per list."""

    def __init__(self, bot, names: list[str]):
        super().__init__(timeout=600)
        self.bot = bot
        off = set(settings.get("disabled_commands"))
        self.chosen: dict[int, list[str]] = {}
        halves = [names[:25], names[25:50]]
        for i, half in enumerate(h for h in halves if h):
            self.chosen[i] = [n for n in half if n in off]
            sel = discord.ui.Select(
                placeholder=f"Commands to switch OFF ({half[0]}–{half[-1]})", min_values=0, max_values=len(half),
                options=[discord.SelectOption(label=f"/{n}", value=n, default=n in off) for n in half], row=i)
            sel.callback = self._remember(sel, i)
            self.add_item(sel)

    def _remember(self, select, i):
        async def callback(interaction: discord.Interaction):
            self.chosen[i] = list(select.values)
            await interaction.response.defer()
        return callback

    @discord.ui.button(label="Save", style=discord.ButtonStyle.green, row=3)
    async def save(self, interaction: discord.Interaction, button: discord.ui.Button):
        off = sorted({n for names in self.chosen.values() for n in names})
        await interaction.response.defer(ephemeral=True, thinking=True)
        problems = await save_settings(self.bot, interaction, {"disabled_commands": ", ".join(off)})
        await _report(interaction, "✅ Switched off: " + (", ".join(f"/{n}" for n in off) or "nothing")
                      + "\n-# Discord may take a minute (or Ctrl+R) to update the command list.", problems)


# ── the panel ────────────────────────────────────────────────────────

class SetupPanel(_Guarded):
    def __init__(self, bot):
        super().__init__(timeout=900)
        self.bot = bot

    @discord.ui.button(label="Google Sheet", emoji="📄", style=discord.ButtonStyle.primary, row=0)
    async def sheet(self, interaction, button):
        await interaction.response.send_modal(SheetModal(self.bot))

    @discord.ui.button(label="Tabs", emoji="🗂️", style=discord.ButtonStyle.primary, row=0)
    async def tabs(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            titles = await sheets.all_tab_titles()
        except Exception:
            await interaction.followup.send("⚠️ The bot can't open the sheet — set it up under **Google Sheet** first.",
                                            ephemeral=True)
            return
        note = "" if len(titles) <= 25 else f"\n-# Only the first 25 of {len(titles)} tabs fit — use /settings for the rest."
        await interaction.followup.send("🗂️ Pick the tabs, then **Save tabs**." + note,
                                        view=TabsView(self.bot, titles), ephemeral=True)

    @discord.ui.button(label="Staff roles", emoji="👥", style=discord.ButtonStyle.primary, row=0)
    async def roles(self, interaction, button):
        await interaction.response.send_message("👥 Pick each role — it saves straight away.",
                                                view=RolesView(self.bot), ephemeral=True)

    @discord.ui.button(label="Channels", emoji="📢", style=discord.ButtonStyle.primary, row=0)
    async def channels(self, interaction, button):
        await interaction.response.send_message("📢 Pick each channel — it saves straight away.",
                                                view=ChannelsView(self.bot), ephemeral=True)

    @discord.ui.button(label="Ranks", emoji="🎖️", style=discord.ButtonStyle.secondary, row=1)
    async def ranks(self, interaction, button):
        await interaction.response.send_modal(RanksModal(self.bot))

    @discord.ui.button(label="Squads & unit roles", emoji="🪖", style=discord.ButtonStyle.secondary, row=1)
    async def squads(self, interaction, button):
        await interaction.response.send_modal(SquadsModal(self.bot))

    @discord.ui.button(label="Commands on/off", emoji="🔕", style=discord.ButtonStyle.secondary, row=1)
    async def commands(self, interaction, button):
        await interaction.response.send_message("🔕 Tick the commands to switch **off** in this server, then Save.",
                                                view=CommandsView(self.bot, all_command_names()), ephemeral=True)

    @discord.ui.button(label="Bot profile", emoji="🤖", style=discord.ButtonStyle.secondary, row=1)
    async def profile(self, interaction, button):
        await interaction.response.send_modal(ProfileModal(self.bot))

    @discord.ui.button(label="Refresh", emoji="🔄", style=discord.ButtonStyle.grey, row=2)
    async def refresh(self, interaction, button):
        await interaction.response.edit_message(content=panel_text(), view=self)


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:

    @tree.command(name="setup", description="Set the bot up for this server (NCOs and admins)")
    @app_commands.describe(avatar="(Optional) Upload the bot's profile picture for this server")
    async def setup_command(interaction: discord.Interaction, avatar: discord.Attachment | None = None):
        if not can_change_settings(interaction):
            await interaction.response.send_message("❌ Only NCOs and server admins can set the bot up.",
                                                    ephemeral=True)
            return
        if avatar is not None:
            if not (avatar.content_type or "").startswith("image/"):
                await interaction.response.send_message("❌ That file isn't an image.", ephemeral=True)
                return
            await interaction.response.defer(ephemeral=True, thinking=True)
            problems = await profile_service.apply_profile(interaction.guild, avatar_bytes=await avatar.read())
            await _report(interaction, "✅ Profile picture updated for this server.", problems)
            return
        await interaction.response.send_message(panel_text(), view=SetupPanel(bot), ephemeral=True,
                                                allowed_mentions=discord.AllowedMentions.none())
