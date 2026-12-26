"""Everything that touches Docker. Only containers labelled medic.enabled=true can be reached."""
import difflib
import io
import re
import tarfile
import time
from datetime import datetime
from functools import cache
from pathlib import Path, PurePosixPath

import docker
from docker.errors import NotFound

DATA = Path(__file__).parent.parent / "data"
MAX_CHARS = 4000
MAX_DIFF = 2500  # leaves room for the explanation in one Telegram message
MAX_CONFIG_BYTES = 1_000_000
NOT_A_FILE = 0x8F280000  # the bits Docker sets for folders, links, devices and so on
BROKEN = ("unhealthy", "exited", "dead", "paused", "restarting")

# shortcut: hides common secret formats only, extend it before pointing this at real apps
SECRETS = [
    (re.compile(r"(://[^:/\s@]*:)[^@\s]+(?=@)"), r"\1[hidden]"),
    (re.compile(r"(bearer\s+)\S+", re.I), r"\1[hidden]"),
    (
        re.compile(
            r"""(["']?[\w.-]*(?:password|passwd|pwd|passphrase|secret|token|credential|authorization|(?:api|access|private)_?key)[\w.-]*["']?\s*[:=]\s*)"""
            r"""("(?:\\.|[^"\\])*"|'[^']*'|[^\r\n]+)""",
            re.I,
        ),
        r"\1[hidden]",
    ),
]


def redact(text):
    for pattern, replacement in SECRETS:
        text = pattern.sub(replacement, text)
    return text


def shorten(text, limit):
    """Cut long text and say so, because a person may be approving what they read."""
    return text if len(text) <= limit else f"{text[:limit]}\n[{len(text) - limit} more characters not shown]"


@cache
def client():
    return docker.from_env()


# shortcut: a watched container that is deleted disappears from this list unnoticed, track names if that matters
def watched():
    return client().containers.list(all=True, filters={"label": "medic.enabled=true"}, ignore_removed=True)


def get(name):
    allowed = {container.name: container for container in watched()}
    if name not in allowed:
        raise ValueError(f"'{name}' is not an allowed container. Allowed: {', '.join(allowed) or 'none'}")
    return allowed[name]


def state(container):
    if container.status != "running":
        return container.status
    return container.attrs["State"].get("Health", {}).get("Status", "healthy")


def states():
    return {container.name: state(container) for container in watched()}


def all_healthy():
    return all(state == "healthy" for state in states().values())


def wait_until_all_healthy(timeout=60):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if all_healthy():
            return True
        time.sleep(2)
    return False


# --- settings files ---


def config_path(container):
    return container.labels.get("medic.config")


def last_good_copy(container):
    return DATA / "last_good" / f"{container.name}.tar"


def fetch_config(container):
    """The settings file as a tar archive, plus its details. (None, None) if the file is missing."""
    try:
        chunks, details = container.get_archive(config_path(container))
    except NotFound:
        return None, None
    # The app inside the container controls this path, so check it before reading.
    if details["mode"] & NOT_A_FILE or details["size"] > MAX_CONFIG_BYTES:
        raise ValueError(f"the settings path of '{container.name}' is not a normal file under 1 MB")
    return b"".join(chunks), details


def config_text(archive):
    if archive is None:
        return ""
    with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
        return tar.extractfile(tar.getmembers()[0]).read().decode(errors="replace")


def save_last_good():
    """Keep a copy of each settings file that a healthy container is really running with."""
    for container in watched():
        if not config_path(container) or state(container) != "healthy":
            continue
        try:
            archive, details = fetch_config(container)
        except ValueError as error:
            print(f"  No copy saved: {error}")
            continue
        started = datetime.fromisoformat(container.attrs["State"]["StartedAt"])
        # A file edited after startup is not in use yet, so a healthy status proves nothing about it.
        if archive is None or datetime.fromisoformat(details["mtime"]) > started:
            continue
        copy = last_good_copy(container)
        copy.parent.mkdir(parents=True, exist_ok=True)
        unfinished = copy.with_suffix(".tmp")
        unfinished.write_bytes(archive)
        unfinished.replace(copy)


def config_changes(container):
    copy = last_good_copy(container)
    if not copy.exists():
        return "No last working copy is saved."
    old = config_text(copy.read_bytes()).splitlines()
    try:
        new = config_text(fetch_config(container)[0]).splitlines()
    except ValueError as error:
        return f"Cannot compare: {error}."
    diff = "\n".join(difflib.unified_diff(old, new, "last working", "current", lineterm="", n=0))
    return shorten(redact(diff), MAX_DIFF) or "No changes since it last worked."


# --- tools the agent can use to look around ---


def list_containers():
    lines = []
    for container in watched():
        networks = container.attrs["NetworkSettings"]["Networks"].values()
        hostnames = {alias for network in networks for alias in network.get("Aliases") or []}
        lines.append(f"{container.name}: {state(container)}, hostnames: {', '.join(sorted(hostnames)) or 'none'}")
    return "\n".join(lines)


def read_logs(container):
    logs = get(container).logs(tail=50, timestamps=True).decode(errors="replace")
    return redact(logs)[-MAX_CHARS:] or "The log is empty."


def read_config(container):
    target = get(container)
    if not config_path(target):
        return "This container has no settings file."
    current = shorten(redact(config_text(fetch_config(target)[0])), MAX_CHARS) or "The settings file is missing or empty."
    return f"Current settings:\n{current}\n\nChanges since it last worked:\n{config_changes(target)}"


# --- fixes, only ever run after a person approves ---


def restart(container):
    container.restart()


def restore_config(container):
    replaced, _ = fetch_config(container)
    if replaced:
        backup = DATA / "replaced" / f"{container.name}-{datetime.now():%Y%m%d-%H%M%S}.tar"
        backup.parent.mkdir(parents=True, exist_ok=True)
        backup.write_bytes(replaced)
    container.put_archive(str(PurePosixPath(config_path(container)).parent), last_good_copy(container).read_bytes())
    container.restart()


FIXES = {"restart": restart, "restore_config": restore_config}
FIX_NAMES = {
    "restart": "Restart {}",
    "restore_config": "Restore the last working settings of {}",
    "ask_human": "No safe fix available",
}


def check_fix(name, action):
    container = get(name)
    if action == "restore_config" and not last_good_copy(container).exists():
        raise ValueError(f"'{name}' has no last working settings to restore")
    return container


def apply_fix(name, action):
    FIXES[action](check_fix(name, action))
