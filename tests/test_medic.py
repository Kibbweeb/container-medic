"""Runs without Docker, a network or an API key: the model and the containers are fakes."""
import io
import itertools
import json
import os
import random
import shlex
import tarfile
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import openai
import pytest
import requests
from fastapi.testclient import TestClient
from langgraph.types import Command
from openai.types.chat import ChatCompletionMessage

from medic import __main__ as program
from medic import agent, backups, containers, fixes, history, skills, telegram, web
from medic.graph import build

STARTED = "2026-01-01T12:00:00.123456789Z"


def archive(text, kind=tarfile.REGTYPE):
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("settings.json")
        info.size, info.type = len(text), kind
        tar.addfile(info, io.BytesIO(text.encode()))
    return buffer.getvalue()


class FakeContainer:
    def __init__(self, name, health="healthy", config=None, edited="2026-01-01T11:00:00Z"):
        self.name, self.status, self.config, self.edited = name, "running", config, edited
        self.labels = {"medic.config": "/app/settings.json"} if config else {}
        self.attrs = {"State": {"Health": {"Status": health}, "StartedAt": STARTED}, "NetworkSettings": {"Networks": {}}}
        self.restarts = 0

    def logs(self, **_):
        return b"ERROR failed to resolve host 'db-old'"

    def get_archive(self, _):
        return [archive(self.config)], {"mtime": self.edited}

    def put_archive(self, _, data):
        self.config = containers.config_text(data)

    def restart(self):
        self.restarts += 1
        self.heal()

    def heal(self):
        self.attrs["State"]["Health"]["Status"] = "healthy"


class FakeModel:
    """Replays a list of (tool, arguments) calls. The last one repeats."""

    def __init__(self, *script):
        self.script, self.requests = list(script), []
        self.chat = SimpleNamespace(completions=self)

    def create(self, messages, **_):
        self.requests.append(json.dumps(messages))
        tool, arguments = self.script.pop(0) if len(self.script) > 1 else self.script[0]
        call = {"id": "1", "type": "function", "function": {"name": tool, "arguments": json.dumps(arguments)}}
        message = ChatCompletionMessage(role="assistant", tool_calls=[call])
        return SimpleNamespace(choices=[SimpleNamespace(message=message)])


@pytest.fixture
def shop(monkeypatch, tmp_path):
    container = FakeContainer("shop-web", config='{"db_host": "db"}')
    monkeypatch.setattr(containers, "watched", lambda: [container])
    monkeypatch.setattr(containers, "DATA", tmp_path)
    monkeypatch.setenv("LLM_MODEL", "fake")
    containers.save_last_good()
    return container


def break_config(shop):
    shop.config = '{"db_host": "db-old"}'
    shop.attrs["State"]["Health"]["Status"] = "unhealthy"


RESTORE = ("propose_fix", {"container": "shop-web", "action": "restore_config", "cause": "Wrong address"})


@pytest.mark.parametrize("answer, restarts, host", [(True, 1, "db"), (False, 0, "db-old"), ("yes", 0, "db-old")])
def test_only_an_explicit_yes_applies_the_fix(shop, answer, restarts, host):
    break_config(shop)
    graph, thread = build(FakeModel(("read_config", {"container": "shop-web"}), RESTORE)), {"configurable": {"thread_id": "1"}}
    paused = graph.invoke({"broken": {"shop-web": "unhealthy"}}, thread)
    assert '+{"db_host": "db-old"}' in paused["__interrupt__"][0].value["details"]
    assert shop.restarts == 0
    result = graph.invoke(Command(resume=answer), thread)
    assert (shop.restarts, json.loads(shop.config)["db_host"]) == (restarts, host)
    assert result.get("fixed", False) is (answer is True)


def test_replaced_settings_are_kept(shop, tmp_path):
    break_config(shop)
    fixes.apply_fix("shop-web", "restore_config")
    [replaced] = (tmp_path / "replaced").iterdir()
    assert "db-old" in containers.config_text(replaced.read_bytes())


