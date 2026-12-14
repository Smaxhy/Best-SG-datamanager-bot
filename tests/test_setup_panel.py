"""/setup control panel, bot profile (name / picture / about me) and status."""

from types import SimpleNamespace

import discord
import pytest

import config
from commands import setup
from services import profile_service as prof
from services import settings_service as st
from tests.test_settings import _restore  # noqa: F401  (restores settings after each test)


def _inter(admin=True, guild=None):
    sent = []

    async def send(content=None, **kw):
        sent.append(content)

    async def defer(**kw):
        pass

    done = {"v": False}

    async def send_and_mark(content=None, **kw):
        done["v"] = True
        sent.append(content)

    return SimpleNamespace(
        guild=guild or SimpleNamespace(id=1, me=None), guild_id=1,
        user=SimpleNamespace(id=5, roles=[], guild_permissions=SimpleNamespace(administrator=admin, manage_guild=False),
                             __str__=lambda s: "Max"),
        response=SimpleNamespace(send_message=send_and_mark, defer=defer, is_done=lambda: done["v"]),
        followup=SimpleNamespace(send=send), channel=SimpleNamespace(name="c"), sent=sent,
    )


class Bot:
    def __init__(self):
        self.rebuilt = 0
        self.presence = []

    async def rebuild_commands(self):
        self.rebuilt += 1

    async def change_presence(self, **kw):
        self.presence.append(kw)


def test_sheet_link_or_id():
    sid = "1gZRy4HY6kCOd4WkCgK9C3e4s8V4vC-K4R4ywvRr_0C8"
    assert setup.sheet_id_from(f"https://docs.google.com/spreadsheets/d/{sid}/edit#gid=0") == sid
    assert setup.sheet_id_from(f"  {sid} ") == sid
    assert setup.sheet_id_from("my sheet") == ""


async def test_ranks_form_is_prefilled_and_saves():
    bot = Bot()
    modal = setup.RanksModal(bot)
    assert modal.boxes["ranks"].default == "RCT, PVT, PFC, LCPL"
    modal.boxes["ranks"]._value = "TRN, PTE, CPL"
    modal.boxes["rank_requirements"]._value = "PTE=3/1/0; CPL=8/3/1"
    modal.boxes["rank_roles"]._value = "TRN=Trainee; PTE=Private; CPL=Corporal"
    modal.boxes["first_promotion_note"]._value = "Exam"
    inter = _inter()
    await modal.on_submit(inter)
    assert st.get("ranks") == ["TRN", "PTE", "CPL"] and bot.rebuilt == 1
    assert "✅ **Ranks** saved." in inter.sent[-1]


async def test_bad_form_saves_nothing():
    modal = setup.RanksModal(Bot())
    modal.boxes["ranks"]._value = "ONLYONE"
    for k in ("rank_requirements", "rank_roles", "first_promotion_note"):
        modal.boxes[k]._value = st.raw(k)
    inter = _inter()
    await modal.on_submit(inter)
    assert inter.sent[0].startswith("❌") and not st.is_custom("ranks")


async def test_tabs_picker_saves_players_recruits_and_units():
    view = setup.TabsView(Bot(), ["Recruits", "Alpha Company", "Bravo Company", "Notes"])
    view.players, view.recruit, view.units = ["Alpha Company", "Bravo Company"], "Recruits", ["Alpha Company"]
    assert view.changes() == {"player_tabs": "Alpha Company, Bravo Company, Recruits", "recruit_tab": "Recruits",
                              "unit_tabs": "Alpha Company=; Recruits="}
    inter = _inter()
    await view.save.callback(inter)
    assert st.get("recruit_tab") == "Recruits" and "✅ **Tabs** saved." in inter.sent[-1]


async def test_role_and_channel_pickers_save_straight_away():
    bot = Bot()
    view = setup.RolesView(bot)
    nco = next(i for i in view.children if "NCO" in i.placeholder)
    nco._values = [SimpleNamespace(id=900000000123, mention="<@&900000000123>")]
    inter = _inter()
    await nco.callback(inter)
    assert config.NCO_ROLE_ID == 900000000123 and "NCO role" in inter.sent[-1]

    view = setup.ChannelsView(bot)
    audit = next(i for i in view.children if "Audit" in i.placeholder)
    audit._values = [SimpleNamespace(id=700000000001)]
    inter = _inter()
    await audit.callback(inter)
    assert st.get("audit_channel") == 700000000001


