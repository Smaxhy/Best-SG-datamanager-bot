"""Discord roles follow the sheet — only rank, unit and squad roles, never anything else."""

from types import SimpleNamespace

import discord
import pytest
from discord import app_commands

from commands import fieldpromo, syncroles
from services import role_service as rs
from services import sheets_service as sheets
from tests.fakes import ancillary_sheet, bastion_sheet, install_sheets, rook_sheet


class Role:
    def __init__(self, rid, name, position):
        self.id, self.name, self.position = rid, name, position

    def __ge__(self, other):
        return self.position >= other.position

    def __repr__(self):
        return self.name


NAMES = ["Recruit", "Private", "Private First Class", "Lance Corporal",
         "Ancillary Company", "Rook Detachment", "Bastion Detachment",
         "Charlie Squad", "Delta Squad", "Alpha Squad", "Bravo Squad",
         "Rook Staff", "Ancillary Instructor", "Peacekeeper Squad", "Garrison Regiment"]


class Member:
    def __init__(self, mid, nick, roles, name=None):
        self.id, self.display_name, self.name, self.global_name = mid, nick, name or f"user{mid}", None
        self.roles, self.bot = list(roles), False

    async def add_roles(self, *roles, reason=None):
        self.roles += [r for r in roles if r not in self.roles]

    async def remove_roles(self, *roles, reason=None):
        self.roles = [r for r in self.roles if r not in roles]

    def names(self):
        return sorted(r.name for r in self.roles)


class Guild:
    def __init__(self, members, bot_position=100):
        self.roles = [Role(i + 1, n, 10 + i) for i, n in enumerate(NAMES)]
        self.by_name = {r.name: r for r in self.roles}
        self.members = members
        self.me = SimpleNamespace(top_role=Role(999, "Bot", bot_position))

    def r(self, *names):
        return [self.by_name[n] for n in names]


def sheet(monkeypatch, rook=(), delta=(), bastion_alpha=(), anc=()):
    return install_sheets(
        monkeypatch,
        rook_sheet(charlie=list(rook), delta=list(delta)),
        bastion_sheet(alpha=list(bastion_alpha)),
        ancillary_sheet(players=[list(p) + ["", ""] for p in anc]),
    )


# ── what someone should have ─────────────────────────────────────────

def test_plan_for_each_place():
    want, manage, _ = rs.plan_for([{"unit": "ANCILLARY", "squad": None, "rank": "RCT"}])
    assert want == {"Recruit", "Ancillary Company"} and "Charlie Squad" in manage
    want, _, _ = rs.plan_for([{"unit": "ROOK", "squad": "Delta", "rank": "PFC"}])
    assert want == {"Rook Detachment", "Delta Squad", "Private First Class"}
    want, manage, _ = rs.plan_for([{"unit": "ROOK", "squad": "Charlie", "rank": "SGT"}])
    assert want == {"Rook Detachment", "Charlie Squad"} and "Private" not in manage   # unknown rank: hands off
    assert rs.plan_for([]) == (set(), rs.MANAGED, None)                                 # left the sheet
    assert "more than one tab" in rs.plan_for([{"unit": "ROOK", "squad": None, "rank": "PVT"},
                                               {"unit": "ANCILLARY", "squad": None, "rank": "RCT"}])[2]


# ── syncing ──────────────────────────────────────────────────────────

async def test_promotion_swaps_rank_role_only(monkeypatch):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "Jessica Cruz", "0", "0", "0"]])
    g = Guild([])
    m = Member(1, "Jessica Cruz | Smaxhy", g.r("Private", "Rook Detachment", "Charlie Squad", "Rook Staff", "Garrison Regiment"))
    g.members = [m]
    lines = await rs.sync_players(g, ["Smaxhy"], "test")
    assert m.names() == sorted(["Private First Class", "Rook Detachment", "Charlie Squad", "Rook Staff", "Garrison Regiment"])
    assert lines == ["🎭 **Smaxhy** +Private First Class −Private"]


async def test_ancillary_to_rook_delta(monkeypatch):
    sheet(monkeypatch, delta=[["PVT", "Newbie", "N N", "0", "0", "0"]])
    g = Guild([])
    m = Member(2, "Nora Vance | Newbie", g.r("Recruit", "Ancillary Company", "Ancillary Instructor"))
    g.members = [m]
    await rs.sync_players(g, ["Newbie"], "test")
    assert m.names() == sorted(["Private", "Rook Detachment", "Delta Squad", "Ancillary Instructor"])