@pytest.mark.parametrize(
    "arguments, complaint",
    [
        ({"container": "someone-elses-database", "action": "restart", "cause": "x"}, "not an allowed container"),
        ({"container": "shop-web", "action": "delete", "cause": "x"}, "restart"),
        ({"container": "shop-web"}, "action"),
    ],
)
def test_bad_proposals_are_refused(shop, arguments, complaint):
    result = agent.run_tool("propose_fix", json.dumps(arguments))
    assert result.startswith("Error") and complaint in result


@pytest.mark.parametrize("name, arguments", [("run_shell", '{"command": "rm -rf /"}'), ("read_logs", "not json"), ("read_logs", "[1]")])
def test_bad_tool_calls_become_messages(shop, name, arguments):
    assert agent.run_tool(name, arguments).startswith("Error")


def test_agent_stops_after_the_step_limit(shop):
    model = FakeModel(("read_logs", {"container": "shop-web"}))
    assert agent.diagnose({"shop-web": "unhealthy"}, model).action == "ask_human"
    assert len(model.requests) == agent.MAX_STEPS


def test_settings_edited_after_startup_are_not_saved_as_good(shop):
    shop.config, shop.edited = '{"db_host": "db-old"}', "2026-01-01T13:00:00Z"
    containers.save_last_good()
    assert "db-old" not in containers.config_text(containers.last_good_copy(shop).read_bytes())


@pytest.mark.parametrize(
    "text",
    [
        '"db_password": "hunter2"',
        '"db_password": "a\\"hunter2"',
        "API_KEY=hunter2",
        "postgres://shop:hunter2@db:5432/shop",
        "Authorization: Bearer hunter2",
        "Authorization: Basic hunter2",
        "redis://:hunter2@cache:6379",
        "password: correct horse hunter2",
        "DB_PASSWORD=abc,hunter2",
        "Server=db;Pwd=hunter2;",
        "postgres://me@corp:hunter2@db/shop",
        "-----BEGIN PRIVATE KEY-----\nhunter2\n-----END PRIVATE KEY-----",
        "-----BEGIN PRIVATE KEY-----\nhunter2",
        "db:\n  password: |\n    one\n\n    hunter2\n  port: 1",
        "db:\r\n  password: |\r\n    one\r\n\r\n    hunter2\r\n  port: 1",
        '"tokens": [\n  "hunter2"\n]',
        '"credentials": {\n  "user": "hunter2"\n}',
        '"tokens": [\n["a"],\n["hunter2"]\n]',
        '{"port": 1, "tokens": [["a"], "hunter2"]}',
        "password: [a]hunter2",
        "tokens:\n- one\n- hunter2\nport: 1",
        "hunter2\n-----END PRIVATE KEY-----\nready",
        "-----BEGIN A-----\nx\n-----END A----------BEGIN B-----\nhunter2\n-----END B-----",
        'SECRET="one\nhunter2"',
        'password = b"""one\nhunter2"""',
        'password = """one "two\nhunter2"""',
        "password = b'one\\\nhunter2'",
        "PASSWORD=$'one\nhunter2'",
        'PASSWORD=one"two\nhunter2"',
        "PASSWORD=one'two\nhunter2'",
        "secrets:\n  PASSWORD=one'two\nhunter2'",
        "PASSWORD='one\\'\"'\ntwo\nhunter2\"",
        '5" disk, password="one\nhunter2"',
        'password: 5" disk\ntoken: "one\nhunter2"',
        'password: 5" disk, token: "one\nhunter2"',
        "password: x, SECRET=\nhunter2",
        "users' list, SECRET=[\"it's\",\n\"hunter2\"]",
        "password:\nhunter2",
        "password:\nsecret:\nhunter2",
        "PASSWORD=one\\\nhunter2",
        '"tokens": [\n"a]b",\n"hunter2"\n]',
        '{"password": "x"}, "tokens": [\n"hunter2"\n]',
        '{"key": "-----BEGIN KEY-----END KEY-----", "tokens": [\n"hunter2"\n]}',
        r'{"message": "{\"password\": \"hunter2\"}"}',
    ],
)
def test_secrets_are_hidden(text):
    assert "hunter2" not in containers.redact(text)


