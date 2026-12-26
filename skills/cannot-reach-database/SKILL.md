---
name: cannot-reach-database
description: Use when an app cannot connect to, find or log in to its database.
---

The app shows the error, but the cause is often somewhere else. Work through these in order.

1. Is the database container healthy in list_containers? If not, the database is the cause. Read its logs and settle
   the fix there, using the keeps-stopping guide.
2. If the database is healthy, read the app's settings. Compare the database host name with the hostnames in
   list_containers. If no container has that name, the address is wrong.
3. If the address, port, user or password changed since the app last worked, propose restore_config on the app.
4. If the settings did not change and the database is healthy, propose restart on the app once. If past incidents show
   that this already failed, propose ask_human.

Missing tables or missing data are not connection problems. No available action brings data back, so propose ask_human.