async def test_new_recruit_gets_recruit_roles(monkeypatch):
    sheet(monkeypatch, anc=[["RCT", "fresh", "F F", "0", "0", "0"]])
    g = Guild([])
    m = Member(3, "Fresh Face | fresh", g.r("Garrison Regiment"))
    g.members = [m]
    await rs.sync_players(g, ["fresh"], "test")
    assert m.names() == sorted(["Recruit", "Ancillary Company", "Garrison Regiment"])


async def test_bastion_alpha(monkeypatch):
    sheet(monkeypatch, bastion_alpha=[["LCPL", "boss", "B B", "0", "0", "0"]])
    g = Guild([])
    m = Member(4, "B B | boss", [])
    g.members = [m]
    await rs.sync_players(g, ["boss"], "test")
    assert m.names() == sorted(["Lance Corporal", "Bastion Detachment", "Alpha Squad"])


async def test_someone_not_on_the_three_tabs_keeps_every_role(monkeypatch):
    # e.g. on Medical / Valkyrie, removed with /deathlog, or a name that doesn't line up
    sheet(monkeypatch)
    g = Guild([])
    m = Member(5, "Gone | ghost", g.r("Private", "Rook Detachment", "Charlie Squad", "Rook Staff", "Peacekeeper Squad"))
    g.members = [m]
    before = m.names()
    assert await rs.sync_players(g, ["ghost"], "test") == []
    assert m.names() == before


async def test_a_sheet_that_fails_to_load_changes_nothing(monkeypatch):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "J C", "0", "0", "0"]])
    g = Guild([])
    m = Member(1, "J | Smaxhy", g.r("Private", "Rook Detachment", "Charlie Squad"))
    g.members = [m]

    async def flaky(cache=None, strict=True):
        raise sheets.IncompleteRoster("couldn't read [D] BASTION: 503")

    monkeypatch.setattr(sheets, "player_placements", flaky)
    lines = await rs.sync_players(g, ["Smaxhy"], "test")
    assert m.names() == ["Charlie Squad", "Private", "Rook Detachment"]
    assert "not updated" in lines[0]


async def test_a_missing_tab_counts_as_a_failed_load(monkeypatch):
    install_sheets(monkeypatch, rook_sheet(charlie=[["PVT", "Smaxhy", "J C", "0", "0", "0"]]))
    monkeypatch.setattr(sheets.config, "DETACHMENT_SHEETS", ["[D] ROOK", "[D] BASTION", "[C] ANCILLARY"])
    with pytest.raises(sheets.IncompleteRoster):
        await sheets.player_placements()


async def test_never_strips_a_pile_of_roles_in_one_go(monkeypatch):
    sheet(monkeypatch, anc=[["RCT", "odd", "O O", "0", "0", "0"]])
    g = Guild([])
    # Somehow has every rank and squad role — syncing would remove 7 at once
    m = Member(1, "O | odd", g.r("Private", "Private First Class", "Lance Corporal",
                                 "Charlie Squad", "Delta Squad", "Alpha Squad", "Bravo Squad"))
    g.members = [m]
    before = m.names()
    lines = await rs.sync_players(g, ["odd"], "test")
    assert m.names() == before and "would remove 7 roles" in lines[0]


async def test_deathlog_never_touches_roles():
    import inspect
    from commands import deathlog
    assert "role_service.report" not in inspect.getsource(deathlog)


async def test_unmatched_and_ambiguous_change_nothing(monkeypatch):
    sheet(monkeypatch, rook=[["PVT", "twin", "T T", "0", "0", "0"], ["PVT", "nobody", "N N", "0", "0", "0"]])
    g = Guild([])
    a, b = Member(6, "A | twin", []), Member(7, "B | twin", [])
    g.members = [a, b]
    lines = await rs.sync_players(g, ["twin", "nobody"], "test")
    assert a.roles == [] and b.roles == []
    assert any("more than one Discord member" in l for l in lines)
    assert any("**nobody** — not found in Discord" in l for l in lines)


async def test_matches_by_discord_username_too(monkeypatch):
    sheet(monkeypatch, rook=[["PVT", "Smaxhy", "J C", "0", "0", "0"]])
    g = Guild([])
    m = Member(8, "Some Nickname", [], name="smaxhy")
    g.members = [m]
    await rs.sync_players(g, ["Smaxhy"], "test")
    assert "Private" in m.names()