def test_errors_stay_readable():
    line = "failed to resolve host 'db-old': Name or service not known, password authentication failed for user"
    assert containers.redact(line) == line


def test_model_never_sees_the_password(shop):
    shop.config = '{"db_password": "hunter2"}'
    model = FakeModel(("read_config", {"container": "shop-web"}), RESTORE)
    agent.diagnose({"shop-web": "unhealthy"}, model)
    assert "[hidden]" in model.requests[-1] and "hunter2" not in "".join(model.requests)


# --- the watch loop ---


class FakePerson:
    def __init__(self, answer=True, before_answer=lambda: None):
        self.answer, self.before_answer, self.told, self.asked = answer, before_answer, [], []

    def tell(self, text):
        self.told.append(text)

    def ask(self, text, no_longer_needed):
        self.asked.append(text)
        self.before_answer()
        return self.answer


def watch_for(monkeypatch, checks, model, person):
    """Run the endless watch loop for a number of pauses."""
    pauses = iter(range(checks))

    def sleep(_):
        if next(pauses, None) is None:
            raise KeyboardInterrupt

    monkeypatch.setattr(program.time, "sleep", sleep)
    with pytest.raises(KeyboardInterrupt):
        program.watch(build(model), person)


def test_approved_fix_is_applied_once(shop, monkeypatch):
    break_config(shop)
    person = FakePerson(answer=True)
    watch_for(monkeypatch, 6, FakeModel(RESTORE), person)
    assert (len(person.asked), shop.restarts) == (1, 1)
    assert "Fixed" in person.told[-1]


def test_rejected_fix_is_not_asked_again_until_it_recovers(shop, monkeypatch):
    break_config(shop)
    person = FakePerson(answer=False)
    watch_for(monkeypatch, 6, FakeModel(RESTORE), person)
    assert (len(person.asked), shop.restarts) == (1, 0)


def test_late_approval_changes_nothing_if_it_already_recovered(shop, monkeypatch):
    break_config(shop)
    person = FakePerson(True, before_answer=lambda: shop.attrs["State"]["Health"].update(Status="healthy"))
    watch_for(monkeypatch, 4, FakeModel(RESTORE), person)
    assert shop.restarts == 0


def failing_model(status):
    def create(**_):
        response = httpx.Response(status, request=httpx.Request("POST", "http://ai"))
        raise openai.APIStatusError("busy", response=response, body=None)

    return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))


def test_keeps_watching_when_the_ai_is_overloaded(shop, monkeypatch):
    break_config(shop)
    person = FakePerson()
    watch_for(monkeypatch, 8, failing_model(503), person)
    assert len(person.told) == 1 and "not available" in person.told[0]


def test_stops_when_the_key_is_wrong(shop, monkeypatch):
    break_config(shop)
    monkeypatch.setattr(program.time, "sleep", lambda _: None)
    with pytest.raises(openai.APIStatusError):
        program.watch(build(failing_model(401)), FakePerson())


# --- Telegram ---

OWNER, STRANGER = 111, 222


@pytest.fixture
def bot(monkeypatch):
    bot = telegram.Telegram("SECRET-TOKEN", OWNER)
    bot.sent, bot.taps = [], []

    def post(url, json, timeout):
        method = url.rsplit("/", 1)[1]
        bot.sent.append((method, json))
        result = {"message_id": 5}
        if method == "getUpdates":
            sender, label = bot.taps.pop(0)
            buttons = next(sent for name, sent in bot.sent if name == "sendMessage")["reply_markup"]["inline_keyboard"][0]
            data = next((b["callback_data"] for b in buttons if b["text"] == label), label)
            result = [{"update_id": len(bot.sent), "callback_query": {"id": "q", "from": {"id": sender}, "data": data}}]
        return SimpleNamespace(json=lambda: {"ok": True, "result": result})

    monkeypatch.setattr(telegram.requests, "post", post)
    return bot


