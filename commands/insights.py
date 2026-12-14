"""
/eligible — who meets the requirements for their next rank
/whois    — everything about one player in one card
/inactive — players with no counted logs in the last N days
/logcount — how many logs each player had counted recently (spot abuse)

All read-only. Ancillary, Rook and Bastion only.
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

import discord
from discord import app_commands

import config
from commands.scan import _send, chunk_lines, has_required_role
from parser.names import name_key
from services import database_service as db
from services import role_service
from services import sheets_service as sheets

def _unit_name(unit: str) -> str:
    return unit.title()


def next_rank(rank: str | None) -> str | None:
    cur = (rank or sheets.lowest_rank()).upper()
    if cur not in sheets.RANK_ORDER:
        return None
    return next((r for r, i in sheets.RANK_ORDER.items() if i == sheets.RANK_ORDER[cur] - 1), None)


def eligibility(p: dict) -> tuple[str, str, list[str]] | None:
    """
    (next rank, "ready" | "points", what's missing) for a roster row, or None
    if there's no next rank. "points" = has the points but still needs the
    exam / scouting (RCT → PVT).
    """
    nxt = next_rank(p["rank"])
    if nxt is None:
        return None
    req = sheets.RANK_REQUIREMENTS[nxt]
    short = [f"{label} {have}/{need}" for label, have, need in
             (("EP", p["ep"], req["ep"]), ("TP", p["tp"], req["tp"]), ("MP", p["mp"], req["mp"]))
             if need and have < need]
    if short:
        return nxt, "short", short
    missing = []
    first_promotion = next((r for r, i in sheets.RANK_ORDER.items() if i == len(sheets.RANK_ORDER) - 2), None)
    if nxt == first_promotion:
        if p.get("exam") is not True:
            missing.append("exam" if p.get("exam") is False else "exam (not on sheet — check)")
        if p.get("scouted") is not True:
            missing.append("scouted" if p.get("scouted") is False else "scouted (not on sheet — check)")
    return nxt, ("points" if missing else "ready"), missing


def _where(p: dict) -> str:
    return _unit_name(p["unit"]) + (f" {p['squad']}" if p.get("squad") else "")


def _as_utc(when: datetime) -> datetime:
    return when if when.tzinfo else when.replace(tzinfo=timezone.utc)


def register(tree: app_commands.CommandTree, bot: discord.Client) -> None:
    register_logcount(tree)

    # ── /eligible ────────────────────────────────────────────────────
    @tree.command(name="eligible", description="Players who meet the requirements for their next rank")
    async def eligible_command(interaction: discord.Interaction):
        if not has_required_role(interaction):
            await interaction.response.send_message("❌ You do not have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        ready, points_only, locked = [], [], 0
        for p in await sheets.roster():
            result = eligibility(p)
            if result is None or result[1] == "short":
                continue
            if await db.is_ranklocked(p["username"]):
                locked += 1
                continue
            nxt, status, missing = result
            line = f"• **{p['username']}** ({_where(p)}) {p['rank'] or sheets.lowest_rank()} → **{nxt}** · EP {p['ep']} TP {p['tp']} MP {p['mp']}"
            if status == "ready":
                ready.append(line)
            else:
                points_only.append(line + f" — needs {', '.join(missing)}")

        lines = [f"**✅ Ready to promote ({len(ready)})**"] + (ready or ["Nobody right now."])
        if points_only:
            lines += ["", f"**🟡 Has the points, still needs ({len(points_only)})**"] + points_only
        if locked:
            lines += ["", f"-# {locked} rank-locked player(s) left out"]
        for chunk in chunk_lines("**⬆️ Eligible for promotion** — Ancillary, Rook & Bastion", lines):
            await _send(interaction, chunk, allowed_mentions=discord.AllowedMentions.none())

    # ── /whois ───────────────────────────────────────────────────────
    @tree.command(name="whois", description="Everything about a player: sheet, rank, points, locks, Discord")
    @app_commands.describe(username="The player's in-game username (or lore name)")
    async def whois_command(interaction: discord.Interaction, username: str):
        if not has_required_role(interaction):
            await interaction.response.send_message("❌ You do not have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        player = await sheets.find_player(username)
        if player is None:
            await interaction.followup.send(f"❌ **{username}** isn't on any sheet.")
            return

        rows = [p for p in await sheets.roster() if name_key(p["username"]) == name_key(player.username)]
        embed = discord.Embed(title=f"👤 {player.username}", description=f"*{player.lore_name or 'no lore name'}*",
                              colour=discord.Colour.blurple())
        if rows:
            for p in rows:
                extra = []
                if p["exam"] is not None:
                    extra.append(f"Exam {'✅' if p['exam'] else '❌'}")
                if p["scouted"] is not None:
                    extra.append(f"Scouted {'✅' if p['scouted'] else '❌'}")
                embed.add_field(
                    name=f"{_where(p)} — row {p['row']}",
                    value=f"**{p['rank'] or '—'}** · EP {p['ep']} · TP {p['tp']} · MP {p['mp']}"
                          + (f"\n{' · '.join(extra)}" if extra else ""),
                    inline=False,
                )
                result = eligibility(p)
                if result:
                    nxt, status, missing = result
                    embed.add_field(name="Next rank", value={
                        "ready": f"✅ Ready for **{nxt}**",
                        "points": f"🟡 Points ready for **{nxt}**, needs {', '.join(missing)}",
                        "short": f"**{nxt}** — still needs {', '.join(missing)}",
                    }[status], inline=False)
        else:
            embed.add_field(name=player.sheet_name, value=f"**{player.rank or '—'}** · EP {player.ep} · TP {player.tp} · MP {player.mp}", inline=False)

        lock = await db.is_ranklocked(player.username)
        ban = await db.is_trainingbanned(player.username)
        status = []
        if lock:
            status.append("🔒 Rank-locked" + (f" — {lock.reason}" if lock.reason else ""))
        if ban:
            status.append("🚫 Training banned" + (f" — {ban.reason}" if ban.reason else ""))
        embed.add_field(name="Status", value="\n".join(status) or "No locks or bans", inline=False)

        member = role_service.find_member(role_service.build_index(getattr(interaction.guild, "members", [])), player.username)
        embed.add_field(name="Discord", value=(
            "Not found (nickname should end in “| Username”)" if member is None
            else "More than one member matches" if member == "ambiguous"
            else f"{member.display_name}"), inline=True)

        credits = await db.last_credit_by_player(datetime(2000, 1, 1, tzinfo=timezone.utc))
        last = credits.get(player.username.lower())
        embed.add_field(name="Last counted log", value=f"<t:{int(_as_utc(last).timestamp())}:R>" if last else "None on record",
                        inline=True)
        await interaction.followup.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())

    # ── /inactive ────────────────────────────────────────────────────
    @tree.command(name="inactive", description="Players with no counted logs in the last N days")
    @app_commands.describe(days="How many days without a log (default 14)")
    async def inactive_command(interaction: discord.Interaction, days: app_commands.Range[int, 1, 365] = 14):
        if not has_required_role(interaction):
            await interaction.response.send_message("❌ You do not have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        since = datetime.now(timezone.utc) - timedelta(days=days)
        active = {k for k, when in (await db.last_credit_by_player(since)).items() if _as_utc(when) >= since}
        by_unit: dict[str, list[str]] = {}
        seen = set()
        for p in await sheets.roster():
            key = p["username"].lower()
            if key in active or key in seen:
                continue
            seen.add(key)
            by_unit.setdefault(_where(p).split()[0], []).append(p["username"])

        total = sum(len(v) for v in by_unit.values())
        lines = []
        ok, storage = config.storage_status()
        if not ok:
            lines += [f"⚠️ {storage} — this list only covers logs counted since the last redeploy.", ""]
        if not total:
            lines.append(f"✅ Everyone has had a log counted in the last {days} days.")
        for unit, names in sorted(by_unit.items()):
            lines.append(f"**{unit} ({len(names)})**")
            lines.append(", ".join(sorted(names, key=str.lower)))
        for chunk in chunk_lines(f"**💤 No counted logs in {days} days — {total} player(s)**", lines):
            await _send(interaction, chunk, allowed_mentions=discord.AllowedMentions.none())


def logcount_lines(credits: list[dict], days: int, username: str | None, guild_id: int | None,
                   limit: int = 5) -> list[str]:
    if username:
        if not credits:
            return [f"No counted logs for **{username}** in the last {days} day(s)."]
        ep = sum(c["ep"] for c in credits)
        tp = sum(c["tp"] for c in credits)
        mp = sum(c["mp"] for c in credits)
        lines = [f"**{len(credits)} log(s)** · EP +{ep:g} · TP +{tp:g} · MP +{mp:g}", ""]
        for c in credits[:40]:
            when = int(_as_utc(c["when"]).timestamp())
            link = (f" · [log](https://discord.com/channels/{guild_id}/{c['channel_id']}/{c['message_id']})"
                    if guild_id else "")
            pts = " ".join(f"+{v:g} {k}" for k, v in (("EP", c["ep"]), ("TP", c["tp"]), ("MP", c["mp"])) if v) or "+0"
            lines.append(f"• <t:{when}:f> — {pts} · by {c['dm']}{link}")
        if len(credits) > 40:
            lines.append(f"… and {len(credits) - 40} more")
        return lines

    per: dict[str, dict] = {}
    for c in credits:
        p = per.setdefault(c["username"].lower(), {"name": c["username"], "n": 0, "ep": 0, "tp": 0, "mp": 0})
        p["n"] += 1
        p["ep"] += c["ep"]
        p["tp"] += c["tp"]
        p["mp"] += c["mp"]
    if not per:
        return [f"No counted logs in the last {days} day(s)."]
    ranked = sorted(per.values(), key=lambda p: (-p["n"], p["name"].lower()))
    lines = []
    for i, p in enumerate(ranked[:30], 1):
        flag = " 🚨" if p["n"] > limit * days else ""
        lines.append(f"{i}. **{p['name']}** — {p['n']} log(s) · EP +{p['ep']:g} TP +{p['tp']:g} MP +{p['mp']:g}{flag}")
    if len(ranked) > 30:
        lines.append(f"… and {len(ranked) - 30} more players")
    return lines


def register_logcount(tree: app_commands.CommandTree) -> None:
    @tree.command(name="logcount", description="How many logs players had counted recently — spot anyone abusing it")
    @app_commands.describe(days="How far back to look (default 7)",
                           username="(Optional) One player — lists each of their logs")
    async def logcount_command(interaction: discord.Interaction, days: app_commands.Range[int, 1, 90] = 7,
                               username: str | None = None):
        if not has_required_role(interaction):
            await interaction.response.send_message("❌ You do not have permission to use this command.", ephemeral=True)
            return
        await interaction.response.defer()
        since = datetime.now(timezone.utc) - timedelta(days=days)
        credits = await db.credits_since(since, username)
        from services.discord_service import log_alert_settings
        cfg = await log_alert_settings()
        per_day = (cfg["max"] / cfg["hours"] * 24) if cfg.get("max") else 10 ** 6
        title = (f"**📈 Logs counted for {username} — last {days} day(s)**" if username
                 else f"**📈 Most logs counted — last {days} day(s)**")
        lines = logcount_lines(credits, days, username, getattr(interaction.guild, "id", None), limit=per_day)
        if not username and cfg.get("max"):
            lines += ["", f"-# 🚨 = more than {cfg['max']} per {cfg['hours']}h on average"]
        for chunk in chunk_lines(title, lines):
            await _send(interaction, chunk, allowed_mentions=discord.AllowedMentions.none(), suppress_embeds=True)
