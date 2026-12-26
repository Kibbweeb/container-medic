"""Repair guides. The agent sees only their descriptions and opens the one it needs, which keeps requests short."""
import re
from pathlib import Path

SKILLS = Path(__file__).parent.parent / "skills"


def guides():
    files = sorted(SKILLS.glob("*/SKILL.md"))
    return {f.parent.name: re.search(r"^description: (.+)$", f.read_text("utf-8"), re.M)[1] for f in files}


def read_guide(name):
    if name not in guides():
        raise ValueError(f"there is no guide called {name}. Guides: {', '.join(guides())}")
    return (SKILLS / name / "SKILL.md").read_text("utf-8")
