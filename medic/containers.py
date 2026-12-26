"""Looking at containers. Only those labelled medic.enabled=true can be reached, and nothing here changes them."""
import difflib
import io
import re
import tarfile
import time
from datetime import UTC, datetime
from functools import cache
from pathlib import Path
from typing import NamedTuple

import docker
from docker.errors import NotFound

DATA = Path(__file__).parent.parent / "data"
MAX_CHARS = 4000
MAX_DIFF = 2500  # leaves room for the explanation in one Telegram message
MAX_BYTES = 64_000  # the most of a settings file or log that is ever read
BACKUP_TIME = "%Y%m%dT%H%M%SZ"
TAR_EXTRA = 10_240  # headers and padding around the file
BROKEN = ("unhealthy", "exited", "dead", "paused", "restarting")

# Every repeat is limited, so text written to be slow to search cannot freeze the agent.
SECRET_NAME = re.compile(
    r"(?:password|passwd|pwd|passphrase|secret|token|credential|authorization|(?:api|access|private)_?key)"
    r"[\w.-]{0,64}\\{0,3}[\"']?\s{0,64}[:=]",
    re.I,
)
SECRET_VALUES = re.compile(r"(?<=:)(?<!://)\S{1,2000}(?=@)|(?<=bearer )\S+", re.I)


MARK = re.compile(r"""\\.|'{3}|"{3}|['"\[{(\]})]""")
STRING_PREFIX = re.compile(r"(?<![a-z])(?:[brfu]|[bf]r|r[bf])$", re.I)  # as in b"..." and rb"..."


OWN_START = re.compile(r"\s*(?:[bf]r|r[bf]|[brfu]|\$)?['\"\[{(]", re.I)


def is_apostrophe(text, position):
    """True for "don't", False for b'text'."""
    around = text[max(position - 1, 0) : position] + text[position + 1 : position + 2]
    return len(around) == 2 and around.isalpha() and not STRING_PREFIX.search(text[max(position - 3, 0) : position])


class Reading(NamedTuple):
    """One way to understand a value. Formats disagree about quotes, so several are followed at the same time."""

    prose: bool  # an apostrophe between letters does not start a text
    raw: bool  # a backslash means nothing inside single quotes, as in shell and YAML
    once: bool = False  # follow only the first text or group, whatever surrounds it
    depth: int = 0
    quote: str | None = None

    @property
    def is_open(self):
        return self.depth > 0 or self.quote is not None


def scan(text, reading):
    """Follow brackets and quotes to the end of the text. Returns None if a "once" value ended before that."""
    prose, raw, once, depth, quote = reading
    position = 0
    while found := MARK.search(text, position):
        mark, position = found[0], found.end()
        if mark[0] == "\\":
            if raw and quote and quote[0] == "'":
                position = found.start() + 1
        elif quote:
            if mark.startswith(quote):
                position, quote = found.start() + len(quote), None
        elif mark[0] in "\"'":
            if mark != "'" or not (prose and is_apostrophe(text, found.start())):
                quote = mark
        elif mark in "[{(":
            depth += 1
        else:
            depth = max(depth - 1, 0)
        # Shell joins texts that touch, as in 'one'"two", so the value goes on if another one follows directly.
        if once and not depth and not quote and text[position : position + 1] not in ("'", '"'):
            return None
    return Reading(prose, raw, once, depth, quote)


def merge(readings):
    """Keep the deepest of each kind. It stays open the longest, and the list cannot grow with the text."""
    deepest_last = sorted(readings, key=lambda reading: reading.depth)
    return list({reading._replace(depth=0): reading for reading in deepest_last}.values())


def follow(text, readings):
    return [after for reading in readings if (after := scan(text, reading))]


def read_values(line, names, readings):
    """Follow the values that are still going on, and start new readings after every secret name in the line."""
    # A name can be inside a quoted text itself, as in "host=db password=x".
    around = [Reading(prose=True, raw=raw) for raw in (False, True)]
    start = 0
    for name in names:
        part, start = line[start : name.end()], name.end()
        around, readings = follow(part, around), follow(part, readings)
        prose = part[-1] == ":"
        readings = readings + [reading._replace(prose=prose, depth=0) for reading in around]
        # The quote around it can also be a stray one, so follow a value with its own quotes or brackets separately.
        if OWN_START.match(line, start):
            readings += [Reading(prose, raw, once=True) for raw in (False, True)]
        readings = merge(readings)
    return follow(line[start:], readings)


