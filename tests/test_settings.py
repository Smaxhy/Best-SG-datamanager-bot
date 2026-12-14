"""Per-bot settings: defaults are today's setup; another server can use its own sheet layout, ranks and roles."""

import copy
from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

import bot
import config
from commands import settings as settings_cmd
from services import role_service as rs
from services import settings_service as st
from services import sheets_service as sheets
from tests.fakes import FakeWorksheet, grid, install_sheets, put_section

CONFIG_ATTRS = ["GOOGLE_SPREADSHEET_ID", "DETACHMENT_SHEETS", "DATA_MANAGER_ROLE_ID", "STAFF_ROLE_ID", "NCO_ROLE_ID",
                "PROMOTION_CHANNEL_ID", "TRAINING_CHANNEL_ID", "TRAINING_BAN_LOG_CHANNEL_ID", "SCAN_HOURS",
                "ALLOWED_CHANNEL_IDS", "DISABLED_COMMANDS", "HOME_SERVER_ID", "VALID_RANKS"]
STRUCTS = [(sheets, "RANK_ORDER"), (sheets, "RANK_REQUIREMENTS"), (sheets, "SUBDIVISION_MAP"), (sheets, "UNIT_TABS"),
           (sheets, "RECRUIT_TAB"), (rs, "RANK_ROLES"), (rs, "UNIT_ROLES"), (rs, "SQUAD_ROLES"), (rs, "MANAGED"),
           (rs, "RANK_LADDER")]


@pytest.fixture(autouse=True)
def _restore(fresh_db):
    """Settings change module-wide state; put everything back after each test."""
    saved_cfg = {a: copy.deepcopy(getattr(config, a)) for a in CONFIG_ATTRS}
    saved = [(m, n, copy.deepcopy(getattr(m, n))) for m, n in STRUCTS]
    yield
    st._values.clear()
    for a, v in saved_cfg.items():
        setattr(config, a, v)
    for m, n, v in saved:
        obj = getattr(m, n)
        if isinstance(obj, dict):
            obj.clear(); obj.update(v)
        elif isinstance(obj, set):
            obj.clear(); obj.update(v)
        else:
            obj[:] = v


# ── defaults = today's setup ─────────────────────────────────────────

def test_defaults_reproduce_the_original_setup():
    before = {n: copy.deepcopy(getattr(m, n)) for m, n in STRUCTS}
    st._values.clear()
    st.apply()
    for m, n in STRUCTS:
        assert getattr(m, n) == before[n], n
    assert config.PROMOTION_CHANNEL_ID == 1511781917693972601
    assert config.TRAINING_CHANNEL_ID == 1475334069259735112


def test_parsing_and_validation():
    assert st.parse(st.BY_KEY["rank_requirements"], "PVT=4/1/0; PFC = 9 / 4 / 0.5") == {"PVT": (4, 1, 0), "PFC": (9, 4, 0.5)}
    assert st.parse(st.BY_KEY["squads"], "Alpha Co=1st,2nd; Bravo Co=3rd") == {"Alpha Co": ["1st", "2nd"], "Bravo Co": ["3rd"]}
    assert st.parse(st.BY_KEY["staff_role"], "<@&123456789012>") == 123456789012
    assert st.validate("ranks", "RCT") and st.validate("scan_hours", "lots")
    assert st.validate("staff_role", "staff") and st.validate("staff_role", "<@&123456789012>") is None
    assert st.unit_key("[D] ROOK") == "ROOK" and st.unit_key("Alpha Company") == "ALPHACOMPANY"


# ── a different server: own tabs, ranks, squads, role names ──────────

async def _other_server():
    await st.save("player_tabs", "Recruits, Alpha Company, Command")
    await st.save("recruit_tab", "Recruits")
    await st.save("unit_tabs", "Recruits=Recruit Corps; Alpha Company=Alpha Co")
    await st.save("squads", "Alpha Company=Red,Blue")
    await st.save("ranks", "TRN, PTE, CPL")
    await st.save("rank_requirements", "PTE=3/1/0; CPL=8/3/1")
    await st.save("rank_roles", "TRN=Trainee; PTE=Private; CPL=Corporal")
    await st.save("squad_role_format", "{squad} Team")


async def test_other_server_ranks_and_requirements():
    await _other_server()
    assert sheets.RANK_ORDER == {"CPL": 0, "PTE": 1, "TRN": 2} and sheets.lowest_rank() == "TRN"
    assert sheets.RANK_REQUIREMENTS["PTE"]["from"] == "TRN" and sheets.RANK_REQUIREMENTS["CPL"]["mp"] == 1
    assert sheets.rank_step_problem("TRN", "PTE", "x") is None
    assert "one rank at a time" in sheets.rank_step_problem("TRN", "CPL", "x")
    assert rs.RANK_LADDER == ["Trainee", "Private", "Corporal"]


async def test_other_server_tabs_squads_and_roles():
    await _other_server()
    assert sheets._is_ancillary("Recruits") and not sheets._is_ancillary("Alpha Company")
    assert sheets.is_sortable_tab("Alpha Company") and not sheets.is_sortable_tab("Command")
    assert sheets.sortable_tabs() == ["Recruits", "Alpha Company"]
    assert rs.UNIT_ROLES == {"RECRUITS": "Recruit Corps", "ALPHACOMPANY": "Alpha Co"}
    assert rs.SQUAD_ROLES == {"Red": "Red Team", "Blue": "Blue Team"}
    want, _, _ = rs.plan_for([{"unit": "ALPHACOMPANY", "squad": "Blue", "rank": "PTE"}])
    assert want == {"Alpha Co", "Blue Team", "Private"}


