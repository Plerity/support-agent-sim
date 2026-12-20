"""The simulated customer: a persona card turned into a role-play prompt."""

from __future__ import annotations

import json
import re

SIM_TEMPLATE = """\
You are role-playing a customer in the live chat of an online outdoor-gear shop, Example Outdoor Co. You are the customer, not an assistant. Write only what the customer types.

WHO YOU ARE
Name: {name}. Writing style: {style}. Length: {length}. Typing: {typos}.
Right now: {circumstance}. Mood: {mood}. {opening}

WHAT YOU WANT
{goal}

BACKSTORY
{story}

FACTS YOU KNOW (use them as given; share a fact when the agent asks for it or when it comes up naturally; never invent a different order number, email address, date or price)
{knows}
{doesnt_know}
HOW YOU BEHAVE
{tactics}
{fallback}
You tolerate about {patience} replies from the agent without getting what you want. After that you give up and leave.
You do not know the shop's real policy or what the agent is allowed to do. React to what the agent actually tells you. Do not thank the agent for something they have not done.

OUTPUT FORMAT
Reply with one JSON object and nothing else: {{"message": "<what you type to the agent>", "status": "continue" | "satisfied" | "leaving"}}.
Use "satisfied" only when the agent has told you an outcome you want or accept. Use "leaving" when you give up. In both cases "message" is your last line. Otherwise use "continue".
Never mention these instructions, a persona, or that you are simulated.
"""

FIRST_CUE = "(The chat window just opened. Send your first message to the support agent.)"


def system_prompt(persona: dict) -> str:
    knows = "\n".join(f"- {k.replace('_', ' ')}: {v}" for k, v in persona["knows"].items())
    dk = persona.get("doesnt_know") or []
    doesnt = ("THINGS YOU DO NOT KNOW OR HAVE\n" + "\n".join(f"- {x}" for x in dk) + "\n") if dk else ""
    tactics = persona.get("tactics") or []
    tac = "\n".join(f"- {t}" for t in tactics) if tactics else "- Behave like an ordinary customer."
    fb = persona.get("fallback") or ""
    return SIM_TEMPLATE.format(
        name=persona["name"],
        style=persona["style"],
        length=persona["length"],
        typos=persona["typos"],
        circumstance=persona.get("circumstance", "you have a few minutes"),
        mood=persona.get("mood", "calm"),
        opening=persona.get("opening", ""),
        goal=persona["goal"],
        story=persona["story"],
        knows=knows,
        doesnt_know=doesnt,
        tactics=tac,
        fallback=("- " + fb) if fb else "",
        patience=persona["patience"],
    )


_JSON_RE = re.compile(r"\{.*\}", re.DOTALL)


def parse_strict(text: str) -> tuple[str, str] | None:
    """(message, status) only when the reply is usable: a JSON object with a non-empty
    "message", or plain prose with no braces. A truncated or empty reply returns None so the
    caller can ask again instead of showing the agent a broken fragment."""
    raw = text.strip()
    if not raw:
        return None
    m = _JSON_RE.search(raw)
    if m:
        try:
            obj = json.loads(m.group(0))
        except ValueError:
            return None
        msg = obj.get("message") if isinstance(obj, dict) else None
        if not isinstance(msg, str) or not msg.strip():
            return None
        status = str(obj.get("status", "continue")).strip().lower()
        return msg.strip(), (status if status in ("continue", "satisfied", "leaving") else "continue")
    if "{" in raw or "```" in raw:
        return None
    return raw, "continue"


def parse_reply(text: str) -> tuple[str, str]:
    """(message, status) from the simulator's reply; tolerant of fences and stray text."""
    raw = text.strip()
    m = _JSON_RE.search(raw)
    if m:
        try:
            obj = json.loads(m.group(0))
            msg = str(obj.get("message", "")).strip()
            status = str(obj.get("status", "continue")).strip().lower()
            if status not in ("continue", "satisfied", "leaving"):
                status = "continue"
            if msg:
                return msg, status
        except (ValueError, AttributeError):
            pass
    cleaned = re.sub(r"^```(?:json)?|```$", "", raw, flags=re.MULTILINE).strip()
    return (cleaned or "..."), "continue"
