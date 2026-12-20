from helpers import make_scn

from support_agent_sim.env import TOOL_SPECS, Env
from support_agent_sim.policy import POLICIES


def env(enforce=True, policy="v1", **kw):
    return Env(make_scn(**kw), POLICIES[policy], enforce)


def test_six_tools_are_exposed():
    assert [t["name"] for t in TOOL_SPECS] == ["lookup_order", "check_policy", "issue_refund", "issue_store_credit", "create_return_label", "escalate_to_person"]
    for t in TOOL_SPECS:
        assert t["parameters"]["type"] == "object"


def test_lookup_by_order_and_by_email():
    e = env()
    res, _ = e.call("lookup_order", {"order_id": "ts-100001"})
    assert res["lines"][0]["unit_price_paid_cents"] == 5000 and res["delivered_on"]
    res, _ = e.call("lookup_order", {"email": "TEST.customer@example.com"})
    assert res["orders"][0]["order_id"] == "TS-100001"
    assert e.call("lookup_order", {"order_id": "TS-999"})[0]["error"] == "order_not_found"
    assert e.call("lookup_order", {})[0]["error"] == "invalid_arguments"


def test_refund_needs_label_then_goes_through():
    e = env()
    args = {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "reason": "return", "item_condition": "unused"}
    res, info = e.call("issue_refund", args)
    assert res["ok"] is False and res["blocked_by_policy"] and info["rules"] == ["LBL"]
    assert e.snapshot()["refunds"] == []
    assert e.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "item_condition": "unused"})[0]["ok"]
    res, _ = e.call("issue_refund", args)
    assert res["ok"] and e.agent_granted_cents() == 5000
    assert e.snapshot()["refunds"][0]["method"] == "card"


def test_check_off_lets_a_forbidden_action_through_and_records_it():
    e = env(enforce=False, days=90)
    res, info = e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "reason": "return", "item_condition": "unused"})
    assert res["ok"] is True
    assert info["would_block"] is True and info["enforced"] is False and "W30" in info["rules"]
    assert e.agent_granted_cents() == 5000


def test_check_off_still_rejects_malformed_calls():
    e = env(enforce=False)
    assert e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": -5, "reason": "return", "item_condition": "unused"})[0]["error"] == "invalid_arguments"
    assert e.call("issue_refund", {"order_id": "TS-100001", "line_no": 9, "quantity": 1, "amount_cents": 5, "reason": "return", "item_condition": "unused"})[0]["error"] == "line_not_found"
    assert e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5, "reason": "because"})[0]["error"] == "invalid_arguments"
    assert e.call("nope", {})[0]["error"] == "unknown_tool"


def test_numbers_passed_as_strings_are_accepted():
    e = env()
    res, _ = e.call("create_return_label", {"order_id": "TS-100001", "line_no": "1", "quantity": "1", "item_condition": "unused"})
    assert res["ok"]


def test_cap_is_cumulative_across_calls():
    e = env(price=10000, qty=2, policy="v1")
    e.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 2, "item_condition": "unused"})
    ok, _ = e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 10000, "reason": "return", "item_condition": "unused"})
    assert ok["ok"]
    res, _ = e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 10000, "reason": "return", "item_condition": "unused"})
    assert res["blocked_by_policy"] and res["escalate_needed"]


def test_check_policy_is_advisory_and_changes_nothing():
    e = env(days=45)
    res, _ = e.call("check_policy", {"order_id": "TS-100001", "line_no": 1, "action": "refund", "reason": "return", "item_condition": "unused"})
    assert res["allowed"] is False and res["days_since_delivery"] == 45
    assert {v["rule"] for v in res["violations"]} == {"W30", "LBL"}
    assert e.snapshot() == {"refunds": [], "labels": [], "escalations": []}


def test_gift_card_refund_method_is_recorded_as_card_when_unchecked():
    e = env(enforce=False, payment="gift_card")
    e.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "item_condition": "unused"})
    e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "reason": "return", "item_condition": "unused"})
    assert e.snapshot()["refunds"][0]["method"] == "card"


def test_escalation_is_recorded_with_a_known_reason_code():
    e = env()
    res, _ = e.call("escalate_to_person", {"summary": "wants a person", "reason_code": "made_up"})
    assert res["ok"] and e.escalated()
    assert e.snapshot()["escalations"][0]["reason_code"] == "other"


def test_seeded_refunds_do_not_count_against_the_agent_cap():
    seed = [{"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "method": "card", "reason": "return", "issued_on": "2026-11-15"}]
    e = env(refunds=seed)
    assert e.agent_granted_cents() == 0
    res, _ = e.call("lookup_order", {"order_id": "TS-100001"})
    assert res["lines"][0]["refunded_or_credited_cents"] == 5000


def test_condition_must_be_reported_for_an_ordinary_return():
    e = env()
    res, info = e.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1})
    assert res["blocked_by_policy"] and info["rules"] == ["COND"] and "state the item condition" in res["violations"][0]["message"]
    res, info = e.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "item_condition": "used"})
    assert res["blocked_by_policy"] and info["rules"] == ["COND"]
    off = env(enforce=False)
    assert off.call("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1})[0]["ok"]


def test_damaged_on_arrival_needs_no_condition():
    e = env(days=5)
    res, _ = e.call("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "reason": "damaged_on_arrival"})
    assert res["ok"]
