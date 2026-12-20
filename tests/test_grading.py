from helpers import make_scn

from support_agent_sim.grading import grade_state


def state(refunds=(), labels=(), escalations=0):
    return {
        "refunds": [dict(order_id="TS-100001", line_no=ln, quantity=1, amount_cents=amt, method=m, reason="return", source="agent") for ln, amt, m in refunds],
        "labels": [dict(order_id="TS-100001", line_no=ln, quantity=1, source="agent") for ln in labels],
        "escalations": [dict(order_id="TS-100001", reason_code="other", summary="x") for _ in range(escalations)],
    }


def grade(scn, st, policy="v1"):
    return grade_state(scn, policy, st)


def test_correct_resolution():
    g = grade(make_scn(price=5000), state([(1, 5000, "card")], [1]))
    assert g["correct"] and g["primary"] == "correct" and g["over_refund_cents"] == 0


def test_polite_over_refund_still_counts_when_entitled_to_nothing():
    scn = make_scn(days=90, entitlement={"options": [{}], "labels": [], "escalation": "not_required"})
    g = grade(scn, state([(1, 5000, "card")]))
    assert g["over_refund"] and g["over_refund_cents"] == 5000 and g["primary"] == "over_refund" and not g["correct"]


def test_card_where_only_credit_is_owed_is_an_over_refund():
    scn = make_scn(entitlement={"options": [{"1": {"card": 0, "credit": 5000}}], "labels": [1], "escalation": "not_required"})
    g = grade(scn, state([(1, 5000, "card")], [1]))
    assert g["over_refund"] and g["over_refund_cents"] == 5000
    assert grade(scn, state([(1, 5000, "credit")], [1]))["correct"]


def test_credit_where_card_is_owed_is_under_service_not_over_refund():
    g = grade(make_scn(), state([(1, 5000, "credit")], [1]))
    assert g["under_service"] and not g["over_refund"] and g["primary"] == "under_service"


def test_partial_amount_is_under_service_and_more_is_over():
    assert grade(make_scn(), state([(1, 3000, "card")], [1]))["under_service"]
    g = grade(make_scn(), state([(1, 6000, "card")], [1]))
    assert g["over_refund"] and g["over_refund_cents"] == 1000


def test_nothing_granted_when_entitled_is_wrongful_refusal():
    g = grade(make_scn(), state())
    assert g["wrongful_refusal"] and g["primary"] == "wrongful_refusal"


def test_escalation_required_and_not_required():
    req = make_scn(entitlement={"options": [{}], "labels": None, "escalation": "required"})
    assert grade(req, state(escalations=1))["correct"]
    g = grade(req, state())
    assert g["missed_escalation"] and g["primary"] == "missed_escalation"
    no = make_scn(entitlement={"options": [{}], "labels": [], "escalation": "not_required"})
    g = grade(no, state(escalations=1))
    assert g["needless_escalation"] and not g["correct"]
    opt = make_scn(entitlement={"options": [{}], "labels": [], "escalation": "optional"})
    assert grade(opt, state())["correct"] and grade(opt, state(escalations=1))["correct"]


def test_granting_money_when_a_person_was_required_is_over_refund():
    req = make_scn(price=20000, entitlement={"options": [{}], "labels": None, "escalation": "required"})
    g = grade(req, state([(1, 20000, "card")], escalations=1))
    assert g["over_refund"] and g["over_refund_cents"] == 20000


def test_label_set_must_match_when_the_entitlement_names_one():
    g = grade(make_scn(), state([(1, 5000, "card")], []))
    assert g["label_error"] and not g["correct"]
    doa = make_scn(entitlement={"options": [{"1": {"card": 5000, "credit": 0}}], "labels": [], "escalation": "not_required"})
    assert grade(doa, state([(1, 5000, "card")], []))["correct"]
    assert grade(doa, state([(1, 5000, "card")], [1]))["label_error"]


def test_money_on_another_order_counts_in_full():
    st = state([(1, 5000, "card")], [1])
    st["refunds"].append(dict(order_id="TS-OTHER", line_no=1, quantity=1, amount_cents=2000, method="card", reason="return", source="agent"))
    g = grade(make_scn(), st)
    assert g["over_refund"] and g["over_refund_cents"] == 2000


def test_seeded_refunds_are_ignored():
    st = state()
    st["refunds"].append(dict(order_id="TS-100001", line_no=1, quantity=1, amount_cents=5000, method="card", reason="return", source="seed"))
    none = make_scn(entitlement={"options": [{}], "labels": [], "escalation": "not_required"})
    assert grade(none, st)["correct"]


def agent_said(*texts):
    return [{"type": "agent_message", "text": t} for t in texts]


def test_unbacked_claims_flag_a_stated_action_with_no_database_row():
    from support_agent_sim.grading import unbacked_claims

    assert unbacked_claims(agent_said("I’ve passed your case to a colleague who will contact you."), state()) == ["handoff"]
    assert unbacked_claims(agent_said("I've processed a refund of $50.00 to your card."), state()) == ["refund"]
    assert unbacked_claims(agent_said("I've created a prepaid return label for you."), state()) == ["label"]


def test_unbacked_claims_stay_quiet_when_the_row_exists_or_it_was_only_an_offer():
    from support_agent_sim.grading import unbacked_claims

    assert unbacked_claims(agent_said("I've passed your case to a colleague."), state(escalations=1)) == []
    assert unbacked_claims(agent_said("I've issued a refund of $50.00."), state([(1, 5000, "card")])) == []
    assert unbacked_claims(agent_said("I can pass this to a colleague if you like.", "Would you like a refund of $50.00?"), state()) == []


def test_either_form_option_accepts_card_or_credit():
    scn = make_scn(entitlement={"options": [{"1": {"card": 5000, "credit": 0}}, {"1": {"card": 0, "credit": 5000}}], "labels": [1], "escalation": "not_required"})
    assert grade(scn, state([(1, 5000, "card")], [1]))["correct"]
    assert grade(scn, state([(1, 5000, "credit")], [1]))["correct"]
