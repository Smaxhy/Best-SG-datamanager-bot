# Setting up the bot for another server

Every server gets **its own copy of the bot**: its own Discord bot account, its own
Google Sheet and its own memory. All copies run the **same code**, so a fix or new
feature reaches every server at once when it's pushed to `main`.

Everything that differs between servers (sheet, tabs, ranks, squads, roles, channels,
which commands are on, the bot's name and picture) is set up from Discord with **`/setup`**. Only **NCOs and
server admins** (Manage Server or Administrator) can change settings.

It takes about 15 minutes. You need access to Discord's Developer Portal, the Google
Sheet, and Railway.

---

## 1. Make the Discord bot

1. Go to <https://discord.com/developers/applications> → **New Application** → give it a name.
2. Open **Bot**:
   - Click **Reset Token** and copy the token. You'll paste it into Railway in step 3. Keep it secret.
   - Under **Privileged Gateway Intents**, turn on **Server Members Intent** and **Message Content Intent**.
3. Open **OAuth2 → URL Generator**:
   - Scopes: `bot` and `applications.commands`
   - Bot permissions: **View Channels, Send Messages, Embed Links, Read Message History,
     Add Reactions, Manage Messages, Manage Roles, Manage Channels**
   - Open the link it makes and add the bot to the **new server only**.
4. In the new server: **Server Settings → Roles**. Drag the bot's role **above** every
   rank, unit and squad role it should hand out.

> Don't add one bot to two servers. A bot refuses commands from any server
> other than the first one it was set up in.

## 2. Share the Google Sheet

1. Open the new server's Google Sheet → **Share**.
2. Share it as **Editor** with the same Google service account the first bot uses.
   That's the `client_email` inside the `GOOGLE_SERVICE_ACCOUNT_JSON` variable on Railway,
   and looks like `something@something.iam.gserviceaccount.com`.
3. Copy the sheet's ID. It's the long code in the link:
   `docs.google.com/spreadsheets/d/`**`THIS_PART`**`/edit`

## 3. Add it to Railway

1. Open the Railway project → **New → GitHub Repo** → pick this same repository.
   This makes a second service next to the first bot.
2. In the new service's **Variables**, add:

   | Variable | Value |
   |---|---|
   | `DISCORD_TOKEN` | the token from step 1 |
   | `GOOGLE_SERVICE_ACCOUNT_JSON` | the same value as the first bot |
   | `GOOGLE_SPREADSHEET_ID` | the sheet ID from step 2 (or set it later with `/settings`) |

3. **Add a Volume** to the service: right-click it → **Attach Volume**, mount path `/data`.
   This lets the bot remember counted logs, rank locks, bans, settings and the
   leaderboard across updates.
4. Deploy. When the bot shows online in Discord, it's running.

## 4. Set it up from Discord: `/setup`

Run **`/setup`**. It opens a control panel (only you can see it), with one button per part.
Each line shows ✅ once it's set up for this server, or ⚪ while it's still the original
server's default.

| Button | What you do |
|---|---|
| 📄 **Google Sheet** | Paste the sheet's link. The bot checks it can open it and says if it still needs sharing. |
| 🗂️ **Tabs** | Tick the sheet's real tabs: which have players, which one recruits go on, which are units. |
| 👥 **Staff roles** | Pick the Data Manager, Staff and NCO roles from Discord's role picker. |
| 📢 **Channels** | Pick the promotions, training, training-ban and audit channels. |
| 🎖️ **Ranks** | Ranks (lowest first), the points to reach each, and each rank's Discord role. |
| 🪖 **Squads & unit roles** | Squads on each tab, each unit's Discord role, and how squad roles are named. |
| 🔕 **Commands on/off** | Tick commands to switch off in this server. |
| 🤖 **Bot profile** | The bot's name, profile picture and About me **in this server**, plus its status and activity (e.g. `watching: the logs`). |

Text boxes start filled with the current value, so you only change what's different.
To upload the bot's picture straight from your computer, use **`/setup avatar:`** and attach the image.

Everything is also available as plain commands: **`/settings view`**, **`/settings set`**
and **`/settings reset`**.

Changing ranks, tabs, squads or commands updates the commands' dropdowns straight away.
Give Discord a minute, or press Ctrl+R, to see them.

### What the sheet needs

The bot finds tables by their header row, so the layout can differ from the first server's:

- Each player table needs a header cell saying **USERNAME**, with **EP / TP / MP** columns
  to its right. **LORE NAME** and **RANK** (to the left of USERNAME) are read when present.
- Squads are found by their name written just above the table (e.g. `RED SQUAD`), or by
  left-to-right order if there's no label.
- The recruit tab doesn't need a RANK column.

## 5. Check it works

1. **`/sheetcheck`** shows every tab, the tables and columns the bot found, and whether
   its memory survives updates.
2. Try **`/whois`** on a player, then a **`/scan`** of a log channel.
3. Then set up `/setaudit`, `/autoscan` and `/syncroles` as on the first server.

## Updating

Push to `main` and **every** bot redeploys with the new code. Each keeps its own
settings and memory.