async def test_lore_part_of_nickname_is_not_used_to_match(monkeypatch):
    sheet(monkeypatch, rook=[["PVT", "Jessica", "J C", "0", "0", "0"]])
    g = Guild([])
    m = Member(9, "Jessica Cruz | Smaxhy", [])
    g.members = [m]
    lines = await rs.sync_players(g, ["Jessica"], "test")
    assert m.roles == [] and "not found in Discord" in lines[0]


async def test_role_above_the_bot_is_reported_not_crashed(monkeypatch):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "J C", "0", "0", "0"]])
    g = Guild([], bot_position=12)          # bot sits below "Private First Class" (12)
    m = Member(10, "J | Smaxhy", [])
    g.members = [m]
    lines = await rs.sync_players(g, ["Smaxhy"], "test")
    assert m.roles == []
    assert lines == ["⚠️ **Smaxhy** — the bot's role is below Charlie Squad, Private First Class, "
                     "Rook Detachment — move it higher"]


async def test_conflicting_sheet_rows_change_nothing(monkeypatch):
    sheet(monkeypatch, rook=[["PVT", "dupe", "D D", "0", "0", "0"]], anc=[["RCT", "dupe", "D D", "0", "0", "0"]])
    g = Guild([])
    m = Member(11, "D | dupe", g.r("Recruit"))
    g.members = [m]
    lines = await rs.sync_players(g, ["dupe"], "test")
    assert m.names() == ["Recruit"] and "more than one tab" in lines[0]


# ── /syncroles ───────────────────────────────────────────────────────

@pytest.fixture(autouse=True)
def _db(fresh_db):
    yield


@pytest.fixture(autouse=True)
def _staff(monkeypatch):
    monkeypatch.setattr(syncroles.config, "STAFF_ROLE_ID", 9911)
    monkeypatch.setattr(syncroles.config, "NCO_ROLE_ID", 9912)


def _interaction(guild, role_id=9911, uid=42):
    sent, views = [], []

    async def send(content=None, view=None, **kw):
        sent.append(content if content is not None else kw.get("embed"))
        views.append(view)

    async def noop(**kw):
        pass

    edits = []

    async def edit_message(**kw):
        edits.append(kw)

    return SimpleNamespace(
        guild=guild, user=SimpleNamespace(id=uid, roles=[SimpleNamespace(id=role_id)], mention=f"<@{uid}>"),
        response=SimpleNamespace(defer=noop, edit_message=edit_message, send_message=send),
        followup=SimpleNamespace(send=send), channel=SimpleNamespace(name="cmds"),
        message=SimpleNamespace(content="preview"), sent=sent, views=views, edits=edits,
    )


def _cb(module, name):
    client = discord.Client(intents=discord.Intents.none())
    tree = app_commands.CommandTree(client)
    module.register(tree, client)
    return tree.get_command(name).callback


async def test_syncroles_previews_then_applies(monkeypatch):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "J C", "0", "0", "0"]], anc=[["RCT", "fresh", "F F", "0", "0", "0"]])
    g = Guild([])
    smax = Member(1, "J | Smaxhy", g.r("Private", "Rook Detachment", "Charlie Squad"))
    fresh = Member(2, "F | fresh", g.r("Recruit", "Ancillary Company"))
    g.members = [smax, fresh]

    inter = _interaction(g)
    await _cb(syncroles, "syncroles")(inter)
    assert "nothing has changed yet" in inter.sent[0] and "**1** member to update" in inter.sent[0]
    assert "Private" in smax.names()                             # not applied yet

    press = _interaction(g)
    await inter.views[-1].apply_button.callback(press)
    assert "Private First Class" in smax.names() and "Private" not in smax.names()
    assert "Updated roles for **1** member" in press.sent[-1]


async def test_syncroles_is_staff_or_nco_only(monkeypatch):
    sheet(monkeypatch)
    inter = _interaction(Guild([]), role_id=7)
    await _cb(syncroles, "syncroles")(inter)
    assert "Only Staff or NCOs" in inter.sent[0]