def hide(text):
    """Text that is safe to share, and the list of what was hidden. Unsure means hidden.

    Works line by line and keeps the number of lines. After a secret name it hides the rest of that line and every
    line that still belongs to the value: indented deeper, inside open quotes or brackets, or below an empty value.
    """
    # shortcut: finds secrets by name or shape only, so do not point this at real apps without extending it
    shown, hidden = [], []
    start, end = text.find("-----BEGIN "), text.find("-----END ")
    in_key_file = end != -1 and (start == -1 or end < start)  # the text starts in the middle of a key
    margin, readings, value_below, list_below = None, [], False, False  # of the last secret, if it is still going on
    for line in text.replace("\r\n", "\n").split("\n"):
        content = line.strip()
        indent = len(line) - len(line.lstrip())
        in_key_file = in_key_file or "-----BEGIN " in line
        names = list(SECRET_NAME.finditer(line))
        goes_on = margin is not None and (
            any(reading.is_open for reading in readings)
            or not content
            or value_below
            or indent > margin
            or (list_below and content.startswith("-"))
        )
        if in_key_file or goes_on:
            hidden.append(line)
            shown.append("[hidden]" if content else "")
        else:
            visible = line[: names[0].end()] if names else line
            hidden += [line[names[0].end() :]] if names else []
            hidden += SECRET_VALUES.findall(visible)
            shown.append(SECRET_VALUES.sub("[hidden]", visible) + (" [hidden]" if names else ""))
        if "-----END " in line:
            in_key_file = line.rfind("-----BEGIN ") > line.rfind("-----END ")
        if not content:
            continue
        if names or goes_on:
            if not goes_on:
                margin, list_below = indent, False
                readings = []
            readings = read_values(line, names, readings)
            value_below = content.endswith((":", "\\")) or bool(names and not line[names[-1].end() :].strip())
            if names:
                margin, list_below = min(margin, indent), list_below or value_below
        else:
            margin = None
    return "\n".join(shown), hidden


def redact(text):
    return hide(text)[0]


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
    # The app inside the container controls this path, so trust only what arrives, not the details.
    archive = b""
    for chunk in chunks:
        archive += chunk
        if len(archive) > MAX_BYTES + TAR_EXTRA:
            break
    if not is_small_file(archive):
        raise ValueError(f"the settings path of '{container.name}' is not a normal file under {MAX_BYTES // 1000} KB")
    return archive, details


def is_small_file(archive):
    try:
        with tarfile.open(fileobj=io.BytesIO(archive)) as tar:
            members = tar.getmembers()
    except tarfile.TarError:
        return False
    return len(members) == 1 and members[0].isreg() and members[0].size <= MAX_BYTES and len(archive) > members[0].size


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


def changed_lines(old, new):
    return list(difflib.unified_diff(old.splitlines(), new.splitlines(), "last working", "current", lineterm="", n=0))


def config_changes(container):
    copy = last_good_copy(container)
    if not copy.exists():
        return "No last working copy is saved."
    old = config_text(copy.read_bytes())
    try:
        new = config_text(fetch_config(container)[0])
    except ValueError as error:
        return f"Cannot compare: {error}."
    # Hide secrets before comparing: a changed line on its own may not show that it belongs to a secret.
    (old, old_secrets), (new, new_secrets) = hide(old), hide(new)
    changes = changed_lines(old, new)
    if old_secrets != new_secrets:
        changes.insert(0, "Hidden secret values also changed.")  # first, so shortening cannot remove it
    return shorten("\n".join(changes), MAX_DIFF) or "No changes since it last worked."


def make_data_folder():
    """Backups and settings hold real data and passwords, so only this account may open the folder they are in."""
    DATA.mkdir(mode=0o700, exist_ok=True)
    DATA.chmod(0o700)


# --- backups ---


def backup_folder(name):
    return DATA / "backups" / name


def backup_files(name):
    """Oldest first."""
    return sorted(backup_folder(name).glob("*.dump"))


def backup_time(file):
    return datetime.strptime(file.stem, BACKUP_TIME).replace(tzinfo=UTC)


# --- tools the agent can use to look around ---


def list_containers():
    lines = []
    for container in watched():
        networks = container.attrs["NetworkSettings"]["Networks"].values()
        hostnames = {alias for network in networks for alias in network.get("Aliases") or []}
        line = f"{container.name}: {state(container)}, hostnames: {', '.join(sorted(hostnames)) or 'none'}"
        if container.labels.get("medic.backup"):
            files = backup_files(container.name)
            line += f", newest backup: {backup_time(files[-1]).isoformat() if files else 'none'}"
        lines.append(line)
    return "\n".join(lines)


def read_logs(container):
    # Read more than is shown, so a secret that started earlier is still recognised.
    logs = get(container).logs(tail=200, timestamps=True)
    if len(logs) > MAX_BYTES:
        # Drop the line that gets cut in half: a secret in it could have lost its name.
        logs = logs[-MAX_BYTES:].partition(b"\n")[2]
    lines = [line.partition(" ") for line in logs.decode(errors="replace").strip("\n").split("\n")]
    texts = redact("\n".join(text for _, _, text in lines)).split("\n")
    shown = [f"{when} {text}" for (when, _, _), text in zip(lines, texts, strict=True)][-50:]
    return "\n".join(shown).strip()[-MAX_CHARS:] or "There are no readable log lines."


def read_config(container):
    target = get(container)
    if not config_path(target):
        return "This container has no settings file."
    current = shorten(redact(config_text(fetch_config(target)[0])), MAX_CHARS) or "The settings file is missing or empty."
    return f"Current settings:\n{current}\n\nChanges since it last worked:\n{config_changes(target)}"