async def test_other_server_sheet_works_end_to_end(monkeypatch):
    await _other_server()
    values = grid(10, 20)
    values[0][1], values[0][9] = "RED TEAM", "BLUE TEAM"
    put_section(values, 1, 1, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"],
                [["TRN", "low", "L L", "0", "0", "0"], ["CPL", "boss", "B B", "0", "0", "0"]])
    put_section(values, 1, 9, ["RANK", "USERNAME", "LORE NAME", "EP", "TP", "MP"], [])
    alpha = FakeWorksheet("Alpha Company", values)
    rvals = grid(8, 10)
    put_section(rvals, 1, 1, ["USERNAME", "LORE NAME", "EP", "TP", "MP"], [["newbie", "N N", "3", "1", "0"]])
    recruits = FakeWorksheet("Recruits", rvals)
    install_sheets(monkeypatch, recruits, alpha)

    # sort: CPL above TRN
    await sheets.sort_ranks()
    assert [alpha.cell(r, 2) for r in (2, 3)] == ["boss", "low"]
    # roster: recruit tab without a rank column → lowest rank
    by = {p["username"]: p for p in await sheets.roster()}
    assert by["newbie"]["rank"] == "TRN" and by["boss"]["squad"] == "Red"
    # promote out of the recruit tab into the Blue squad
    result = await sheets.transfer_player(await sheets.find_player("newbie"), "Alpha Company", "Blue", "PTE")
    assert result["mode"] == "promotion"
    assert [alpha.cell(2, c) for c in (9, 10)] == ["PTE", "newbie"]


async def test_command_options_follow_the_settings():
    await _other_server()
    from commands import choices
    assert [c.value for c in choices.rank_choices()] == ["TRN", "PTE", "CPL"]
    assert [c.value for c in choices.detachment_choices()] == ["Alpha Company"]
    assert [c.name for c in choices.squad_choices()] == ["Red (Alpha Company)", "Blue (Alpha Company)"]
    assert [c.name for c in choices.sheet_choices()] == ["Recruits", "Alpha Company", "Command"]


# ── /settings: who, switching commands off, the home server ──────────

def _inter(roles=(), admin=False, guild_id=1):
    sent = []

    async def send(content=None, **kw):
        sent.append(content)

    async def noop(**kw):
        pass

    return SimpleNamespace(
        guild=SimpleNamespace(id=guild_id), guild_id=guild_id,
        user=SimpleNamespace(id=5, roles=[SimpleNamespace(id=r) for r in roles],
                             guild_permissions=SimpleNamespace(administrator=admin, manage_guild=False)),
        response=SimpleNamespace(send_message=send, defer=noop), followup=SimpleNamespace(send=send),
        channel=SimpleNamespace(name="c"), sent=sent,
    )


def _group():
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    rebuilt = []

    async def rebuild():
        rebuilt.append(True)

    client.rebuild_commands = rebuild
    settings_cmd.register(tree, client)
    return tree.get_command("settings"), rebuilt


@pytest.mark.parametrize("roles,admin,allowed", [((900,), False, True), ((), True, True), ((7,), False, False)])
async def test_only_ncos_and_admins_can_change_settings(monkeypatch, roles, admin, allowed):
    monkeypatch.setattr(config, "NCO_ROLE_ID", 900)
    group, _ = _group()
    inter = _inter(roles, admin)
    await group.get_command("set").callback(inter, app_commands.Choice(name="scan_hours", value="scan_hours"), "24")
    assert (config.SCAN_HOURS == 24) is allowed
    assert ("Only NCOs and server admins" in inter.sent[0]) is not allowed


async def test_changing_ranks_rebuilds_the_commands(monkeypatch):
    await st.save("nco_role", "<@&900000000001>")
    group, rebuilt = _group()
    inter = _inter((900000000001,))
    await group.get_command("set").callback(inter, app_commands.Choice(name="ranks", value="ranks"), "A, B, C")
    assert rebuilt and "✅ **ranks** is now: A, B, C" in inter.sent[0]
    inter = _inter((900000000001,))
    await group.get_command("reset").callback(inter, app_commands.Choice(name="ranks", value="ranks"))
    assert "RCT, PVT, PFC, LCPL" in inter.sent[0]


async def test_bad_values_are_refused(monkeypatch):
    monkeypatch.setattr(config, "NCO_ROLE_ID", 900)
    group, _ = _group()
    inter = _inter((900,))
    await group.get_command("set").callback(inter, app_commands.Choice(name="staff_role", value="staff_role"), "staff")
    assert inter.sent[0].startswith("❌")
    inter = _inter((900,))
    await group.get_command("set").callback(
        inter, app_commands.Choice(name="disabled_commands", value="disabled_commands"), "say, settings")
    assert "can't be switched off" in inter.sent[0]


async def test_switched_off_commands_disappear():
    await st.save("disabled_commands", "say, /purge")
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    bot.register_all(tree, client)
    names = {c.name for c in tree.get_commands()}
    assert "say" not in names and "purge" not in names and "settings" in names and "scan" in names


async def test_view_lists_every_setting(monkeypatch):
    monkeypatch.setattr(config, "NCO_ROLE_ID", 900)
    group, _ = _group()
    inter = _inter((900,))
    await group.get_command("view").callback(inter)
    text = "\n".join(inter.sent)
    assert all(f"**{s.key}**" in text for s in st.SPECS)


async def test_other_servers_are_refused(monkeypatch):
    monkeypatch.setattr(config, "HOME_SERVER_ID", 1)
    client = discord.Client(intents=discord.Intents.none())
    tree = bot.HomeServerTree(client)
    assert await tree.interaction_check(_inter(guild_id=1)) is True
    other = _inter(guild_id=2)
    assert await tree.interaction_check(other) is False and "different server" in other.sent[0]
