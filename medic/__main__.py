"""Watch the labelled containers and repair them with approval: python -m medic"""
import os
import sys
import time
import uuid

import openai
import requests
from docker.errors import DockerException
from dotenv import load_dotenv
from langgraph.types import Command

from . import agent, backups, containers, fixes, history, web
from .graph import build
from .telegram import Telegram

CHECK_EVERY = 5
AI_RETRY_AFTER = 300
OUTCOMES = {
    "fixed": "Fixed. Everything is healthy again.",
    "fix failed": "The fix did not work. A person needs to look at it.",
    "rejected": "I changed nothing, and I will leave this alone until it is healthy again.",
    "recovered": "Everything is healthy again without my help. I changed nothing.",
    "needs a person": "I have no safe fix for this. A person needs to look at it.",
}


class Terminal:
    def tell(self, text):
        print(text)

    def ask(self, text, no_longer_needed):
        return input(f"{text}\n\nApply this fix? [y/N] ").strip().lower() == "y"


# shortcut: one incident at a time, nothing else is checked while it waits for an answer
def handle(graph, person, broken):
    """Returns True if everything is healthy again."""
    thread = {"configurable": {"thread_id": str(uuid.uuid4())}}
    result = graph.invoke({"broken": broken}, thread)
    proposal = result["proposal"]
    report = f"Broken: {', '.join(f'{name} ({state})' for name, state in broken.items())}\n\nCause: {proposal['cause']}"
    if times := history.times_today(proposal["container"]):
        report += f"\n\nThis keeps happening: {proposal['container']} already had {times} incident(s) in the last 24 hours."
    if "__interrupt__" not in result:
        person.tell(report)
        outcome = "needs a person"
    else:
        report += f"\n\nFix: {fixes.FIX_NAMES[proposal['action']].format(proposal['container'])}"
        if details := result["__interrupt__"][0].value.get("details"):
            report += f"\n\n{details}"
        approved = person.ask(report, containers.all_healthy)
        if approved is None or containers.all_healthy():
            outcome = "recovered"
        else:
            result = graph.invoke(Command(resume=approved), thread)
            outcome = "rejected" if not approved else "fixed" if result["fixed"] else "fix failed"
    history.record(broken, proposal, outcome)
    person.tell(OUTCOMES[outcome])
    return outcome in ("fixed", "recovered")


def watch(graph, person):
    seen_broken, left_alone, ai_was_down = set(), set(), False
    while True:
        containers.save_last_good()
        states = containers.states()
        broken = {name: state for name, state in states.items() if state in containers.BROKEN}
        for problem in backups.check(all(state == "healthy" for state in states.values())):
            person.tell(problem)
        left_alone = {name for name in left_alone if states.get(name) != "healthy"}
        # Two checks in a row, so a normal restart does not count as a failure.
        confirmed = {name: state for name, state in broken.items() if name in seen_broken}
        seen_broken = set(broken)
        if confirmed.keys() - left_alone:
            print(f"\n{', '.join(confirmed)} broke. Asking the AI to investigate...")
            try:
                if handle(graph, person, confirmed):
                    seen_broken = set()
                else:
                    left_alone |= confirmed.keys()
                ai_was_down = False
            except openai.APIError as error:
                if getattr(error, "status_code", None) in (400, 401, 403, 404):
                    raise  # wrong key, model or request: waiting will not help
                if not ai_was_down:
                    person.tell(f"{', '.join(confirmed)} broke, but the AI is not available. I will keep trying.")
                ai_was_down = True
                print(f"  {error}")
                time.sleep(AI_RETRY_AFTER)
        time.sleep(CHECK_EVERY)


def main():
    load_dotenv()
    missing = [name for name in ("LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL") if not os.environ.get(name)]
    if missing:
        sys.exit(f"Fill in {', '.join(missing)} in the .env file first. See .env.example.")
    token, chat_id = os.environ.get("TELEGRAM_BOT_TOKEN"), os.environ.get("TELEGRAM_CHAT_ID")
    if token and not chat_id:
        sys.exit("Run `python -m medic.telegram` to find your TELEGRAM_CHAT_ID, then put it in the .env file.")
    if not containers.watched():
        sys.exit("No containers are labelled medic.enabled=true. Start the demo shop first, see README.md.")
    containers.make_data_folder()
    person = Telegram(token, chat_id) if token else Terminal()
    person.tell(f"Watching {', '.join(containers.states())}.")
    web.start()
    print("Past incidents: http://localhost:8090\nPress Ctrl+C to stop.")
    watch(build(agent.connect()), person)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nStopped.")
    except openai.APIError as error:
        sys.exit(f"The AI model could not be used: {error}")
    except (DockerException, requests.RequestException) as error:
        sys.exit(f"Docker could not be used. Is Docker Desktop running? {error}")
