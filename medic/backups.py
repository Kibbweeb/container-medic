"""PostgreSQL backups, made with the database's own tools inside its container."""
import io
import tarfile
from datetime import UTC, datetime, timedelta

from docker.errors import APIError

from . import containers, history

EVERY = timedelta(hours=1)
KEEP = 24
# A failure takes a while to show. Docker's default health check needs 90 seconds, so wait longer than that.
CONFIRM_AFTER = timedelta(minutes=2)
# shortcut: a backup is held in memory, stream it to disk to support bigger databases
MAX_BYTES = 500_000_000

UPLOAD = "medic-restore.dump"
USER, DATABASE = "${POSTGRES_USER:-postgres}", "${POSTGRES_DB:-${POSTGRES_USER:-postgres}}"
DUMP = f'exec pg_dump -U "{USER}" -Fc "{DATABASE}"'
# One transaction: either everything is restored or nothing changes.
RESTORE = (
    f'PGOPTIONS="-c lock_timeout=10s" exec pg_restore -U "{USER}" -d "{DATABASE}" '
    f"--clean --if-exists --single-transaction /tmp/{UPLOAD}"
)

unconfirmed = {}  # container name: (when, backup), waiting to see if everything stays healthy
tried = {}  # container name: when, so a failing backup is not repeated every few seconds


def execute(container, command):
    """Returns the exit code, output and errors. Gives up on endless output."""
    api = container.client.api
    job = api.exec_create(container.id, ["sh", "-c", command])["Id"]
    output, errors = bytearray(), bytearray()
    for more_output, more_errors in api.exec_start(job, stream=True, demux=True):
        output += more_output or b""
        errors += more_errors or b""
        if len(output) + len(errors) > MAX_BYTES:
            raise ValueError(f"the backup is larger than {MAX_BYTES // 1_000_000} MB, which this tool cannot handle")
    return api.exec_inspect(job)["ExitCode"], bytes(output), bytes(errors)


def run(container, command):
    code, output, errors = execute(container, command)
    if code != 0:
        raise ValueError(containers.redact(errors.decode(errors="replace")).strip()[-300:] or f"exit code {code}")
    return output


def dump(container):
    data = run(container, DUMP)
    if not data.startswith(b"PGDMP"):
        raise ValueError("pg_dump did not return a backup")
    return data


def save(name, taken, data):
    file = containers.backup_folder(name) / f"{taken:{containers.BACKUP_TIME}}.dump"
    file.parent.mkdir(parents=True, exist_ok=True)
    unfinished = file.with_suffix(".tmp")
    unfinished.write_bytes(data)
    unfinished.replace(file)
    for old in containers.backup_files(name)[:-KEEP]:
        old.unlink()


def is_due(name, now):
    times = [containers.backup_time(file) for file in containers.backup_files(name)[-1:]] + [tried.get(name)]
    return all(now - time >= EVERY for time in times if time)


def check(everything_healthy):
    """Take, confirm and tidy up backups. Returns problems the person should know about."""
    problems, now = [], datetime.now(UTC)
    for container in containers.watched():
        name = container.name
        if container.labels.get("medic.backup") != "postgres":
            continue
        if not everything_healthy:
            # The damage may already be in the unconfirmed backup.
            if unconfirmed.pop(name, None):
                tried.pop(name, None)
            continue
        try:
            if name in unconfirmed:
                taken, data = unconfirmed[name]
                if now - taken >= CONFIRM_AFTER:
                    del unconfirmed[name]
                    save(name, taken, data)
                    print(f"  Backup of {name} saved.")
            elif is_due(name, now):
                tried[name] = now
                unconfirmed[name] = (now, dump(container))
        except (ValueError, APIError, OSError) as error:
            problems.append(f"I could not back up {name}. Next try in an hour.\n\n{error}")
    return problems


def age(file_name):
    taken = containers.backup_time(containers.DATA / file_name)
    minutes = int((datetime.now(UTC) - taken).total_seconds() // 60)
    ago = f"{minutes} min" if minutes < 120 else f"{minutes // 60} hours"
    return f"{history.local_time(taken)} ({ago} ago)"


def restore(container, file_name):
    """Put back exactly the backup that was approved, after copying the current database."""
    backup = (containers.backup_folder(container.name) / file_name).read_bytes()
    current = containers.DATA / "replaced" / f"{container.name}-{datetime.now():%Y%m%d-%H%M%S}.dump"
    current.parent.mkdir(parents=True, exist_ok=True)
    current.write_bytes(dump(container))
    upload = io.BytesIO()
    with tarfile.open(fileobj=upload, mode="w") as tar:
        details = tarfile.TarInfo(UPLOAD)
        details.size, details.mode = len(backup), 0o600
        tar.addfile(details, io.BytesIO(backup))
    try:
        container.put_archive("/tmp", upload.getvalue())
        run(container, RESTORE)
    finally:
        execute(container, f"rm -f /tmp/{UPLOAD}")
