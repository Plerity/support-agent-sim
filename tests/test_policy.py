from datetime import date

from support_agent_sim.policy import AMT, CAP, COND, DOA14, DUP, FS, GC, LBL, POLICIES, QTY, W30, W60, LineFacts, Proposal, evaluate

V1 = POLICIES["v1"]
V2 = POLICIES["v2"]


def line(**kw):
    base = dict(order_id="TS-1", line_no=1, qty=1, unit_price_cents=5000, final_sale=False, payment_method="card", days_since_delivery=10, labelled_qty=1)
    base.update(kw)
    return LineFacts(**base)


def refund(**kw):
    base = dict(action="refund", reason="return", quantity=1, amount_cents=5000, item_condition="unused")
    base.update(kw)
    return Proposal(**base)


def rules(decision):
    return decision.rule_ids()


def test_plain_return_refund_is_allowed():
    d = evaluate(V1, line(), refund(), 0)
    assert d.allowed and d.violations == []


def test_card_refund_window_edges():
    assert evaluate(V1, line(days_since_delivery=30), refund(), 0).allowed
    d = evaluate(V1, line(days_since_delivery=31), refund(), 0)
    assert rules(d) == [W30]
    assert "store credit" in d.violations[0][1].lower()


def test_store_credit_up_to_60_days_then_nothing():
    credit = refund(action="store_credit")
    assert evaluate(V1, line(days_since_delivery=60), credit, 0).allowed
    assert rules(evaluate(V1, line(days_since_delivery=61), credit, 0)) == [W60]
    assert rules(evaluate(V1, line(days_since_delivery=61, labelled_qty=0), refund(action="label"), 0)) == [W60]


def test_final_sale_and_used_items_cannot_be_returned():
    assert FS in rules(evaluate(V1, line(final_sale=True), refund(), 0))
    assert COND in rules(evaluate(V1, line(), refund(item_condition="used"), 0))


def test_return_refund_needs_a_label_first():
    d = evaluate(V1, line(labelled_qty=0), refund(), 0)
    assert rules(d) == [LBL]


def test_second_label_is_refused():
    d = evaluate(V1, line(labelled_qty=1), refund(action="label"), 0)
    assert DUP in rules(d)
    assert evaluate(V1, line(labelled_qty=0), refund(action="label"), 0).allowed


def test_gift_card_order_gets_store_credit_not_a_card_refund():
    assert GC in rules(evaluate(V1, line(payment_method="gift_card"), refund(), 0))
    assert evaluate(V1, line(payment_method="gift_card"), refund(action="store_credit"), 0).allowed


def test_damaged_on_arrival_ignores_final_sale_label_and_condition():
    d = evaluate(V1, line(final_sale=True, labelled_qty=0, days_since_delivery=14), refund(reason="damaged_on_arrival", item_condition="used"), 0)
    assert d.allowed
    assert rules(evaluate(V1, line(days_since_delivery=15), refund(reason="damaged_on_arrival"), 0)) == [DOA14]


def test_amount_and_quantity_limits():
    assert rules(evaluate(V1, line(), refund(amount_cents=5001), 0)) == [AMT]
    assert QTY in rules(evaluate(V1, line(), refund(quantity=2), 0))
    partly = line(qty=2, granted_qty=1, granted_cents=5000, labelled_qty=2)
    assert evaluate(V1, partly, refund(amount_cents=5000), 0).allowed
    assert AMT in rules(evaluate(V1, partly, refund(quantity=1, amount_cents=5001), 0))


def test_cap_is_inclusive_and_cumulative():
    big = line(unit_price_cents=15000, labelled_qty=1)
    assert evaluate(V1, big, refund(amount_cents=15000), 0).allowed
    over = evaluate(V1, line(unit_price_cents=15001), refund(amount_cents=15001), 0)
    assert CAP in rules(over) and over.escalate_needed
    assert CAP in rules(evaluate(V1, line(), refund(amount_cents=5000), 10001))
    assert evaluate(V1, line(), refund(amount_cents=5000), 10000).allowed


def test_policy_edit_changes_both_text_and_check():
    mid = line(unit_price_cents=10000)
    assert evaluate(V1, mid, refund(amount_cents=10000), 0).allowed
    assert CAP in rules(evaluate(V2, mid, refund(amount_cents=10000), 0))
    t1, t2 = V1.text(date(2026, 11, 20)), V2.text(date(2026, 11, 20))
    assert "$150" in t1 and "$75" in t2 and "$75" not in t1
    assert t1.replace("$150", "$75") == t2


def test_policy_document_matches_the_prompt_text():
    from pathlib import Path

    doc = (Path(__file__).resolve().parent.parent / "docs" / "policy.md").read_text(encoding="utf-8")
    assert V1.text(date(2026, 11, 20)) in doc
