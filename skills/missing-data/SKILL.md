---
name: missing-data
description: Use when an app reports missing tables, relations or data that should be there.
---

1. Read the app's settings. If the database name or address changed since the app last worked, it is looking in the
   wrong place and nothing is lost: propose restore_config on the app.
2. If the settings did not change, the data is gone. Check list_containers: if the database container is healthy and has
   a backup, propose restore_backup on the database container, not on the app.
3. If there is no backup, or the database itself cannot start, propose ask_human.

Restoring loses everything saved after the backup, so never propose it for a problem that a restart or restore_config
would fix.
