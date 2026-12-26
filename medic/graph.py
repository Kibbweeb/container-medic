"""The repair workflow: diagnose, wait for a person, then repair and check."""
from typing import TypedDict

from docker.errors import APIError
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import agent, backups, containers, fixes


class Incident(TypedDict, total=False):
    broken: dict[str, str]
    proposal: dict[str, str]
    backup: str | None
    approved: bool
    fixed: bool


def diagnose(incident, llm):
    proposal = agent.diagnose(incident["broken"], llm).model_dump()
    # Chosen once, here, so the backup that gets restored is the one the person was shown.
    files = containers.backup_files(proposal["container"]) if proposal["action"] == "restore_backup" else []
    return {"proposal": proposal, "backup": files[-1].name if files else None}


def approve(incident):
    proposal = incident["proposal"]
    question = dict(proposal)
    if proposal["action"] == "restore_config":
        changes = containers.config_changes(containers.get(proposal["container"]))
        question["details"] = f"This undoes these settings changes:\n{changes}"
    if proposal["action"] == "restore_backup":
        question["details"] = (
            f"This puts back the data from {backups.age(incident['backup'])}. "
            "Anything saved after that will be lost. The current database is copied first."
        )
    return {"approved": interrupt(question) is True}


def repair(incident):
    proposal = incident["proposal"]
    try:
        fixes.apply_fix(proposal["container"], proposal["action"], incident["backup"])
    except (APIError, ValueError, OSError) as error:
        print(f"  the fix failed: {error}")
        return {"fixed": False}
    # shortcut: two unrelated failures at once count as not fixed, handle incidents separately if that matters
    return {"fixed": containers.wait_until_all_healthy()}


def build(llm):
    graph = StateGraph(Incident)
    graph.add_node("diagnose", lambda incident: diagnose(incident, llm))
    graph.add_node("approve", approve)
    graph.add_node("repair", repair)
    graph.add_edge(START, "diagnose")
    graph.add_conditional_edges("diagnose", lambda i: END if i["proposal"]["action"] == "ask_human" else "approve")
    graph.add_conditional_edges("approve", lambda i: "repair" if i["approved"] else END)
    graph.add_edge("repair", END)
    # shortcut: a paused approval is lost if the program stops, and it diagnoses again. The SQLite saver would keep it.
    return graph.compile(checkpointer=InMemorySaver())
