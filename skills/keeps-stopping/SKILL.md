---
name: keeps-stopping
description: Use when a container has exited or keeps restarting.
---

Read the last lines of its log to see why it stopped.

- It was asked to stop and shut down cleanly: propose restart.
- It stopped at startup because its settings are missing or invalid, and they changed since it last worked: propose
  restore_config.
- It ran out of memory or disk space, its data is damaged, or its own code crashed: propose ask_human. A restart would
  only hide the problem.