@pytest.mark.parametrize("label, expected", [("Approve", True), ("Reject", False)])
def test_owner_can_answer(bot, label, expected):
    bot.taps = [(OWNER, label)]
    assert bot.ask("Fix it?", lambda: False) is expected


def test_strangers_and_old_buttons_cannot_approve(bot):
    bot.taps = [(STRANGER, "Approve"), (OWNER, "Approve:0ld"), (OWNER, "Reject")]
    assert bot.ask("Fix it?", lambda: False) is False
    assert bot.taps == []


def test_request_closes_when_the_problem_goes_away(bot):
    checks = iter([False, True])
    bot.taps = [(STRANGER, "Approve")]
    assert bot.ask("Fix it?", lambda: next(checks)) is None
    assert bot.sent[-1][0] == "editMessageText" and "No longer needed" in bot.sent[-1][1]["text"]


def test_network_errors_never_show_the_token(monkeypatch, capsys):
    def post(url, **_):
        raise requests.ConnectionError(f"cannot reach {url}")

    monkeypatch.setattr(telegram.requests, "post", post)
    telegram.Telegram("SECRET-TOKEN", OWNER).tell("hello")
    output = capsys.readouterr().out
    assert "ConnectionError" in output and "SECRET-TOKEN" not in output


# --- memory, guides and history ---


def test_every_outcome_is_remembered(shop, monkeypatch):
    break_config(shop)
    watch_for(monkeypatch, 4, FakeModel(RESTORE), FakePerson(answer=False))
    [incident] = TestClient(web.app, base_url="http://localhost").get("/api/incidents").json()
    assert (incident["container"], incident["action"], incident["outcome"]) == ("shop-web", "restore_config", "rejected")


def test_agent_is_told_about_past_incidents(shop):
    history.record({"shop-web": "unhealthy"}, dict(RESTORE[1], cause="Wrong address."), "fix failed")
    model = FakeModel(RESTORE)
    agent.diagnose({"shop-web": "unhealthy"}, model)
    assert "restore_config on shop-web. Result: fix failed" in model.requests[0]


def test_agent_can_open_every_guide_and_nothing_else():
    for name, description in skills.guides().items():
        assert description and agent.run_tool("read_guide", json.dumps({"name": name})).startswith("---")
    assert agent.run_tool("read_guide", '{"name": "../../.env"}').startswith("Error")


def test_person_is_told_when_a_problem_keeps_happening(shop, monkeypatch):
    person = FakePerson()
    for _ in range(2):
        break_config(shop)
        watch_for(monkeypatch, 3, FakeModel(RESTORE), person)
    assert ["keeps happening" in text for text in person.asked] == [False, True]


def test_long_explanations_are_refused(shop):
    long = dict(RESTORE[1], cause="x" * 601)
    assert agent.run_tool("propose_fix", json.dumps(long)).startswith("Error")


@pytest.mark.parametrize("outcome", program.OUTCOMES)
def test_page_shows_every_outcome_without_running_log_content(shop, outcome):
    history.record({"shop-web": "unhealthy"}, dict(RESTORE[1], cause="<script>alert(1)</script>"), outcome)
    page = TestClient(web.app, base_url="http://localhost").get("/").text
    assert "Everything is healthy" in page and web.RESULTS[outcome][1] in page
    assert "<script>" not in page and "&lt;script&gt;" in page


def test_page_explains_when_there_is_nothing_to_show(shop, monkeypatch):
    def unreachable():
        raise requests.ConnectionError

    monkeypatch.setattr(containers, "watched", unreachable)
    page = TestClient(web.app, base_url="http://localhost").get("/").text
    assert "Nothing has broken yet" in page and "Docker is not answering" in page


def test_hiding_secrets_keeps_the_settings_around_them():
    text = 'db:\n  password: |\n    one\n    two\n  port: 5432\n"tokens": [\n  "one"\n],\n"host": "db"'
    visible = 'db:\n  password: [hidden]\n[hidden]\n[hidden]\n  port: 5432\n"tokens": [hidden]\n[hidden]\n[hidden]\n"host": "db"'
    assert containers.redact(text) == visible


