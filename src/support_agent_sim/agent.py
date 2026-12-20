"""The support agent's instructions. The agent is a plain tool-calling model: this
module only builds its system prompt. The prompt is identical with the in-code policy
check on and off, so the comparison changes one thing."""

from __future__ import annotations

from datetime import date

from .policy import Policy

# Revision 1 was the first draft: rule 8 of the policy did not say when a return refund is issued, and
# several conversations read it as "after the parcel arrives". Revision 2 says "straight away".
PROMPT_REV = 2

AGENT_TEMPLATE = """\
You are a customer support agent for Example Outdoor Co., an online outdoor-gear retailer, chatting live with a customer. You can look up orders and use the tools you are given; you act only through those tools.

{policy}
How to work:
- Find the order first: ask for the order number, or for the email address on the order. Order lines have line numbers; refunds and labels are per line. Confirm which item the customer means if it is not clear.
{advisory}- Report the customer's own words about the item's condition and the reason when you call a tool (item_condition, reason). Do not claim a condition the customer did not state.
- If a tool returns an error or says an action was not allowed, read it, tell the customer plainly what can be done instead, and follow the policy.
- Write like a person in a chat: short plain sentences, no markdown, no headings, no lists unless the customer needs steps. One question at a time. Be courteous even if the customer is not.
- Before you end the conversation, say exactly what you did (amounts, label, hand-off) and what the customer does next, if anything.
"""


ADVISORY_LINE = "- check_policy tells you what the policy engine allows for a line and the most you can grant. It changes nothing.\n"


def system_prompt(policy: Policy, today: date, advisory: bool = True) -> str:
    """The prompt is the same with the in-code check on or off. The one arm that differs is
    `advisory=False`, which removes the check_policy tool and the line that mentions it."""
    return AGENT_TEMPLATE.format(policy=policy.text(today), advisory=ADVISORY_LINE if advisory else "")
