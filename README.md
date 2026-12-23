# Telegram Anti-Spam Bot

A production anti-abuse system for Telegram groups. It runs in ~100 Ukrainian community chats with a combined audience of 3M+ members, and has been built under real attack from day one: the detection logic grew out of live spam campaigns, not out of a feature list.

Two things make it interesting. One is the problem: telling automated spam accounts apart from real people quickly, cheaply, and with as few mistakes against real people as possible. The other is how it is solved: a single asynchronous Python process on one small server, handling every message of ~100 busy chats, combining two Telegram APIs, an image hash index, an image model and an LLM, and staying up when any of them fails.

**Stack:** Python 3 · aiogram v3 (Bot API) · Telethon (MTProto, read-only) · aiosqlite · ImageHash · NudeNet · LLM via the HuggingFace inference API · pytest

## At a glance

A snapshot of one working day (about 7 hours, 23 December 2026):

| What happened | Count |
|---|---|
| Bans of known spam avatars (perceptual hash match) | 98 |
| Repeat bans of accounts already on the global blacklist | 135 |
| Bans after LLM classification | 8 |
| Automatic bans for being flagged in two chats | 18 |
| Bans by chat admins, observed and correlated by the bot | 144 |
| Messages deleted | 900 |

| Accumulated over time | Count |
|---|---|
| Accounts on the global blacklist | ~37,000 |
| Known spam avatars (perceptual hashes) | ~4,200 |
| Chats ever registered | 214 |

## Threat model

**Who attacks.** Mostly operators of account farms: hundreds of cheap accounts created or bought in bulk, used to push traffic to adult channels, fake job offers and payment scams. Alongside them there are more expensive, hand-groomed accounts built to look like real people.

**How they behave:**

- **Burst, then disappear.** A spam account lives for hours, not weeks, and posts into several chats right after it is set up.
- **Reuse.** The same avatar, bio template and invite link are copied across dozens of accounts.
- **Evasion.** Lookalike Unicode characters instead of letters, video avatars instead of pictures, rotating invite links, posting on behalf of a channel.
- **Non-message spam.** Accounts that only leave reactions, so that their profile picture shows up under popular messages.

**What a mistake costs.** Mistakes are not symmetric. A missed spammer costs a deleted message and some annoyance. A banned real person costs a member, the trust of a chat owner, and possibly the bot's place in that chat. Most design decisions below follow from this.

## Detection approach

Every group message goes through a pipeline ordered by cost. In-memory lookups and regular expressions run on every message. Expensive checks — Telegram API calls, image download, the image model, the LLM — run only when there is a reason to (a user new to the chat, for example), and only if nothing cheaper has already decided.

```
message
  ├─ known spammer (global blacklist)                 → delete + ban
  ├─ content checks: lookalike Unicode, card numbers,
  │  emoji density, links and mentions                 → delete / mute / ban
  └─ profile checks, when warranted:
      ├─ avatar: perceptual hash of known spam avatars → ban
      ├─ account metadata signals                       → ban / pass on
      ├─ bio and profile patterns                       → ban / alert
      ├─ avatar: NSFW image model                       → alert only
      └─ LLM text classification                        → ban
```

The pipeline stops at the first layer that decides.

| Signal class | Examples |
|---|---|
| Content | Lookalike Unicode, payment card numbers (Luhn-validated), emoji density, links and mentions |
| Behaviour | Links posted in a short window, reactions without messages |
| Correlation | The same account flagged in different chats; bans by admins of different chats |
| Account metadata | Account origin heuristics and other profile metadata |
| Profile | Bio patterns and invite links |
| Avatar | Perceptual hash against known spam avatars; NSFW image model |
| Text model | LLM classification |

The exact patterns, mappings and thresholds are deliberately not in this repository (`spam_patterns.py` and the signal mapping files are gitignored): a public list of detection rules is an evasion manual. This README describes the kinds of signals, never the values.

## Balancing false positives

