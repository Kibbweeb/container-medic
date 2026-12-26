"""The repair workflow: diagnose, wait for a person, then repair and check."""
from typing import TypedDict

from docker.errors import APIError
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import interrupt

from . import agent, containers


class Incident(TypedDict, total=False):
    broken: dict[str, str]
    proposal: dict[str, str]
    approved: bool
    fixed: bool


def approve(incident):
    proposal = incident["proposal"]
    question = dict(proposal)
    if proposal["action"] == "restore_config":
        question["changes"] = containers.config_changes(containers.get(proposal["container"]))
    return {"approved": interrupt(question) is True}


def repair(incident):
    proposal = incident["proposal"]
    try:
        containers.apply_fix(proposal["container"], proposal["action"])
    except (APIError, ValueError) as error:
        print(f"  the fix failed: {error}")
        return {"fixed": False}
    # shortcut: two unrelated failures at once count as not fixed, handle incidents separately if that matters
    return {"fixed": containers.wait_until_all_healthy()}


def build(llm):
    graph = StateGraph(Incident)
    graph.add_node("diagnose", lambda incident: {"proposal": agent.diagnose(incident["broken"], llm).model_dump()})
    graph.add_node("approve", approve)
    graph.add_node("repair", repair)
    graph.add_edge(START, "diagnose")
    graph.add_conditional_edges("diagnose", lambda i: END if i["proposal"]["action"] == "ask_human" else "approve")
    graph.add_conditional_edges("approve", lambda i: "repair" if i["approved"] else END)
    graph.add_edge("repair", END)
    # shortcut: a paused approval is lost if the program stops, and it diagnoses again. The SQLite saver would keep it.
    return graph.compile(checkpointer=InMemorySaver())
