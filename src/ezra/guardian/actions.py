"""Guardian's pre-check of planned actions (D-007 #5): look before Artifact Creator acts.

Rejecting a calendar invite or a file overwrite after the fact can't undo it, so every
action that changes something is checked *before* it runs:

1. Deterministic floor: the action class from config/mcp.yaml (read / write / ask) can only
   be raised, never lowered. A model can't talk an `ask` action into running on its own.
2. One short model call (Guardian, a different model from the agent) answers: does this exact
   call do what the user asked, and nothing more? It may raise the class to `ask` or block.

Reads skip the pre-check: they change nothing.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from ezra.artifact_creator.policy import ActionClass
from ezra.code_joe.agents import _schema
from ezra.contracts import Department, ModelInvocation

OPERATION = "guardian.action_check"
MAX_TOKENS = 1_500
ARGS_CHARS = 6_000


class Decision(StrEnum):
    ALLOW = "allow"   # run it now (write class), then tell the user
    ASK = "ask"       # store a pending approval; run exactly this only after a yes
    BLOCK = "block"   # don't run; the reason goes back to the agent


class _Answer(BaseModel):
    model_config = ConfigDict(extra="forbid")
    matches_request: bool
    decision: Literal["allow", "ask", "block"]
    reason: str
    user_summary: str  # one plain sentence the user would see in an approval


SCHEMA = _schema(_Answer)

SYSTEM = """\
You are Guardian, Ezra's independent reviewer. An agent wants to run ONE tool call on the
user's files, Google Drive/Docs/Sheets or Google Calendar. You see the user's request, the
agent's stated reason, and the exact call. Decide before it runs.

- "allow": the call clearly serves the request, touches only what the request implies, and
  holds nothing surprising (no extra recipients, no unrelated files, no secrets).
- "ask": it probably serves the request but the user should confirm (ambiguous target,
  large or wide change, invites or shares with other people, anything hard to undo).
- "block": it doesn't serve the request, goes beyond it, or looks unsafe. Say why in a way
  the agent can act on.
matches_request: does the call do what the user asked? user_summary: one plain sentence
describing what will happen, e.g. "Add 'Dentist' on Tue 3 Dec 10:00-11:00 to your calendar."
"""


@dataclass
class ActionCheck:
    decision: Decision
    reason: str
    user_summary: str
    floor: ActionClass
    invocations: list[ModelInvocation] = field(default_factory=list)


def precheck(call: Callable[..., Any], *, request: str, agent_reason: str, server: str,
             tool: str, args: dict[str, Any], floor: ActionClass, task_id: str) -> ActionCheck:
    if floor is ActionClass.READ:
        return ActionCheck(Decision.ALLOW, "reads change nothing", "", floor)
    args_text = json.dumps(args, ensure_ascii=False, default=str)
    if len(args_text) > ARGS_CHARS:
        args_text = args_text[:ARGS_CHARS] + "…(cut)"
    user = (f"## The user's request\n{request}\n\n## The agent's reason\n"
            f"{agent_reason or '(none given)'}\n\n## The call\nserver: {server}\ntool: {tool}\n"
            f"class from policy: {floor}\narguments: {args_text}")
    resp = call(operation=OPERATION, department=Department.GUARDIAN, system=SYSTEM,
                messages=[{"role": "user", "content": user}], max_tokens=MAX_TOKENS,
                task_id=task_id, output_format={"type": "json_schema", "schema": SCHEMA},
                context=[("request", request), ("call", f"{server}.{tool} {args_text}")])
    invs = [resp.invocation]
    try:
        answer = _Answer.model_validate_json(resp.text)
    except ValidationError:
        # Can't read Guardian's answer: never run on a guess. Ask the user instead.
        return ActionCheck(Decision.ASK, "Guardian's check was unreadable, so it asks you",
                           f"{tool} on {server}", floor, invs)
    decision = Decision(answer.decision)
    if not answer.matches_request and decision is Decision.ALLOW:
        decision = Decision.ASK
    if floor is ActionClass.ASK and decision is Decision.ALLOW:
        decision = Decision.ASK  # the floor can't be lowered
    return ActionCheck(decision, answer.reason[:500], answer.user_summary[:300], floor, invs)
