# Container Medic

An AI agent that works out why a Docker container broke, suggests a fix, and repairs it once a person approves.

```mermaid
flowchart LR
    W[Plain code checks containers] -->|broken twice in a row| D[Agent reads state, logs, settings]
    D --> P[Proposes one fix]
    P --> A{Person approves?}
    A -->|yes| R[Code applies the fix] --> V[Check everything is healthy]
    A -->|no| N[Nothing changes]
```

## Run it

Needs Docker and Python 3.13. The commands are for Windows PowerShell.

```powershell
py -3.13 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env          # then put your API key in .env
docker compose -f shop/compose.yaml up -d --build --wait
.venv\Scripts\python -m medic
```

The demo shop is at http://localhost:8080. In a second terminal, break it:

```powershell
.venv\Scripts\python shop/break.py wrong-db-address
.venv\Scripts\python shop/break.py stop-db
.venv\Scripts\python shop/break.py delete-products
```

The first two show the same kind of error on the website, so the agent has to find out which one it is.
The third one deletes real data. Wait for "Backup of shop-db saved" first, about two minutes after the start.
To reset the shop, run `docker compose -f shop/compose.yaml up -d --force-recreate --wait`.

## Approve on your phone

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps.
2. Put the token it gives you after `TELEGRAM_BOT_TOKEN=` in `.env`.
3. Run `.venv\Scripts\python -m medic.telegram`, send your bot any message, and copy the printed line into `.env`.

The bot asks Telegram for new answers, so it works from a laptop without a public server.
Without a token, approval happens in the terminal.

## Backup and restore

- A PostgreSQL container labelled `medic.backup: postgres` is backed up every hour with `pg_dump`. The last 24 backups
  are kept in `data/backups`.
- A backup is saved only after everything has stayed healthy for two more minutes, so damaged data does not replace good data.
- Before you approve a restore, you see how old the backup is. The current database is copied to `data/replaced` first.
- A restore puts back everything or changes nothing.

Limits: PostgreSQL only, up to 500 MB, and one database per container. Data that is wrong but does not break the app is
backed up like any other. The backups are not encrypted and are on the same computer, so they do not survive a disk failure.

## Memory and repair guides

- Every incident is saved in `data/history.db`. The agent sees the last five, and you are told when a container keeps
  breaking. The history page is at http://localhost:8090 while the agent runs.
- `skills/` holds short repair guides. The agent sees only their descriptions and opens the one it needs.
  To add one, create `skills/<name>/SKILL.md` with a `description:` line.

## Safety

- The agent has no shell and writes no database commands. It can only read, or propose `restart`, `restore_config`,
  `restore_backup` or `ask_human`.
- It can only reach containers labelled `medic.enabled=true`. Code enforces this, not the prompt.
- Nothing changes without approval, and a settings fix shows the real difference first.
- On Telegram, only the owner's account can approve, and buttons from old requests do nothing.
- A rejected fix is not suggested again until the container has recovered.
- Common secret formats are hidden before logs or settings reach the model.
- If no safe action fits, such as lost data without a backup, it says so and leaves the problem to a person.
- Replaced settings and databases are kept in `data/replaced`.

## Choosing the model

It uses Gemini 3.5 Flash-Lite on the free tier. In tests on 27 December 2026, the larger free models were
overloaded or took over 15 seconds per reply, while Flash-Lite replied in about a second and diagnosed both demo failures.
If the model is unavailable, the agent reports the failure anyway and keeps retrying.

## Tests

`.venv\Scripts\python -m pytest` runs without Docker, a network or an API key.
