# Container Medic

An AI agent that works out why a Docker container broke, sends the fix to your phone, and applies it only after you tap
Approve.

It runs on your own computer with Docker and a free Gemini API key. The repository includes a small online shop to break
on purpose, so you can watch the agent repair it.

## A repair from start to finish

Delete the demo shop's product table and the website goes down. The agent reads the logs and settings, opens its guide for
missing data, and sends this message on Telegram with an Approve and a Reject button:

```text
Broken: shop-web (unhealthy)

Cause: The database is missing the products table because data was lost, so
restoring the newest database backup will recover the missing relations.

Fix: Restore the backup of shop-db

This puts back the data from 27 Dec 2026, 03:22 (40 min ago). Anything saved
after that will be lost. The current database is copied first.
```

After you tap Approve, the agent restores the backup, checks that every container is healthy, and saves the incident.
The message above is an example. The model writes the cause, so its wording changes from run to run.

## How it works

```mermaid
flowchart LR
    W[Plain code checks containers] -->|broken twice in a row| D[Agent reads logs, settings and guides]
    D --> P[Proposes one fix]
    P --> A{Person approves?}
    A -->|yes| R[Code applies the fix] --> V[Check everything is healthy]
    A -->|no| N[Nothing changes]
    V --> H[(Incident history)]
    N --> H
    H -.->|last five incidents| D
```

| Part | What it does | Code |
|---|---|---|
| Watcher | Checks the containers every 5 seconds without using the model | [`__main__.py`](medic/__main__.py) |
| Workflow | A LangGraph graph with three steps: diagnose, approve, repair. It pauses until a person answers | [`graph.py`](medic/graph.py) |
| Agent loop | Lets the model use tools for up to 10 steps, then expects one proposed fix | [`agent.py`](medic/agent.py) |
| Tools | List containers, read logs, read settings, read a guide, propose a fix | [`agent.py`](medic/agent.py), [`containers.py`](medic/containers.py) |
| Fixes | The only code that changes a container | [`fixes.py`](medic/fixes.py), [`backups.py`](medic/backups.py) |
| Skills | Short repair guides. The model sees their descriptions and opens the one it needs | [`skills/`](skills) |
| Memory | Keeps incidents in SQLite. The model sees the last five and is told not to repeat a fix that failed | [`history.py`](medic/history.py) |
| Approval | Telegram buttons, or a question in the terminal | [`telegram.py`](medic/telegram.py) |
| History page | Shows past incidents at http://localhost:8090 while the agent runs | [`web.py`](medic/web.py) |

Because plain code does the watching, the free API limit is only used when something is broken. A diagnosis took 4 to 6
model calls in tests.

## Run it

You need Docker, Python 3.13 and a free API key from [Google AI Studio](https://aistudio.google.com). The commands are for
Windows PowerShell.

```powershell
git clone https://github.com/Kibbweeb/container-medic.git
cd container-medic
py -3.13 -m venv .venv
.venv\Scripts\pip install -r requirements.txt
copy .env.example .env          # then put your API key in .env
docker compose -f shop/compose.yaml up -d --build --wait
.venv\Scripts\python -m medic
```

On Linux or macOS, use `python3.13` instead of `py -3.13`, `.venv/bin/` instead of `.venv\Scripts\`, and `cp` instead of
`copy`. The tests pass on Linux, but the full demo has only been run on Windows so far.

### Break the shop

The shop is at http://localhost:8080. In a second terminal, run `.venv\Scripts\python shop/break.py` with one of these:

| Failure | What happens | The right fix |
|---|---|---|
| `wrong-db-address` | The shop's settings point to a database that does not exist | Restore the last working settings of `shop-web` |
| `stop-db` | The database stops | Restart `shop-db` |
| `delete-products` | The product table is deleted | Restore the backup of `shop-db` |

The first two look almost the same on the website, so the agent has to find the difference. Before the third one, wait
until the agent prints "Backup of shop-db saved", about two minutes after it starts.

To reset the shop and its data, run `docker compose -f shop/compose.yaml up -d --force-recreate -V --wait`.

### Approve on your phone

1. In Telegram, message [@BotFather](https://t.me/BotFather), send `/newbot` and follow the steps.
2. Put the token it gives you after `TELEGRAM_BOT_TOKEN=` in `.env`.
3. Run `.venv\Scripts\python -m medic.telegram`, send your bot any message, and copy the printed line into `.env`.

The agent asks Telegram for new answers, so it works from a laptop without a public server. Without a token, it asks in the
terminal.

## Safety

The model can look around and make a suggestion, but it cannot change anything.

- It has no shell and writes no database commands. It can only pick `restart`, `restore_config`, `restore_backup` or
  `ask_human`, and fixed code does the rest.
- Code, not the prompt, limits it to containers labelled `medic.enabled=true`.
- Before you approve, you see which settings will change or how old the backup is. The backup you approve is the one that
  gets restored, even if a newer one appears while you decide.
- The current settings or database are copied to `data/replaced` before anything is put back.
- On Telegram, only the owner's account can approve, and buttons from old requests do nothing.
- Passwords, tokens and keys are hidden before logs or settings reach the model.
- If no fix is safe, such as lost data without a backup, it says so and leaves the problem to a person.

## Backup and restore

A PostgreSQL container labelled `medic.backup: postgres` is backed up every hour with `pg_dump`, and the last 24 backups
are kept in `data/backups`. A backup only counts after everything has stayed healthy for two more minutes, so a failure
that is just starting does not end up in it. A restore puts back everything or changes nothing.

## Limits

This is a learning project. Use it with the demo shop, not with real apps.

- Secrets are recognised by their name or format, so a password with no recognisable name next to it is not hidden.
- On the Gemini free tier, Google can use what you send to improve its products.
- Backups work for PostgreSQL only, up to 500 MB, with one database per container.
- Backups are not encrypted and stay on the same computer, so they do not survive a disk failure.
- Wrong data that does not break the app is backed up like any other data.
- It handles one incident at a time and checks nothing else while it waits for your answer.

## Choosing the model

The default is Gemini 3.5 Flash-Lite. In tests on 27 December 2026, the larger free models were overloaded or took over 15
seconds per reply. Flash-Lite replied in about a second and found the right fix for all three demo failures. If the model
is unavailable, the agent reports the failure anyway and keeps retrying.

Any service with an OpenAI-style API can be set in `.env`. A local model through Ollama is prepared there too, but has not
been tested with the agent.

## Tests

```powershell
.venv\Scripts\python -m pytest
```

The tests need no Docker, network or API key. Two of them hide secrets in thousands of randomly generated settings files
and fail if any part of a secret is still readable. In a longer run on 27 December 2026, none of about 532,000 random cases
got through.

## Add your own

- To watch another container, label it `medic.enabled: "true"` and give it a health check. Add `medic.config` with the path
  of its settings file (up to 64 KB) to make `restore_config` possible.
- To add a repair guide, create `skills/<name>/SKILL.md` with a `description:` line that says when to use it.
