"""A chat: one person asks, the chosen agents answer, for as long as it is useful.

It runs as a panel led by that person (a consultation with one agent), so the plan,
limits, records and read-only access are the same as in every other run.
"""

from __future__ import annotations

import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from comitia import contract, control, plan, records, roles, runner, store

Row = dict[str, Any]
NAME = "chat"
# Every message starts one session for each agent it goes to, so a chat needs some limit.
MESSAGES = 30
MAX_AGENTS = 8

INSTRUCTIONS = """\
You are in a group chat with a person and possibly other AI agents. "lead" is the person.
The goal is the message that opened the chat. Later messages can move on from it.
Reply to the lead's latest message, addressed to you. Write as you would in a chat: start with \
the answer, keep it short unless asked for depth, and use Markdown only where it helps.
Read the earlier turns first. Build on them, or say plainly where you disagree and why. Do not \
repeat what another agent already said.
Look at the project's files when the answer depends on them, and name the files you used. Say \
when you are unsure or could not check something."""
ROLE = """

Your role in this chat: {name}. {brief}
Answer from this role. Leave the rest to the others, unless it is serious and nobody raised it."""


def instructions(name: str) -> str:
    """What an agent is told. One that is named after a ready-made role also gets its brief."""
    role = roles.of(name)
    return INSTRUCTIONS + (
        ROLE.format(name=role.name, brief=role.instructions) if role else ""
    )


def recipe(agents: Any) -> contract.Recipe:
    """The panel behind a chat with these agents."""
    if not isinstance(agents, list) or not all(isinstance(agent, dict) for agent in agents):
        raise ValueError("Choose the agents to chat with.")
    if not 1 <= len(agents) <= MAX_AGENTS:
        raise ValueError(f"Choose between 1 and {MAX_AGENTS} agents.")
    participants: Row = {}
    for agent in agents:
        name = str(agent.get("id") or "")
        if name in participants:
            raise ValueError("Give each agent a different name.")
        participants[name] = {
            "tool": agent.get("tool"),
            "model": agent.get("model") or None,
            "effort": agent.get("effort") or None,
            "instructions": instructions(name),
        }
    return contract.Recipe.model_validate(
        {
            "participants": participants,
            "lead": {"human": True, "authority": "decide"},
            "exchange": {
                "type": "panel" if len(participants) > 1 else "consultation",
                "visibility": "shared",
                "max_rounds": MESSAGES,
            },
            "outputs": {
                "conclusion": {"type": "decision", "source": "lead", "primary": True},
                "conversation": {"type": "transcript", "source": "exchange"},
            },
        }
    )


def _seconds(call: Row) -> int | None:
    try:
        end = call.get("finished")
        until = datetime.fromisoformat(end) if end else datetime.now(tz=UTC)
        return max(0, int((until - datetime.fromisoformat(call["started"])).total_seconds()))
    except (KeyError, TypeError, ValueError):
        return None


def _reply(who: str, call: Row, active: bool) -> Row:
    state = call.get("state")
    entry: Row = {"who": who, "state": "waiting" if active else "stopped", "value": None}
    if state == "committed":
        entry.update(state="answered", value=str(call["value"]), seconds=_seconds(call))
    elif state == "started" and active:
        entry.update(state="working", seconds=_seconds(call))
    elif state == "failed" and not (active and not call.get("skip")):
        code = str(call.get("failure_code") or "failed")
        stopped = code in {"cancelled", "uncertain"}
        entry.update(
            state="stopped" if stopped else "failed",
            reason=None if stopped else runner.explain_failure(code),
        )
    return entry


def view(folder: store.RunFolder, checked: plan.Plan) -> Row:
    """The conversation so far and whose turn it is, from one reading of the ledger."""
    assert checked.spec and checked.lead
    for _ in range(5):
        # Two files describe a turn. Read them again if a handoff fell in between.
        state = folder.read_state()
        ledger = records.Ledger(folder).data
        if folder.read_state() == state:
            break
    status = control.current_status(state)
    calls, pending = ledger["calls"], ledger["pending"]
    active = status in control.ACTIVE
    asking = bool(pending) and "reply" not in pending
    rounds: list[Row] = []
    closing = None

    def add(words: Any, number: int, replying: bool) -> None:
        nonlocal closing
        if "final" in words:
            closing = str(words["final"])
            return
        rounds.append(
            {
                "question": str(words["question"]),
                "to": words["to"],
                "replies": [
                    _reply(who, calls.get(f"reply-{number}-{who}", {}), replying)
                    for who in words["to"]
                ],
            }
        )

    number = 0
    while (call := calls.get(f"lead-{number}", {})).get("state") == "committed":
        following = calls.get(f"lead-{number + 1}", {}).get("state") == "committed"
        # Only the latest question can still be answered.
        add(call["value"], number, active and not following)
        number += 1
    # Words already given to the run but not taken up by its worker yet.
    queued = ledger.get("message") or (pending or {}).get("reply")
    if queued:
        try:
            add(json.loads(queued), number, active)
        except (ValueError, KeyError, TypeError):
            queued = None
    finished = status in {"done", "partial"}
    turn = (
        "ended" if finished
        else "agents" if active
        else "you" if asking
        else "stuck" if queued
        else "stopped"
    )
    return {
        "run": folder.id,
        "recipe": checked.recipe,
        "goal": checked.goal,
        "status": status,
        "turn": turn,
        "reason": state.get("reason") if turn in {"stuck", "stopped"} else None,
        "request": {"id": pending["id"], "role": pending["role"]} if asking else None,
        "notice": pending.get("notice") if asking else None,
        "members": [
            {
                "id": seat.id,
                "tool": seat.tool,
                "model": seat.model,
                "effort": seat.effort,
            }
            for seat in checked.seats
            if seat.id in checked.spec.roles and seat.id != checked.lead
        ],
        "rounds": rounds,
        "closing": closing,
        "left": max(0, checked.spec.exchange.max_rounds - len(rounds)),
        "private": checked.visibility == "private",
        "decides": checked.spec.lead is not None and checked.spec.lead.authority == "decide",
        "material": [item.path for item in checked.material],
        "can_stop": status == "running" and control.alive(state.get("pid")),
        "started": state.get("started"),
    }


def markdown(data: Row) -> str:
    """The conversation as a document to keep or to hand to the next chat."""
    parts = [f"# Chat {data['run']}"]
    for entry in data["rounds"]:
        parts.append(f"## Person, to {', '.join(entry['to'])}\n\n{entry['question']}")
        for reply in entry["replies"]:
            words = reply["value"] if reply["state"] == "answered" else "_No answer._"
            parts.append(f"## {reply['who']}\n\n{words}")
    if data["closing"]:
        parts.append(f"## Conclusion by the person\n\n{data['closing']}")
    return "\n\n".join(parts) + "\n"


def keep(root: Path, run: int, text: str) -> Path:
    """Save an earlier run as a file that a new chat can read."""
    if not text.strip():
        raise ValueError(f"Run {run} has nothing to talk about yet.")
    folder = store.prepare_project_store(root).resolve() / "earlier"
    # Named by content, so a chat that reads it keeps exactly what the person saw.
    path = folder / store.sha256(text.encode("utf-8")) / f"run-{run}.md"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        store.write_text(path, text)
    return path


def about(path: str) -> int | None:
    """The earlier run that a chat was started from."""
    found = re.search(r"/earlier/[a-f0-9]{64}/run-(\d+)\.md$", path.replace("\\", "/"))
    return int(found[1]) if found else None
