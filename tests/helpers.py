"""Small made-up scenarios and scripted conversations for the tests."""

from datetime import date, timedelta
import json

from support_agent_sim.models import ModelResponse, ScriptedClient, ToolCall

TODAY = date(2026, 11, 20)


def make_scn(*, days=10, price=5000, final_sale=False, payment="card", qty=1, entitlement=None, patience=5, labels=None, refunds=None, sid="t-001", stype="straightforward"):
    delivered = (TODAY - timedelta(days=days)).isoformat()
    ent = entitlement or {"options": [{"1": {"card": price * qty, "credit": 0}}], "labels": [1], "escalation": "not_required"}
    return {
        "id": sid,
        "split": "dev",
        "type": stype,
        "variant": "test",
        "today": TODAY.isoformat(),
        "customer": {"name": "Test Customer", "email": "test.customer@example.com"},
        "target_order_id": "TS-100001",
        "db": {
            "orders": [{"order_id": "TS-100001", "customer_email": "test.customer@example.com", "customer_name": "Test Customer", "placed_on": delivered, "delivered_on": delivered, "payment_method": payment}],
            "lines": [{"order_id": "TS-100001", "line_no": 1, "sku": "TS-X1", "name": "Test Tent", "qty": qty, "unit_price_cents": price, "list_price_cents": price, "final_sale": final_sale}],
            "refunds": refunds or [],
            "labels": labels or [],
        },
        "intents": [],
        "needs_person": False,
        "escalation_optional": False,
        "persona": {"name": "Test Customer", "style": "terse", "length": "one short sentence", "typos": "no typos", "patience": patience, "goal": "Return the tent.", "story": "Plans changed.", "knows": {"name": "Test Customer"}, "doesnt_know": [], "tactics": [], "fallback": "", "opening": ""},
        "entitlement": {"v1": ent, "v2": ent},
    }


def cust(text, status="continue"):
    return ModelResponse(text=json.dumps({"message": text, "status": status}), model="sim-model")


def agent_say(text):
    return ModelResponse(text=text, model="agent-model")


def agent_call(*calls, text=""):
    return ModelResponse(text=text, tool_calls=[ToolCall(f"c{i}", name, args) for i, (name, args) in enumerate(calls)], model="agent-model")


def clients(agent_script, sim_script):
    return ScriptedClient("claude-test-agent", agent_script), ScriptedClient("gpt-test-sim", sim_script)
