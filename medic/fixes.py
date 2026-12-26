"""The only code that changes a container. It runs after a person approves."""
from datetime import datetime
from pathlib import PurePosixPath

from . import backups, containers

FIX_NAMES = {
    "restart": "Restart {}",
    "restore_config": "Restore the last working settings of {}",
    "restore_backup": "Restore the backup of {}",
    "ask_human": "No safe fix available",
}


def restore_config(container):
    replaced, _ = containers.fetch_config(container)
    if replaced:
        copy = containers.DATA / "replaced" / f"{container.name}-{datetime.now():%Y%m%d-%H%M%S}.tar"
        copy.parent.mkdir(parents=True, exist_ok=True)
        copy.write_bytes(replaced)
    folder = str(PurePosixPath(containers.config_path(container)).parent)
    container.put_archive(folder, containers.last_good_copy(container).read_bytes())
    container.restart()


def check_fix(name, action):
    container = containers.get(name)
    if action == "restore_config" and not containers.last_good_copy(container).exists():
        raise ValueError(f"'{name}' has no last working settings to restore")
    if action == "restore_backup" and not containers.backup_files(name):
        raise ValueError(f"'{name}' has no backup to restore")
    return container


def apply_fix(name, action, backup=None):
    container = check_fix(name, action)
    if action == "restart":
        container.restart()
    elif action == "restore_config":
        restore_config(container)
    elif action == "restore_backup":
        backups.restore(container, backup)
