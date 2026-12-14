"""
The bot's look in its server: nickname, profile picture and "About me" (all
per server), plus its status and activity ("Watching the logs").

Values come from /settings (bot_nickname, bot_avatar_url, bot_bio,
bot_status, bot_activity) and are applied at start-up and whenever they change.
"""

from __future__ import annotations

import logging
import re

import aiohttp
import discord

from services import settings_service as settings

logger = logging.getLogger("bot.profile")

MAX_AVATAR_BYTES = 8 * 1024 * 1024
ACTIVITY_TYPES = {
    "playing": discord.ActivityType.playing,
    "watching": discord.ActivityType.watching,
    "listening": discord.ActivityType.listening,
    "competing": discord.ActivityType.competing,
}
STATUSES = {"online": discord.Status.online, "idle": discord.Status.idle,
            "dnd": discord.Status.dnd, "invisible": discord.Status.invisible}


def parse_activity(text: str):
    """"watching: the logs" → Activity; "custom: Counting points" or plain text → custom status; "" → None."""
    text = (text or "").strip()
    if not text:
        return None
    m = re.match(r"^\s*(playing|watching|listening(?:\s+to)?|competing(?:\s+in)?|custom)\s*:?\s*(.+)$", text, re.I)
    if m:
        kind = m.group(1).split()[0].lower()
        body = m.group(2).strip()
        if kind == "custom":
            return discord.CustomActivity(name=body)
        return discord.Activity(type=ACTIVITY_TYPES[kind], name=body)
    return discord.CustomActivity(name=text)


def parse_status(text: str) -> discord.Status:
    return STATUSES.get((text or "online").strip().lower(), discord.Status.online)


async def apply_presence(client: discord.Client) -> None:
    try:
        await client.change_presence(status=parse_status(settings.get("bot_status")),
                                     activity=parse_activity(settings.get("bot_activity")))
    except Exception:
        logger.exception("Couldn't set the bot's status.")


async def fetch_image(url: str) -> bytes:
    """Download an image for the profile picture (PNG/JPG/GIF/WEBP, up to 8 MB)."""
    async with aiohttp.ClientSession() as session:
        async with session.get(url, timeout=aiohttp.ClientTimeout(total=20)) as resp:
            if resp.status != 200:
                raise ValueError(f"the link gave error {resp.status}")
            if not resp.headers.get("Content-Type", "").startswith("image/"):
                raise ValueError("that link isn't an image")
            data = await resp.content.read(MAX_AVATAR_BYTES + 1)
            if len(data) > MAX_AVATAR_BYTES:
                raise ValueError("the image is bigger than 8 MB")
            return data


async def apply_profile(guild, avatar_bytes: bytes | None = None) -> list[str]:
    """
    Set the bot's nickname, picture and About me in *guild*. Returns problems
    (empty = all good). *avatar_bytes* skips downloading (e.g. an uploaded file).
    """
    problems = []
    me = getattr(guild, "me", None)
    if me is None:
        return ["the bot isn't in that server"]
    fields: dict = {"nick": settings.get("bot_nickname") or None}
    bio = settings.get("bot_bio")
    if bio:
        fields["bio"] = bio[:190]
    url = settings.get("bot_avatar_url")
    if avatar_bytes is not None:
        fields["avatar"] = avatar_bytes
    elif url:
        try:
            fields["avatar"] = await fetch_image(url)
        except Exception as exc:
            problems.append(f"profile picture not changed: {exc}")
    try:
        await me.edit(**fields)
    except discord.Forbidden:
        problems.append("Discord refused — the bot needs the Change Nickname permission")
    except discord.HTTPException as exc:
        if "avatar" in fields or "bio" in fields:
            # Older servers/clients may not allow a per-server picture or bio: keep the nickname at least
            try:
                await me.edit(nick=fields["nick"])
                problems.append(f"only the nickname was changed ({exc.text or exc})")
            except discord.HTTPException as exc2:
                problems.append(f"Discord error: {exc2.text or exc2}")
        else:
            problems.append(f"Discord error: {exc.text or exc}")
    return problems
