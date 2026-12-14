"""
Keep Discord roles in line with the sheet (Ancillary, Rook and Bastion only).

The bot only ever adds or removes these roles — never Staff, Instructor,
Peacekeeper, Cannoneer, Garrison Regiment or anything else:

    rank   RCT → Recruit, PVT → Private, PFC → Private First Class, LCPL → Lance Corporal
    unit   Ancillary → Ancillary Company, Rook → Rook Detachment, Bastion → Bastion Detachment
    squad  Charlie / Delta / Alpha / Bravo → "<name> Squad"

Players are matched to Discord members by the username after the "|" in
their server nickname ("Jessica Cruz | Smaxhy"), or their Discord username.
Nobody is ever guessed: no match or two matches means no change, reported.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field

import discord

from parser.names import name_key
from services import sheets_service as sheets

logger = logging.getLogger("bot.roles")

RANK_ROLES = {"RCT": "Recruit", "PVT": "Private", "PFC": "Private First Class", "LCPL": "Lance Corporal"}
UNIT_ROLES = {"ANCILLARY": "Ancillary Company", "ROOK": "Rook Detachment", "BASTION": "Bastion Detachment"}
SQUAD_ROLES = {"Charlie": "Charlie Squad", "Delta": "Delta Squad", "Alpha": "Alpha Squad", "Bravo": "Bravo Squad"}
MANAGED = set(RANK_ROLES.values()) | set(UNIT_ROLES.values()) | set(SQUAD_ROLES.values())


# ── What someone should have ─────────────────────────────────────────

def plan_for(places: list[dict]) -> tuple[set[str], set[str], str | None]:
    """
    (roles they should have, roles this sync may change, problem) for a
    player's sheet rows. No rows (left the sheet) → remove every managed role.
    A rank the bot doesn't know (SGT…) leaves rank roles alone.
    """
    if not places:
        return set(), set(MANAGED), None

    units = {p["unit"] for p in places}
    if len(units) > 1:
        names = " & ".join(sorted(u.title() for u in units))
        return set(), set(), f"on more than one tab ({names}) — fix the sheet first"
    unit = units.pop()
    want = {UNIT_ROLES[unit]}
    manage = set(UNIT_ROLES.values())

    squads = {p["squad"] for p in places if p["squad"]}
    if unit == sheets.recruit_unit():
        manage |= set(SQUAD_ROLES.values())          # recruits have no squad
    elif len(squads) == 1:
        want.add(SQUAD_ROLES[squads.pop()])
        manage |= set(SQUAD_ROLES.values())
    elif len(squads) > 1:
        return set(), set(), f"in more than one squad ({' & '.join(sorted(squads))}) — fix the sheet first"

    ranks = {p["rank"] for p in places if p["rank"]}
    if len(ranks) > 1:
        return set(), set(), f"has different ranks on the sheet ({', '.join(sorted(ranks))})"
    if ranks and (rank := ranks.pop()) in RANK_ROLES:
        want.add(RANK_ROLES[rank])
        manage |= set(RANK_ROLES.values())

    return want, manage, None


# ── Who they are in Discord ──────────────────────────────────────────

def _member_keys(member) -> set[str]:
    """Names a member can be found by: the part after "|" in their nickname,
    the whole nickname, and their Discord username / display name."""
    keys = set()
    nick = getattr(member, "display_name", "") or ""
    if "|" in nick:
        keys.add(name_key(nick.rsplit("|", 1)[1]))
    keys.add(name_key(nick))
    for attr in ("name", "global_name"):
        if getattr(member, attr, None):
            keys.add(name_key(getattr(member, attr)))
    keys.discard("")
    return keys


def build_index(members) -> dict[str, list]:
    index: dict[str, list] = {}
    for m in members:
        if getattr(m, "bot", False):
            continue
        for k in _member_keys(m):
            index.setdefault(k, []).append(m)
    return index


def find_member(index: dict[str, list], username: str):
    """The one member for *username*, None if nobody, "ambiguous" if several."""
    found = {id(m): m for m in index.get(name_key(username), [])}
    if not found:
        return None
    if len(found) > 1:
        return "ambiguous"
    return next(iter(found.values()))


# ── Changing roles ───────────────────────────────────────────────────

@dataclass
class RoleChange:
    username: str
    member: object = None
    add: list = field(default_factory=list)       # discord.Role
    remove: list = field(default_factory=list)
    problem: str | None = None
    skipped_higher: bool = False                  # Discord rank already above the sheet's
    senior: bool = False                          # Corporal or above — never touched

    @property
    def changes(self) -> bool:
        return bool(self.add or self.remove)

    def describe(self) -> str:
        if self.problem:
            return f"⚠️ **{self.username}** — {self.problem}"
        parts = [f"+{r.name}" for r in self.add] + [f"−{r.name}" for r in self.remove]
        return f"🎭 **{self.username}** " + (" ".join(parts) if parts else "— already correct")


def _role_lookup(guild) -> dict[str, object]:
    return {r.name.casefold(): r for r in guild.roles}


RANK_LADDER = ["Recruit", "Private", "Private First Class", "Lance Corporal"]   # low → high

# Corporal and above (NCOs and officers) are never touched by any role sync.
SENIOR_WORDS = ("corporal", "sergeant", "lieutenant", "captain", "major", "colonel",
                "general", "commander", "officer", "nco")


def is_senior_role(role, nco_role_id: int = 0) -> bool:
    name = role.name.casefold()
    if name == "lance corporal":
        return False
    words = set(re.findall(r"[a-z]+", name))
    return bool(nco_role_id) and role.id == nco_role_id or bool(words & set(SENIOR_WORDS))


def is_senior(member, places: list[dict]) -> bool:
    """Corporal or higher in Discord, or a rank above LCPL on the sheet (CPL, SGT…)."""
    import config
    if any(is_senior_role(r, config.NCO_ROLE_ID) for r in member.roles):
        return True
    return any(p.get("rank") and p["rank"].upper() not in RANK_ROLES for p in places)


def diff(guild, member, username: str, places: list[dict], gentle: bool = False) -> RoleChange:
    """
    The role changes that bring *member* in line with the sheet.
    gentle (bulk /syncroles default): rank roles only, and never moves someone
    DOWN — if Discord already shows a higher rank than the sheet, leave it.
    """
    change = RoleChange(username=username, member=member)
    if is_senior(member, places):
        change.senior = True          # Corporal or above — hands off completely
        return change
    want, manage, problem = plan_for(places)
    if problem:
        change.problem = problem
        return change

    roles = _role_lookup(guild)
    have = {r.id for r in member.roles}
    if gentle:
        manage &= set(RANK_ROLES.values())
        want &= manage
        sheet_rank = next((RANK_LADDER.index(n) for n in want if n in RANK_LADDER), None)
        held = [RANK_LADDER.index(r.name) for r in member.roles if r.name in RANK_LADDER]
        if sheet_rank is None or (held and max(held) > sheet_rank):
            change.skipped_higher = bool(held) and sheet_rank is not None
            return change
    top = guild.me.top_role
    blocked, missing = [], []
    for name in sorted(manage):
        role = roles.get(name.casefold())
        if role is None:
            if name in want:
                missing.append(name)
            continue
        should = name in want
        if should == (role.id in have):
            continue
        if role >= top:
            blocked.append(role.name)
            continue
        (change.add if should else change.remove).append(role)
    notes = []
    if missing:
        notes.append(f"no role called {', '.join(missing)} in the server")
    if blocked:
        notes.append(f"the bot's role is below {', '.join(blocked)} — move it higher")
    if notes and not change.changes:
        change.problem = "; ".join(notes)
    return change


async def apply(change: RoleChange, reason: str) -> RoleChange:
    try:
        if change.add:
            await change.member.add_roles(*change.add, reason=reason)
        if change.remove:
            await change.member.remove_roles(*change.remove, reason=reason)
    except discord.Forbidden:
        change.problem = "missing permission (the bot needs Manage Roles and to sit above these roles)"
        change.add, change.remove = [], []
    except discord.HTTPException as exc:
        change.problem = f"Discord error: {exc}"
        change.add, change.remove = [], []
    return change


async def plan_changes(guild, usernames: list[str] | None = None, gentle: bool = False,
                       left_sheet: bool = False) -> tuple[list[RoleChange], list[str], list[str]]:
    """
    Work out role changes from the sheet. *usernames* = only these players
    (e.g. after a promotion); None = everyone on Ancillary, Rook and Bastion.

    Someone not found on Ancillary / Rook / Bastion is left completely alone —
    they may be on another tab (Medical, Valkyrie…) or the name may not line
    up. (left_sheet=True would treat them as gone and take their managed roles;
    no command uses it — /deathlog deliberately leaves roles alone.) If any of the three tabs
    can't be read, this raises instead of guessing from a partial sheet.
    Returns (changes incl. problems, not in Discord, ambiguous).
    """
    people = await sheets.player_placements(strict=True)
    index = build_index(guild.members)
    if usernames is None:
        targets = [(p["username"], p["places"]) for p in people.values()]
    else:
        targets = []
        for u in dict.fromkeys(usernames):
            places = people.get(name_key(u), {}).get("places", [])
            if places or left_sheet:
                targets.append((u, places))
            else:
                logger.info("Role sync: %s isn't on Ancillary/Rook/Bastion — roles left alone.", u)

    changes, missing, ambiguous = [], [], []
    for username, places in targets:
        member = find_member(index, username)
        if member is None:
            missing.append(username)
        elif member == "ambiguous":
            ambiguous.append(username)
        else:
            changes.append(diff(guild, member, username, places, gentle=gentle))
    return changes, missing, ambiguous


MAX_REMOVALS = 2   # outside /deathlog: an old rank role + an old unit/squad role at most


async def sync_players(guild, usernames: list[str], reason: str, left_sheet: bool = False) -> list[str]:
    """Bring these players' roles in line with the sheet now. Returns report lines."""
    if guild is None or not usernames:
        return []
    try:
        changes, missing, ambiguous = await plan_changes(guild, usernames, left_sheet=left_sheet)
    except Exception:
        logger.exception("Role sync failed for %s.", usernames)
        return ["⚠️ Discord roles not updated (something went wrong — check the logs, or run /syncroles)."]
    lines = []
    for change in changes:
        # Safety net: a promotion / transfer swaps at most a rank role and a unit-or-squad
        # role. Anything bigger outside /deathlog means something's off — don't do it.
        if not left_sheet and len(change.remove) > MAX_REMOVALS + (1 if change.add else 0):
            change.problem = (f"would remove {len(change.remove)} roles "
                              f"({', '.join(r.name for r in change.remove)}) — not done, check /whois")
            change.add, change.remove = [], []
        if change.changes:
            await apply(change, reason)
        if change.changes or change.problem:
            lines.append(change.describe())
    lines += [f"⚠️ **{u}** — not found in Discord (nickname should end in \"| {u}\")" for u in missing]
    lines += [f"⚠️ **{u}** — more than one Discord member matches, roles not changed" for u in ambiguous]
    return lines


async def report(interaction, usernames: list[str], reason: str, left_sheet: bool = False) -> None:
    """
    Sync roles after a command, quietly: nothing is posted in Discord (the
    command's own reply stays as it was). What changed, and anything that
    couldn't be done, goes to the bot's log; /syncroles shows it on demand.
    Never raises.
    """
    try:
        for line in await sync_players(interaction.guild, usernames, reason, left_sheet=left_sheet):
            logger.info("Role sync (%s): %s", reason, line)
    except Exception:
        logger.exception("Role sync after command failed.")
