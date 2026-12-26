"""The incident history, for this computer only: http://localhost:8090"""
import threading
from datetime import datetime
from html import escape
from pathlib import Path
from string import Template

import requests
import uvicorn
from docker.errors import DockerException
from fastapi import FastAPI
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from fastapi.responses import HTMLResponse

from . import containers, history

PAGE = Template((Path(__file__).parent / "page.html").read_text("utf-8"))
INCIDENT = Template("""<article>
<h3>$broken</h3>
<dl>
<dt>When</dt><dd><time datetime="$happened_at">$when</time></dd>
<dt>Cause</dt><dd>$cause</dd>
<dt>Fix</dt><dd>$fix</dd>
<dt>Result</dt><dd class="$tone">$result</dd>
</dl>
</article>""")
RESULTS = {
    "fixed": ("good", "Fixed"),
    "recovered": ("good", "Recovered without the fix"),
    "rejected": ("", "Rejected, nothing was changed"),
    "fix failed": ("bad", "The fix did not work"),
    "needs a person": ("bad", "Needs a person"),
}

app = FastAPI(title="Container Medic")
# Stops other websites from reading this page through a domain name that points at this computer.
app.add_middleware(TrustedHostMiddleware, allowed_hosts=["localhost", "127.0.0.1"])


@app.get("/api/incidents")
def incidents():
    return history.recent(100)


def local_time(timestamp):
    return datetime.fromisoformat(timestamp).astimezone().strftime("%d %b %Y, %H:%M")


def status():
    try:
        states = containers.states()
    except (DockerException, requests.RequestException):
        return "Docker is not answering. Is it running?"
    if not states:
        return "No containers to watch"
    return ", ".join(f"{name}: {state}" for name, state in states.items() if state != "healthy") or "Everything is healthy"


def show(incident):
    tone, result = RESULTS[incident["outcome"]]
    fix = containers.FIX_NAMES[incident["action"]].format(incident["container"])
    values = {**incident, "when": local_time(incident["happened_at"]), "fix": fix, "tone": tone, "result": result}
    # Causes quote the logs of broken apps, so nothing may reach the page as HTML.
    return INCIDENT.substitute({key: escape(str(value)) for key, value in values.items()})


@app.get("/", response_class=HTMLResponse)
def page():
    checked = history.now()
    empty = "<article><p>Nothing has broken yet. Break the demo shop to see an entry here: python shop/break.py stop-db</p></article>"
    html = PAGE.substitute(
        status=escape(status()),
        checked=checked,
        checked_text=local_time(checked),
        incidents="\n".join(map(show, history.recent(100))) or empty,
    )
    return HTMLResponse(html, headers={"Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'"})


def start():
    options = {"host": "127.0.0.1", "port": 8090, "log_level": "warning"}
    threading.Thread(target=uvicorn.run, args=(app,), kwargs=options, daemon=True).start()