async def test_fieldpromo_updates_roles(monkeypatch):
    monkeypatch.setattr(fieldpromo.config, "STAFF_ROLE_ID", 9911)
    sheet(monkeypatch, rook=[["PVT", "Smaxhy", "Jessica Cruz", "1", "0", "0"]])
    g = Guild([])
    m = Member(1, "Jessica Cruz | Smaxhy", g.r("Private", "Rook Detachment", "Charlie Squad"))
    g.members = [m]
    inter = _interaction(g)
    await _cb(fieldpromo, "fieldpromo")(inter, "Smaxhy", app_commands.Choice(name="PFC", value="PFC"))
    assert "Private First Class" in m.names() and "Private" not in m.names()
    # Roles change quietly: the only reply is the usual field-promotion message
    assert not any(isinstance(x, str) and "🎭" in x for x in inter.sent)
    assert [x.title for x in inter.sent if isinstance(x, discord.Embed)] == ["🎖️ Field Promotion"]


# ── calmer /syncroles + hands off Corporal and above ─────────────────

def _guild_with(*extra):
    g = Guild([])
    for i, name in enumerate(extra):
        role = Role(500 + i, name, 50 + i)
        g.roles.append(role)
        g.by_name[name] = role
    return g


async def test_gentle_sync_only_fixes_rank_roles(monkeypatch):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "J C", "0", "0", "0"]])
    g = Guild([])
    m = Member(1, "J | Smaxhy", g.r("Private", "Bastion Detachment"))   # wrong unit in Discord
    g.members = [m]
    changes, _, _ = await rs.plan_changes(g, gentle=True)
    (c,) = changes
    assert [r.name for r in c.add] == ["Private First Class"] and [r.name for r in c.remove] == ["Private"]
    # include_units (full) would also fix the unit + squad
    (full,), _, _ = await rs.plan_changes(g, gentle=False)
    assert {"Rook Detachment", "Charlie Squad"} <= {r.name for r in full.add}


async def test_gentle_sync_never_moves_anyone_down(monkeypatch):
    sheet(monkeypatch, rook=[["PVT", "Smaxhy", "J C", "0", "0", "0"]])
    g = Guild([])
    m = Member(1, "J | Smaxhy", g.r("Private First Class"))   # promoted in Discord before the sheet
    g.members = [m]
    (c,), _, _ = await rs.plan_changes(g, gentle=True)
    assert not c.changes and c.skipped_higher


@pytest.mark.parametrize("senior_role", ["Corporal", "Sergeant", "Staff Sergeant", "Second Lieutenant"])
async def test_corporal_or_above_in_discord_is_never_touched(monkeypatch, senior_role):
    sheet(monkeypatch, rook=[["PFC", "Smaxhy", "J C", "0", "0", "0"]])
    g = _guild_with(senior_role)
    m = Member(1, "J | Smaxhy", g.r("Private", senior_role, "Bastion Detachment"))
    g.members = [m]
    before = m.names()
    for gentle in (True, False):
        (c,), _, _ = await rs.plan_changes(g, gentle=gentle)
        assert c.senior and not c.changes
    assert await rs.sync_players(g, ["Smaxhy"], "promote") == [] and m.names() == before


async def test_rank_above_lcpl_on_the_sheet_is_never_touched(monkeypatch):
    sheet(monkeypatch, rook=[["SGT", "boss", "B B", "0", "0", "0"]])
    g = Guild([])
    m = Member(1, "B | boss", g.r("Lance Corporal"))
    g.members = [m]
    await rs.sync_players(g, ["boss"], "test")
    assert m.names() == ["Lance Corporal"]


def test_lance_corporal_is_not_senior():
    assert not rs.is_senior_role(Role(1, "Lance Corporal", 1))
    assert rs.is_senior_role(Role(2, "Corporal", 1)) and rs.is_senior_role(Role(3, "NCO", 1))
    assert not rs.is_senior_role(Role(4, "Recon Squad", 1)) and not rs.is_senior_role(Role(5, "Ancillary Company", 1))


def test_preview_lists_only_changes_and_counts_the_rest():
    lines = syncroles.preview_lines(
        [rs.RoleChange("a", add=[Role(1, "Private", 1)]),
         rs.RoleChange("b"), rs.RoleChange("c", senior=True), rs.RoleChange("d", skipped_higher=True)],
        missing=["x", "y"], ambiguous=[])
    assert lines[0] == "**1** member to update" and lines[2] == "🎭 **a** +Private"
    assert lines[-1] == ("-# 1 already correct · 1 Corporal or above — left alone · "
                         "1 ranked higher in Discord than on the sheet — left alone · 2 not found in Discord")
