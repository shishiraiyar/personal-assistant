# Personal assistant

A small, self-hosted personal AI assistant that lives in Telegram. It gets to know you over
time, keeps track of what you need to do, and reminds you about things at specific times. See
[DESIGN.md](DESIGN.md) for the design.

It's one Python process: a Telegram bot, a tool-calling LLM, SQLite for all state, a loop that
sends due reminders every 30 seconds without involving the LLM, and a nightly reflection that
updates what the assistant remembers.

## What it does

- **Memory**: the assistant carries three short sections in every prompt:
  - **About me**: who it is and how it works with you, in its own words: its name,
    personality, habits and standing instructions;
  - **About the user**: who you are and what it thinks of you;
  - **Working memory**: what's going on now.

  You don't need to tell it to remember things. Every night it reflects on the day and updates
  these sections (see "The nightly reflection" below).
- **How it behaves** lives in About me, not in code. The system prompt only says how the app
  works. About me starts with defaults: a companion with its own view that keeps replies
  brief, sets dates, reminders and priorities only when you give them, reuses existing tags
  and creates new ones only when you name them, and keeps lists in notes. To change how it
  behaves, tell it; it takes that into About me that night.
- **Notes**: named pages on one topic, like `shopping-list` or `bot-feature-ideas`. Only their
  names and one-line descriptions are in the prompt; the assistant reads a note when it's
  relevant. It can read, edit and write notes during the day ("add eggs to my shopping list"),
  and tidies them at night.
- **Todos**: tasks and reminders in one. A todo can be due on a day, in a week or in a month
  (or have no date), and can have a reminder at a specific time. "Remind me to buy milk at
  5 PM" is a todo for today with a 17:00 reminder. Reminders have **Done**, **Snooze 30m** and
  **Snooze 1h** buttons. Snoozing moves the reminder and keeps the due date. Button actions are
  logged for the assistant to see later, and completing or deleting a todo cancels its reminder.
  Completing a task or changing its reminder in chat also clears the buttons on its old reminder.
- **Priorities**: none, low, medium or high. By default it sets one only when you state one or
  use a clear word like "urgent" (high) or "no rush" (low). Lists stay in date order; priority
  only orders todos due on the same date.
- **Tags**: labels like `shopping` or `work`, managed on their own ("create a travel tag",
  "rename groceries to shopping", "delete the travel tag"). A tag stays until you delete it,
  whatever happens to its todos. By default the assistant puts an existing tag on a todo when
  it clearly fits, and only creates a new one when you name it.
- **Tag filters**: space-separated terms that must all match. `work` means the todo has the
  tag; `!work` means it doesn't, and untagged todos count. For example `!work` for everything
  except work, or `shopping !work`. The assistant uses the same filters, so "what's on my
  shopping list?" or "my personal todos" (as `!work`) work too.
- **Commands** that skip the LLM:
  - `/today [filter]`: overdue todos and today's todos, e.g. `/today !work`.
  - `/todos [filter]`: all open todos, grouped, e.g. `/todos shopping !work`.
  - `/notes [name]`: the three sections with their sizes and the list of notes, or one note.
  - `/dream`: reflect on the day right now and start a fresh conversation (mainly for
    testing; the reflection normally runs at night).
- Only messages from your Telegram user ID are answered. Only text messages are supported.

Failures are reported, not hidden. Unexpected errors are sent to you on Telegram.

## The nightly reflection

- At 04:00 (in `TIMEZONE`), if you've talked to the assistant or used a reminder button since its
  last reflection, it looks back on the day using `DREAM_MODEL`. It gets the same system
  prompt as during the day (its three sections and the list of notes), followed by
  instructions for the reflection, and reads the day's conversation, the notes it used and
  what happened to your todos.
- It edits what has changed and leaves the rest as it was. Apart from filling an empty section,
  it rewrites a whole section or note only to reorganise or condense it, since rewriting
  everything every night slowly wears away details. It also organises its notes.
- If anything changed, it sends you a sentence or two about the day, silently (no notification
  sound). If it changed how it works, it says so.
- A successful reflection ends the day's conversation, so the next day starts fresh, carrying
  only the three sections and the notes.
- If it fails, it tells you, keeps the day's conversation, and tries again the next night, at
  the next restart, or when you run `/dream`. If the assistant was down at 04:00, the
  reflection runs when it starts.
- Every change to a section or a note keeps the previous version in the database.

## Conversation and cost

- Each request contains the system prompt (instructions, the three sections, the list of notes
  and tags) and today's conversation. There's no limit on the conversation's length; it ends
  with the nightly reflection.
- Today's conversation is saved as it happens, so restarts and deploys don't lose it. The
  whole conversation log is kept permanently.
- The system prompt stays the same all day: notes and tags created during the day appear in it
  after the next reflection. Each message you send is stamped with its local time instead of
  putting a clock in the prompt. Within a burst of messages, everything before your new message
  is identical to the previous request, so the provider can serve it from its prompt cache at a
  much lower price.