async def test_commands_picker_covers_everything_and_saves():
    names = setup.all_command_names()
    assert "setup" not in names and "settings" not in names and "scan" in names and len(names) > 25
    bot = Bot()
    view = setup.CommandsView(bot, names)
    view.chosen = {0: ["add"], 1: ["whois"]}
    await view.save.callback(_inter())
    assert config.DISABLED_COMMANDS == {"add", "whois"} and bot.rebuilt == 1


async def test_only_ncos_and_admins_can_use_the_panel():
    view = setup.SetupPanel(Bot())
    inter = _inter(admin=False)
    assert await view.interaction_check(inter) is False and "Only NCOs" in inter.sent[0]


def test_checklist_marks_what_is_set():
    lines = setup.checklist()
    assert lines[0].startswith("✅ **Google Sheet**") or lines[0].startswith("⚪ **Google Sheet**")
    assert any("**Ranks** — RCT → PVT → PFC → LCPL" in l for l in lines)


# ── profile + status ─────────────────────────────────────────────────

class Me:
    def __init__(self, fail_full=False):
        self.edits, self.fail_full = [], fail_full

    async def edit(self, **fields):
        if self.fail_full and ("avatar" in fields or "bio" in fields):
            raise discord.HTTPException(SimpleNamespace(status=400, reason="x"), "not allowed")
        self.edits.append(fields)


async def test_profile_form_sets_name_picture_bio_and_status(monkeypatch):
    async def fake_fetch(url):
        return b"PNG"

    monkeypatch.setattr(prof, "fetch_image", fake_fetch)
    bot, me = Bot(), Me()
    modal = setup.ProfileModal(bot)
    for k, v in {"bot_nickname": "Rook Bot", "bot_avatar_url": "https://img/x.png", "bot_bio": "Logs points",
                 "bot_activity": "watching: the logs", "bot_status": "idle"}.items():
        modal.boxes[k]._value = v
    inter = _inter(guild=SimpleNamespace(id=1, me=me))
    await modal.on_submit(inter)
    assert me.edits == [{"nick": "Rook Bot", "bio": "Logs points", "avatar": b"PNG"}]
    (presence,) = bot.presence
    assert presence["status"] == discord.Status.idle
    assert presence["activity"].type == discord.ActivityType.watching and presence["activity"].name == "the logs"


async def test_profile_falls_back_to_just_the_nickname():
    await st.save("bot_nickname", "Rook Bot")
    await st.save("bot_bio", "hi")
    me = Me(fail_full=True)
    problems = await prof.apply_profile(SimpleNamespace(me=me))
    assert me.edits == [{"nick": "Rook Bot"}] and "only the nickname" in problems[0]


async def test_setup_avatar_upload():
    me = Me()
    att = SimpleNamespace(content_type="image/png")

    async def read():
        return b"IMG"

    att.read = read
    client = discord.Client(intents=discord.Intents.none())
    tree = discord.app_commands.CommandTree(client)
    setup.register(tree, Bot())
    inter = _inter(guild=SimpleNamespace(id=1, me=me))
    await tree.get_command("setup").callback(inter, att)
    assert me.edits[0]["avatar"] == b"IMG" and "Profile picture updated" in inter.sent[-1]


@pytest.mark.parametrize("text,kind,name", [
    ("watching: the logs", discord.ActivityType.watching, "the logs"),
    ("Playing Roblox", discord.ActivityType.playing, "Roblox"),
    ("listening to: orders", discord.ActivityType.listening, "orders"),
    ("custom: Counting points", discord.ActivityType.custom, "Counting points"),
    ("Counting points", discord.ActivityType.custom, "Counting points"),
])
def test_activity_text(text, kind, name):
    a = prof.parse_activity(text)
    assert a.type == kind and a.name == name


def test_status_and_empty_activity():
    assert prof.parse_activity("") is None
    assert prof.parse_status("dnd") == discord.Status.dnd and prof.parse_status("weird") == discord.Status.online
    assert st.validate("bot_status", "sleepy") and st.validate("bot_avatar_url", "not a link")
    assert st.validate("bot_nickname", "x" * 33) and st.validate("bot_nickname", "Rook Bot") is None