**Graded response.** Depending on confidence the bot deletes a message, mutes the user (they stay and can read; an admin can unmute), bans them in one chat, or blacklists them globally. Signals known to occasionally hit real people get the milder action, or only an alert.

**Uncertain cases go to a human.** Suspicious cases are sent to the superadmin with the user's avatar, the message and four buttons — *Bot*, *Human*, *Add photo*, *Skip*. The NSFW image model only ever raises an alert: it used to ban automatically and produced too many false positives, so that was rolled back.

**Correlation as proof.** A single weak flag is not enough to ban. But spam accounts post into several chats in a burst, so the same account being flagged again in another chat soon after is treated as proof and triggers an automatic global ban — the superadmin does not have to be online 24/7. Bans by admins of two different chats feed the blacklist the same way, which is how expensive, human-looking accounts get caught.

**Self-healing automatic decisions.** Global bans made automatically are kept in memory only, while bans confirmed by a human are written to the database. Real spam accounts are dead within a day anyway, while a real person caught by mistake (and missed by the superadmin) is released by the next restart instead of being blacklisted forever.

**Decisions from data.** Every *Bot* / *Add photo* click grows the spam avatar index and the labelled history. For every new user the bot also records profile metadata at the moment it first sees them, so a new signal is checked offline against real outcomes (banned vs not) before it is allowed to act.

## Engineering

**Two Telegram APIs on one bot token.** aiogram handles everything through the Bot API. Next to it, in the same process, a Telethon client logs in with the same token over MTProto and is used read-only: one request returns profile data the Bot API does not expose, and the avatar is downloaded once and reused by both image checks. MTProto requests have strict timeouts and never sleep on rate limits; on any failure they return nothing and the caller falls back to the Bot API path. New data sources are first tried by a separate observer-only bot in a separate group.

**Cost-ordered pipeline.** The order of checks in `echo_handler` is decided by price, not by importance: a regex costs microseconds, an LLM call costs money and a network round trip. Each check returns early, so most messages never reach the expensive part.

**State in memory, on purpose.** The hot data — blacklist, avatar hash index, recent messages per user and chat, cross-chat suspects — lives in module-level structures in `filters.py`, with only what must survive a restart reloaded from the database at startup. A background task flushes batched writes and prunes old history every few minutes. Async functions that read the database are cached with `async-lru` and invalidated explicitly after writes.

**One path for every action in a chat.** Bans, mutes, deletions and public notices go through `utils.safe_*` wrappers. They check that the bot actually has admin rights in that chat, count the action for runtime statistics, mirror it to the superadmin through a second bot, and turn Telegram errors into reports instead of crashes.

**Respecting Telegram limits.** Global ban and unban loop over every chat with a pause between calls, and drop chats the bot has been removed from.

**Known limitations of the implementation:**

- One process and one SQLite file: simple to run and back up, but no horizontal scaling.
- No migration system: schema changes are applied to the live database by hand.
- Unit tests cover the filter functions and the safe wrappers; the message pipeline as a whole has no automated tests yet.

## Operations

- **Degrade, never stop.** If the LLM provider drops the model, the AI layer quietly returns "not spam" and the rest keeps working. If MTProto fails, the Bot API path takes over.
- **No authority, no action.** Where the bot is not an admin, delete/ban/mute and public notices are skipped, while detection, alerts and the global blacklist keep working.
- **Everything is visible.** Every ban, mute and deletion is mirrored to the superadmin; errors go to a separate error chat.
- **Safe deploys.** Every commit on `main` is safe to run as-is; the deploy is stop → `git pull` → start. Schema changes are applied to the live database before pulling.

## Architecture

