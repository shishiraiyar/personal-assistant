# Personal assistant

A small, self-hosted personal AI assistant that lives in Telegram. It remembers useful long-term
information about you, keeps track of what you need to do, and reminds you about things at
specific times. See [DESIGN.md](DESIGN.md) for the design.

It's one Python process: a Telegram bot, a tool-calling LLM, SQLite for all state, and a loop
that sends due reminders every 30 seconds without involving the LLM.

## What it does

- **Memories**: the LLM decides what's worth remembering and searches memories only when a
  conversation needs them. Search combines keyword matching (SQLite FTS5) with embeddings.
- **Profile**: two short blocks, one about the assistant (name, personality) and one about
  you, that are included with every message. Tell it "your name is Friday" and it sticks.
- **Todos**: tasks and reminders in one. A todo can be due on a day, in a week or in a month
  (or have no date), and can have a reminder at a specific time. "Remind me to buy milk at
  5 PM" is a todo for today with a 17:00 reminder. When a reminder is due, the todo's title is
  sent to you as-is. The todo stays open until you say it's done, and completing or deleting
  it cancels its reminder.
- **Commands** that skip the LLM:
  - `/today`: overdue todos and today's todos.
  - `/todos`: all open todos, grouped.
  - `/memories [query]`: recent memories, or a search.
- Only messages from your Telegram user ID are answered. Only text messages are supported.
- The last ~20 messages are kept as context, in memory only, so a restart clears them.

Failures are reported, not hidden. If the embeddings API is down, memories can't be saved or
searched and the assistant tells you so. Unexpected errors are sent to you on Telegram.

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

To update to the latest image: `docker compose pull && docker compose up -d`.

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

## Things to know

- **Embedding model**: every memory stores the model it was embedded with. If you change
  `EMBEDDING_MODEL` after memories exist, the assistant refuses to start, because there's no
  re-embedding yet.
- **Schema**: tables are created on startup if they don't exist. There are no migrations, so
  schema changes are made by hand.
- **Upgrading from v1**: v2 replaced the `tasks` and `reminders` tables with `todos`. If your
  database was created by v1, stop the assistant and delete `data/assistant.db` before
  starting v2. This also deletes your memories.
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

- **v3**: recurring reminders, a cheap router in front of the main LLM, Done/Snooze buttons on
  reminders, voice notes.
- **Later**: separate conversations using Telegram's threaded mode (topics in the private chat
  with the bot), and a dedicated UI.