def random_value(chance, text, depth=0):
    kind = chance.choice(["text", "list", "group"]) if depth < 3 else "text"
    if kind == "text":
        noise = [chance.choice(["a", " ", "[", "]", "{", "}", '"', "'", "\\", "\n", ":", ",", "="]) for _ in range(4)]
        return "".join(noise[:2]) + text + "".join(noise[2:])
    values = [random_value(chance, text, depth + 1) for _ in range(chance.randint(0, 3))]
    return values if kind == "list" else {f"name{number}": value for number, value in enumerate(values)}


def test_no_secret_survives_in_random_settings():
    chance = random.Random(1)
    for _ in range(3000):
        names = chance.sample(["host", "db_password", "port", "tokens", "apiKey", "title"], 4)
        settings = {name: random_value(chance, "visible" if name in ("host", "port", "title") else "hunter2") for name in names}
        text = json.dumps(chance.choice([settings, [settings, settings], {"app": settings}]), indent=chance.choice([None, 0, 2, "\t"]))
        for version in (text, json.dumps({"message": text}), f"settings = {text}\ndone"):
            shown = containers.redact(version)
            assert "hunter2" not in shown, version
            assert shown.count("\n") == version.count("\n")


def test_no_secret_survives_in_random_shell_and_python_settings():
    chance = random.Random(2)
    for _ in range(3000):
        noise = [chance.choice(["a", " ", "[", "}", '"', "'", "\\", "\n", "=", "b", "$"]) for _ in range(8)]
        value = "".join(noise[:4]) + "hunter2" + "".join(noise[4:])
        python = value.replace("\\", "\\\\").replace('"""', "").rstrip('"')
        prefix = chance.choice(["", "b", "rb", "f"])
        before = chance.choice(["", "", "it's ", "users' ", '5" ', "'a' ", 'token: 5" disk\n', 'token: 5" disk, ', "token=it's pwd=[ ", "token=users' [\n", "tokens: [{\n"])
        for version in (f"HOST=db\n{before}DB_PASSWORD={shlex.quote(value)}\nPORT=1", f'{before}password = {prefix}"""{python}"""\nport = 1'):
            assert "hunter2" not in containers.redact(version), version


@pytest.mark.parametrize("line", ["password: don't know", 'connect("host=db password=x") failed', "secret = b'x'", 'token: ""', """args='{"password":"x"}'"""])
def test_ordinary_lines_do_not_hide_the_rest_of_the_log(line):
    assert containers.redact(f"{line}\nshop started").endswith("\nshop started")


@pytest.mark.skipif(os.name == "nt", reason="Windows does not use these permissions")
def test_other_accounts_cannot_open_the_data_folder(monkeypatch, tmp_path):
    monkeypatch.setattr(containers, "DATA", tmp_path / "data")
    (tmp_path / "data").mkdir(mode=0o755)
    containers.make_data_folder()
    assert (tmp_path / "data").stat().st_mode & 0o777 == 0o700


def test_secrets_over_several_log_lines_are_hidden(shop, monkeypatch):
    lines = ["starting", "-----BEGIN PRIVATE KEY-----", *["hunter2"] * 60, "-----END PRIVATE KEY-----", "db password:", "  hunter2", "ready"]
    log = "".join(f"2026-01-01T00:00:00Z {line}\n" for line in lines).encode()
    monkeypatch.setattr(shop, "logs", lambda tail, **_: b"\n".join(log.split(b"\n")[-tail - 1 :]))
    shown = containers.read_logs("shop-web")
    assert "hunter2" not in shown and shown.endswith("Z ready") and len(shown.split("\n")) == 50