- Claude models only cache when the request marks what to cache. If you use one through
  LiteLLM, its `cache_control_injection_points` setting can add those markers.

## Setup

1. Create a bot with [@BotFather](https://t.me/BotFather) and copy its token.
2. Send your new bot any message. Then open
   `https://api.telegram.org/bot<TOKEN>/getUpdates` in a browser and copy `message.from.id`:
   that's your user ID. Sending the bot a message first is also what allows it to message you.
3. Get an API key for an OpenAI-compatible provider, for example
   [OpenRouter](https://openrouter.ai/keys).
4. Copy `.env.example` to `.env` and fill in every required value. Nothing has a default: the
   assistant exits at startup and lists anything missing.

## Run with Docker

Every push to `main` builds an image and publishes it to the GitHub container registry as
`ghcr.io/shishiraiyar/personal-assistant`, tagged `latest` and with the commit SHA (see
`.github/workflows/image.yml`). The image is private, like the repository.

On the server:

1. Create a [personal access token (classic)](https://github.com/settings/tokens/new?scopes=read:packages)
   with only the `read:packages` scope, and log in once:

   ```sh
   echo <TOKEN> | docker login ghcr.io -u shishiraiyar --password-stdin
   ```

2. Copy `docker-compose.yml` and `.env.example` into a directory on the server (for example
   with `scp`), then create `.env` from `.env.example` as described in [Setup](#setup).
3. Start it:

   ```sh
   docker compose up -d
   docker compose logs -f
   ```

To update to the latest image: `docker compose pull && docker compose up -d`. See
[Upgrading](#upgrading) for what happens to the database.

After publishing, the workflow also asks Watchtower on the server
(`watchtower.shishira.com`) to update the container, using the `WATCHTOWER_TOKEN` repository
secret. Watchtower needs credentials for ghcr.io to pull the private image. It answers
"OK" even if the update fails, so a passing workflow doesn't prove the new version is running;
check `docker compose logs`. Each update restarts the assistant; today's conversation is saved,
so it continues where it left off.

The database lives in `./data/assistant.db` next to `docker-compose.yml`. To run a locally built
image instead, build it with the same tag:
`docker build -t ghcr.io/shishiraiyar/personal-assistant:latest .`

## Run locally

Requires [uv](https://docs.astral.sh/uv/). Set `DB_PATH` in `.env` (for example
`DB_PATH=data/assistant.db`), then:

```sh
uv run --env-file .env assistant
```

Tests and lint:

```sh
uv run pytest
uv run ruff check .
```

## Upgrading

The database records its schema version, and a new version of the app upgrades it
automatically at startup:

1. If the database is older than the app, a copy is saved to
   `data/backups/assistant-before-schema-<version>-<date and time>.db` first. Backups are kept
   until you delete them. If the copy can't be made, nothing is changed and the app stops.
2. All pending migrations then run in a single transaction. If any of them fails, nothing is
   changed, the app stops with the error, and the previous image still works with the
   database.
3. A database from a newer version of the app is refused, for example after going back to an
   older image.

To undo an upgrade that went wrong: stop the assistant, copy the backup over
`data/assistant.db`, and run the previous image.

Upgrading from v1 isn't supported: v2 replaced the `tasks` and `reminders` tables, so a v1
database has to be deleted.

### Upgrading to the notes and nightly reflection (schema 3)

- Set `DREAM_MODEL` in `.env` (required). `EMBEDDING_*` and `HISTORY_MESSAGES` are no longer
  used and can be removed.
- About me starts with the default behaviour, and About the user starts empty. The old profile
  is dropped. Your old memories are copied, as they were, into "Working memory" under a short
  paragraph telling the assistant to sort them at its next reflection and then remove them.
- Run `/dream` once after deploying: the assistant sorts the imported memories into its sections
  and notes. Until then, "Working memory" may be over its size limit. Check the result with
  `/notes`.
- The old memory tables stay in the database, unused.

## Things to know

- **Missed reminders**: reminders that came due while the assistant was down are sent on the
  first check after it starts, with a note saying when they were due.
- **Lockfile**: `uv.lock` isn't committed yet, so the Docker build resolves the latest
  dependency versions allowed by `pyproject.toml`. To pin them, run `uv lock` on a machine with
  normal PyPI access, remove `uv.lock` from `.gitignore` and commit it; the Docker build uses it
  when present.

## Backups

All state is in one SQLite file. This takes a consistent copy while the assistant is running
(needs the `sqlite3` CLI). Run it daily from cron; in a crontab line, write `%` as `\%`.

```sh
mkdir -p backups
sqlite3 data/assistant.db ".backup 'backups/assistant-$(date +%F).db'"
```

## Roadmap

- **Next**: recurring reminders, a cheap router in front of the main LLM, voice notes.
- **Later**: boolean tag filters (`||` and parentheses), searching past conversations,
  separate conversations using Telegram's threaded mode (topics in the private chat with the
  bot), and a dedicated UI.
