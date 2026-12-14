# Setting up the bot for another server

Every server gets **its own copy of the bot**: its own Discord bot account, its own
Google Sheet and its own memory. All copies run the **same code**, so a fix or new
feature reaches every server at once when it's pushed to `main`.

Everything that differs between servers (sheet, tabs, ranks, squads, roles, channels,
which commands are on) is changed from Discord with **`/settings`**. Only **NCOs and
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

## 4. Set it up from Discord

Run **`/settings view`** to see every setting and what it's set to now. The defaults are
the original server's setup. Change what's different with **`/settings set`**, and use
**`/settings reset`** to go back to a default.

| Setting | What it is | Example |
|---|---|---|
| `spreadsheet_id` | The Google Sheet | `1AbC…xyz` |
| `player_tabs` | Every tab players can be on (exact names, comma-separated) | `Recruits, Alpha Company, Bravo Company, Command` |
| `recruit_tab` | Where new people are added (no squads, everyone the lowest rank) | `Recruits` |
| `unit_tabs` | Tabs kept in rank order and role-synced, each with its Discord role | `Recruits=Recruit Corps; Alpha Company=Alpha Co` |
| `squads` | Squads on each tab | `Alpha Company=Red,Blue; Bravo Company=Gold,Black` |
| `squad_role_format` | Discord role name for a squad | `{squad} Squad` |
| `ranks` | Ranks from **lowest** to highest | `TRN, PTE, LCPL, CPL` |
| `rank_requirements` | Points needed to reach each rank (EP/TP/MP) | `PTE=4/1/0; LCPL=9/4/0; CPL=10/6/2` |
| `first_promotion_note` | Extra requirement shown for the first promotion | `Scouted + Exam (verify manually)` |
| `rank_roles` | Discord role for each rank | `TRN=Trainee; PTE=Private` |
| `data_manager_role` / `staff_role` / `nco_role` | Who counts as DM / Staff / NCO (mention the role) | `@Data Manager` |
| `promotion_channel` | Where promotions are announced | `#promotions` |
| `training_channel` / `training_log_channel` | Hidden from training-banned people / where bans are posted | `#training` |
| `audit_channel` | Where every bot change and auto-scan result goes | `#bot-audit` |
| `scan_hours` | How far back `/scan` looks | `48` |
| `scan_channels` | Only these channels can be scanned (empty = any) | `#rook-logs, #bastion-logs` |
| `disabled_commands` | Commands switched off in this server | `say, purge, trainingban` |

Changing `ranks`, the tabs, `squads` or `disabled_commands` updates the commands'
dropdowns straight away. Give Discord a minute, or press Ctrl+R, to see them.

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