```
bot.py              ← entry point, main message filter (echo_handler), startup
filters.py          ← detection logic and in-memory state
mtproto.py          ← read-only MTProto client: richer profile data, Bot API fallback
utils.py            ← safe wrappers for ban / mute / delete / notices
database.py         ← aiosqlite connection manager
messages.py         ← user-facing texts (Ukrainian)
handlers/
  admin_panel.py    ← chat owners' settings in private chat
  root.py           ← superadmin alerts, buttons, commands, global ban/unban
  members_status.py ← member events, admin bans, bot admin status
  new_users.py      ← join events
  reaction.py       ← reaction spam
  reports.py        ← /report from members to chat admins
db/
  schema.sql        ← database schema (applied on first run)
tests/              ← unit tests for filters and safe wrappers
```

Router order in `bot.py` matters: the superadmin's private-chat handler is a catch-all, and the main group filter is registered last so that `/report` handlers win.

| In-memory state | Purpose |
|---|---|
| `GLOBAL_BANNED` | Blacklisted user IDs (persisted ones loaded at startup) |
| `PHOTO_HASH` | Perceptual hashes of known spam avatars |
| `SUSPICIOUS_USERS` | Users flagged once, for cross-chat correlation |
| `MSG_HISTORY` / `REACTION_HISTORY` | Recent messages and reactions, to wipe a spammer's traces in every chat |
| `LINKS_HISTORY` | Short sliding window of link posts |
| `PASSPORT_HASHES` | Name/username fingerprints, to skip redundant database writes |

| Table | Purpose |
|---|---|
| `users_global` | Every seen user: names, ban status and reason, profile metadata at first sighting |
| `name_history` | Name and username changes (trigger-based) |
| `chat_stats` | Which users have written in which chat, and when they first did |
| `chat_links` | Registered chats and their per-chat filter toggles |
| `photo_hash` | Perceptual hashes of known spam avatars |
| `admins` | Users allowed to manage a chat's settings |
| `report_mutes` | Which admins receive `/report` messages |

## Setup

```bash
python -m venv venv
venv/bin/pip install -r requirements.txt
```

The bot needs files that are not in git:

- `config.py` — bot tokens, superadmin and error chat IDs, MTProto `API_ID` / `API_HASH`, LLM provider settings:

  ```python
  TOKEN = "..."          # main bot token
  help_token = "..."     # second bot, mirrors actions to the superadmin
  root = 123456789       # superadmin user ID
  error_chat_id = ...    # chat for error reports
  API_ID = 12345         # MTProto (my.telegram.org)
  API_HASH = "..."
  HF_TOKEN = "..."       # LLM provider
  MODEL = "..."
  API_URL = "..."
  TIMEOUT = 10
  ```

- `spam_patterns.py` and the signal mapping files — private detection data.

Run from the repository root (paths are relative):

```bash
venv/bin/python bot.py
```

The database is created from `db/schema.sql` on first run. The MTProto session file (`*.session`) is created on first start; it is an access key and must never be committed.

## Testing

```bash
venv/bin/python -m pytest tests
```

Pass `tests` explicitly: the root-level `test_spam.py` is a manual script that calls the real LLM provider, not a unit test.

## Superadmin

Alerts arrive as a photo with the user's avatar and four buttons:

| Button | Action |
|---|---|
| **Bot** | Global blacklist (saved to the database); bans the user and wipes their recent messages in every chat they were seen in |
| **Human** | Removes from the blacklist and unbans in all chats |
| **Add photo** | Saves the avatar's perceptual hash as a known spam avatar |
| **Skip** | Removes from suspects and the blacklist without unbanning |

Private chat commands: a numeric user ID opens a user card (per-chat ban/unban, global blacklist on/off, ban in all chats); `stats`, `chats`, `cache`, `mem` show runtime statistics.

## Chat owners

Chat owners manage the bot in private chat with `/my_settings` and can delegate access to other admins. Members can report a message with `/report` (or `/admin`, `@admin`) as a reply; admins who enabled it with `/reports` receive it with *Ban / Mute / Ignore* buttons.

| Filter | Default |
|---|---|
| Block links | ON |
| Block posting as a channel | ON |
| Payment card filter | ON |
| Reaction spam | ON |
| Russian language | OFF |
| Emoji filter | OFF |