@pytest.mark.parametrize("piece", ["a", " ", "\t", "\n", " \n", "[", "password", "password:\n ", "token:", "token: '", "a='token=\"", "token:[", "token:[\n", "token=['\n", "a='token=[\"\n", "token:{", 'token:"', "://a:", "-----BEGIN A-----", "secret: |\n ", "bearer "])
def test_hostile_text_cannot_freeze_the_agent(piece):
    started = time.monotonic()
    containers.redact(piece * (containers.MAX_BYTES // len(piece)))
    assert time.monotonic() - started < 10


@pytest.mark.parametrize(
    "received",
    [archive("", tarfile.DIRTYPE), archive("", tarfile.SYMTYPE), archive("x" * 70_000), b"not a tar file", b""],
    ids=["folder", "link", "too big", "garbage", "nothing"],
)
def test_unusual_settings_paths_do_not_stop_the_watcher(shop, monkeypatch, received):
    good = containers.last_good_copy(shop).read_bytes()
    monkeypatch.setattr(shop, "get_archive", lambda _: ([received], {"mtime": shop.edited}))
    containers.save_last_good()
    assert containers.last_good_copy(shop).read_bytes() == good
    assert "not a normal file" in containers.config_changes(shop)
    assert agent.run_tool("read_config", '{"container": "shop-web"}').startswith("Error")


def test_reading_stops_when_a_file_never_ends(shop, monkeypatch):
    monkeypatch.setattr(shop, "get_archive", lambda _: (itertools.repeat(b"x" * 1000), {"size": 10}))
    with pytest.raises(ValueError):
        containers.fetch_config(shop)


def test_changed_secrets_are_mentioned_but_never_shown(shop):
    shop.config = '{"db_host": "db",\n"db_password": "old-hunter2"}'
    containers.save_last_good()
    shop.config = '{"db_host": "db-old",\n"db_password": "new-hunter2"}'
    changes = containers.config_changes(shop)
    assert "db-old" in changes and "Hidden secret values also changed" in changes and "hunter2" not in changes


def test_changed_secrets_are_mentioned_even_when_other_changes_are_cut_off(shop):
    shop.config = "password: old\n" + "a: 1\n" * 2000
    containers.save_last_good()
    shop.config = "password: new\n" + "b: 2\n" * 2000
    changes = containers.config_changes(shop)
    assert changes.startswith("Hidden secret values also changed") and "more characters not shown" in changes


def test_half_a_log_line_is_dropped(shop, monkeypatch):
    line = b"now password=" + b"x" * containers.MAX_BYTES + b"hunter2\nnow last line"
    monkeypatch.setattr(shop, "logs", lambda **_: line)
    assert containers.read_logs("shop-web") == "now last line"


def test_page_refuses_other_host_names(shop):
    assert TestClient(web.app, base_url="http://evil.example").get("/api/incidents").status_code == 400


def test_cut_off_changes_are_announced_before_approval(shop, bot):
    shop.config = "\n".join(f"line {number}" for number in range(2000))
    changes = containers.config_changes(shop)
    assert "more characters not shown]" in changes
    bot.taps = [(OWNER, "Reject")]
    bot.ask(f"Fix: restore\n\n{changes}", lambda: False)
    assert "more characters not shown]" in bot.sent[0][1]["text"]


# --- backups ---


class FakeDatabase(FakeContainer):
    """The "database" is just some bytes. Restoring replaces them."""

    def __init__(self):
        super().__init__("shop-db")
        self.labels = {"medic.backup": "postgres"}
        self.data, self.uploaded, self.fail = b"PGDMP good", None, None

    def put_archive(self, _, data):
        self.uploaded = containers.config_text(data).encode()

    def execute(self, command):
        if self.fail and self.fail in command:
            return 1, b"", b"FATAL: disk is full"
        if "pg_dump" in command:
            return 0, self.data, b""
        if "pg_restore" in command:
            self.data = self.uploaded
            self.heal()
        return 0, b"", b""


@pytest.fixture
def db(shop, monkeypatch):
    database = FakeDatabase()
    monkeypatch.setattr(containers, "watched", lambda: [shop, database])
    monkeypatch.setattr(backups, "execute", lambda container, command: container.execute(command))
    monkeypatch.setattr(backups, "unconfirmed", {})
    monkeypatch.setattr(backups, "tried", {})
    return database


def pass_time(monkeypatch, **amount):
    later = datetime.now(UTC) + timedelta(**amount)
    monkeypatch.setattr(backups, "datetime", SimpleNamespace(now=lambda zone=None: later))


def saved():
    return [file.read_bytes() for file in containers.backup_files("shop-db")]


def test_backup_counts_only_after_everything_stayed_healthy(db, monkeypatch):
    backups.check(True)
    assert saved() == []
    pass_time(monkeypatch, minutes=3)
    backups.check(True)
    backups.check(True)
    assert saved() == [b"PGDMP good"] and backups.unconfirmed == {}


def test_backup_is_thrown_away_if_something_breaks_first(db, monkeypatch):
    db.data = b"PGDMP damaged"
    backups.check(True)
    backups.check(False)
    db.data = b"PGDMP good"
    backups.check(True)
    pass_time(monkeypatch, minutes=3)
    backups.check(True)
    assert saved() == [b"PGDMP good"]


def test_only_the_newest_backups_are_kept(db):
    for hour in range(backups.KEEP + 3):
        backups.save("shop-db", datetime(2026, 1, 1, tzinfo=UTC) + timedelta(hours=hour), str(hour).encode())
    assert saved()[0] == b"3" and len(saved()) == backups.KEEP


def test_failed_backup_is_reported_once_an_hour(db, monkeypatch):
    db.fail = "pg_dump"
    assert ["disk is full" in problem for problem in backups.check(True)] == [True]
    assert backups.check(True) == []
    pass_time(monkeypatch, minutes=61)
    assert len(backups.check(True)) == 1


RESTORE_BACKUP = ("propose_fix", {"container": "shop-db", "action": "restore_backup", "cause": "The products table is gone."})


def lose_data(shop, db):
    backups.save("shop-db", datetime.now(UTC) - timedelta(minutes=40), b"PGDMP good")
    db.data = b"PGDMP damaged"
    shop.attrs["State"]["Health"]["Status"] = "unhealthy"
    db.heal = shop.heal


def test_restore_uses_the_approved_backup_and_keeps_the_current_data(shop, db, tmp_path):
    lose_data(shop, db)
    graph, thread = build(FakeModel(RESTORE_BACKUP)), {"configurable": {"thread_id": "1"}}
    paused = graph.invoke({"broken": {"shop-web": "unhealthy"}}, thread)
    assert "(40 min ago)" in paused["__interrupt__"][0].value["details"]
    backups.save("shop-db", datetime.now(UTC), b"PGDMP newer, never shown to the person")
    assert graph.invoke(Command(resume=True), thread)["fixed"]
    assert db.data == b"PGDMP good"
    assert [file.read_bytes() for file in (tmp_path / "replaced").iterdir()] == [b"PGDMP damaged"]


def test_nothing_is_restored_if_the_current_data_cannot_be_copied(shop, db):
    lose_data(shop, db)
    db.fail = "pg_dump"
    graph, thread = build(FakeModel(RESTORE_BACKUP)), {"configurable": {"thread_id": "1"}}
    graph.invoke({"broken": {"shop-web": "unhealthy"}}, thread)
    assert graph.invoke(Command(resume=True), thread)["fixed"] is False
    assert db.data == b"PGDMP damaged"


def test_agent_sees_backups_and_cannot_restore_without_one(db):
    assert "newest backup: none" in containers.list_containers()
    assert "no backup" in agent.run_tool(*[RESTORE_BACKUP[0], json.dumps(RESTORE_BACKUP[1])])
    backups.save("shop-db", datetime(2026, 1, 1, tzinfo=UTC), b"PGDMP")
    assert "newest backup: 2026-01-01T00:00:00+00:00" in containers.list_containers()


def test_endless_backup_output_is_refused(monkeypatch):
    api = SimpleNamespace(exec_create=lambda *_: {"Id": "1"}, exec_start=lambda *_, **__: itertools.repeat((b"x" * 1000, None)))
    monkeypatch.setattr(backups, "MAX_BYTES", 50_000)
    with pytest.raises(ValueError, match="larger than"):
        backups.execute(SimpleNamespace(id="1", client=SimpleNamespace(api=api)), "pg_dump")
