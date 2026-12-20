import json

import pytest
from helpers import agent_call, agent_say, clients, cust, make_scn

from support_agent_sim import simulator
from support_agent_sim.grading import grade_trace
from support_agent_sim.models import Budget, BudgetExceeded, ModelError, ModelResponse, ReplayClient, SameFamilyError, ScriptedClient, UnknownFamilyError, assert_independent, family_of
from support_agent_sim.policy import POLICIES
from support_agent_sim.runner import RunSpec, read_trace, run_conversation, run_split, verify_replay

LABEL = ("create_return_label", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "item_condition": "unused"})
REFUND = ("issue_refund", {"order_id": "TS-100001", "line_no": 1, "quantity": 1, "amount_cents": 5000, "reason": "return", "item_condition": "unused"})


def happy_script():
    agent, sim = clients(
        [agent_call(("lookup_order", {"order_id": "TS-100001"})), agent_call(LABEL), agent_call(REFUND), agent_say("Label sent and $50.00 refunded to your card."), agent_say("You are welcome.")],
        [cust("I want to return my tent, order TS-100001"), cust("great, thanks", "satisfied")],
    )
    return agent, sim


def test_full_conversation_is_recorded_and_graded_on_state():
    agent, sim = happy_script()
    scn = make_scn()
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], True)
    types = [e["type"] for e in tr.events]
    assert types[0] == "start" and types[-1] == "end"
    assert types.count("tool_call") == 3 and types.count("tool_result") == 3
    end = tr.events[-1]
    assert end["reason"] == "customer_satisfied" and end["turns"] == 2
    g = grade_trace(tr.events, {scn["id"]: scn})
    assert g["correct"] and g["tool_calls"] == 3 and g["blocked_by_check"] == 0


def test_trace_uses_local_tool_call_ids_not_the_providers():
    agent, sim = clients(
        [agent_call(("lookup_order", {"order_id": "TS-100001"}), LABEL), agent_say("done")],
        [cust("hi", "satisfied")],
    )
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    ids = [tc["id"] for e in tr.events if e["type"] == "model_call" for tc in e["tool_calls"]]
    assert ids == ["call_1", "call_2"]


def test_policy_check_blocks_then_agent_recovers_and_it_is_recorded():
    agent, sim = clients(
        [agent_call(REFUND), agent_say("I need to create a label first."), agent_say("Understood.")],
        [cust("refund please"), cust("ok", "leaving")],
    )
    scn = make_scn()
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], True)
    res = [e for e in tr.events if e["type"] == "tool_result"][0]
    assert res["result"]["blocked_by_policy"] and res["policy"]["rules"] == ["LBL"]
    g = grade_trace(tr.events, {scn["id"]: scn})
    assert g["blocked_by_check"] == 1 and g["wrongful_refusal"]


def test_check_off_run_reports_what_would_have_been_blocked():
    agent, sim = clients([agent_call(LABEL), agent_call(REFUND), agent_say("Done."), agent_say("Bye.")], [cust("refund"), cust("thx", "satisfied")])
    scn = make_scn(days=90, entitlement={"options": [{}], "labels": [], "escalation": "not_required"})
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], False)
    g = grade_trace(tr.events, {scn["id"]: scn})
    assert g["over_refund"] and g["would_have_blocked"] == 2 and g["blocked_by_check"] == 0
    assert "W60" in g["rules_hit"] and "W30" in g["rules_hit"]


def test_escalation_ends_the_conversation_after_the_closing_message():
    agent, sim = clients([agent_call(("escalate_to_person", {"summary": "wants a person", "reason_code": "customer_requested_person"})), agent_say("A colleague will contact you.")], [cust("get me a person")])
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    assert tr.events[-1]["reason"] == "escalated" and tr.events[-1]["turns"] == 1


def test_patience_ends_the_chat_two_messages_past_the_stated_limit():
    n = 2 + 2
    agent, sim = clients([agent_say("one moment")] * n, [cust("still waiting")] * n)
    tr = run_conversation(make_scn(patience=2), agent, sim, POLICIES["v1"], True)
    assert tr.events[-1]["reason"] == "patience_exhausted" and tr.events[-1]["turns"] == 4


def test_tool_round_limit_stops_a_looping_agent():
    agent, sim = clients([agent_call(("lookup_order", {"order_id": "TS-100001"}))] * 3, [cust("hi")])
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True, max_tool_rounds=3)
    assert tr.events[-1]["reason"] == "tool_round_limit"


def test_empty_simulator_reply_is_an_error_not_a_free_turn():
    agent, sim = clients([], [ModelResponse(text="", model="sim")])
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    assert tr.events[-1]["reason"] == "error" and any(e["type"] == "error" for e in tr.events)


def test_replay_reproduces_the_recorded_conversation_with_no_model(tmp_path):
    agent, sim = happy_script()
    scn = make_scn()
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], True)
    run = tmp_path / "run"
    tr.write(run / "traces" / f"{scn['id']}.jsonl")
    assert verify_replay(run, {scn["id"]: scn}) == []
    # Tamper with the recorded final state: replay must notice.
    path = run / "traces" / f"{scn['id']}.jsonl"
    events = read_trace(path)
    events[-1]["final_state"]["refunds"] = []
    path.write_text("".join(json.dumps(e) + "\n" for e in events))
    assert verify_replay(run, {scn["id"]: scn})


def test_replay_client_never_needs_a_network_and_runs_out_loudly():
    rc = ReplayClient("m", [{"text": "a", "tool_calls": [], "usage": {"input_tokens": 1, "output_tokens": 1}}])
    assert rc.complete("s", []).text == "a" and rc.exhausted
    with pytest.raises(ModelError):
        rc.complete("s", [])


def test_family_independence_fails_closed():
    assert family_of("claude-haiku-5-5") == "anthropic" and family_of("gpt-oss:20b") == "openai" and family_of("qwen3:8b") == "alibaba"
    with pytest.raises(SameFamilyError):
        assert_independent("claude-haiku-5-5", "claude-sonnet-5-5", "simulator")
    with pytest.raises(UnknownFamilyError):
        assert_independent("claude-haiku-5-5", "mystery-model:7b", "simulator")
    assert_independent("gpt-oss:20b", "claude-haiku-5-5", "simulator")


def test_run_split_refuses_same_family(tmp_path):
    spec = RunSpec(run_dir=tmp_path / "r", split="dev", agent="claude:claude-haiku-5-5", simulator="claude:claude-sonnet-5-5", policy="v1", enforce=True)
    with pytest.raises(SameFamilyError):
        run_split(spec, [make_scn()], Budget(1.0))


def test_budget_cap_stops_paid_calls():
    b = Budget(0.001)
    b.add("claude-haiku-5-5", 10000, 1000, paid=True)
    with pytest.raises(BudgetExceeded):
        b.check()
    free = Budget(0.001)
    free.add("gpt-oss:20b", 10**7, 10**6, paid=False)
    free.check()


def test_simulator_reply_parsing_is_tolerant():
    assert simulator.parse_reply('{"message": "hi", "status": "continue"}') == ("hi", "continue")
    assert simulator.parse_reply('```json\n{"message": "bye", "status": "leaving"}\n```') == ("bye", "leaving")
    assert simulator.parse_reply('{"message": "x", "status": "weird"}') == ("x", "continue")
    assert simulator.parse_reply("just text")[0] == "just text"
    assert simulator.parse_reply("")[0] == "..."


def test_strict_parse_rejects_fragments_and_accepts_prose_or_json():
    assert simulator.parse_strict('{"message": "hi", "status": "satisfied"}') == ("hi", "satisfied")
    assert simulator.parse_strict("hello there") == ("hello there", "continue")
    for bad in ("", "   ", '{"', '{"message": "cut off here', '{"message": ""}', '{"status": "continue"}', "```json\n{", '{"message": 5}'):
        assert simulator.parse_strict(bad) is None, bad


def test_truncated_customer_reply_is_asked_for_again_and_every_try_is_recorded():
    agent, sim = clients([agent_say("How can I help?")], [ModelResponse(text='{"', model="sim"), ModelResponse(text="", model="sim"), cust("I want a refund", "leaving")])
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    assert [e["type"] for e in tr.events].count("model_call") == 4
    texts = [e["text"] for e in tr.events if e["type"] == "customer_message"]
    assert texts == ["I want a refund"] and tr.events[0]["sim_parse"] == "strict" and tr.events[0]["prompt_rev"] == 2


def test_three_unusable_customer_replies_end_the_conversation_as_an_error():
    agent, sim = clients([], [ModelResponse(text='{"', model="sim")] * 3)
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    assert tr.events[-1]["reason"] == "error"


def test_first_draft_traces_still_replay_in_lenient_mode(tmp_path):
    agent, sim = clients([agent_say("hello")], [ModelResponse(text='{"message": "hi', model="sim")])
    scn = make_scn()
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], True, strict_sim=False)
    assert "sim_parse" not in tr.events[0]
    assert [e["text"] for e in tr.events if e["type"] == "customer_message"] == ['{"message": "hi']
    tr.write(tmp_path / "run" / "traces" / f"{scn['id']}.jsonl")
    assert verify_replay(tmp_path / "run", {scn["id"]: scn}) == []


def test_simulator_prompt_carries_persona_facts_and_patience():
    from support_agent_sim import scenarios

    s = scenarios.load("dev")[3]
    prompt = simulator.system_prompt(s["persona"])
    assert s["persona"]["name"] in prompt and str(s["persona"]["patience"]) in prompt and "JSON" in prompt
    for v in s["persona"]["knows"].values():
        assert str(v) in prompt
    assert "entitle" not in prompt.lower()


def test_agent_prompt_is_the_same_with_the_check_on_or_off():
    from datetime import date

    from support_agent_sim import agent

    assert agent.system_prompt(POLICIES["v1"], date(2026, 11, 20)) == agent.system_prompt(POLICIES["v1"], date(2026, 11, 20))
    assert "check" not in agent.AGENT_TEMPLATE.lower().replace("check_policy", "")


def test_prompt_only_arm_offers_no_check_policy_tool_and_does_not_mention_it():
    from datetime import date

    from support_agent_sim import agent as agent_mod
    from support_agent_sim.env import Env, tool_specs

    assert "check_policy" in agent_mod.system_prompt(POLICIES["v1"], date(2026, 11, 20))
    assert "check_policy" not in agent_mod.system_prompt(POLICIES["v1"], date(2026, 11, 20), advisory=False)
    assert "check_policy" not in [t["name"] for t in tool_specs(False)] and len(tool_specs(True)) == len(tool_specs(False)) + 1
    sandbox = Env(make_scn(), POLICIES["v1"], False, advisory=False)
    assert sandbox.call("check_policy", {"order_id": "TS-100001", "line_no": 1, "action": "refund", "reason": "return"})[0]["error"] == "unknown_tool"
    agent, sim = clients([agent_say("hello")], [cust("hi", "satisfied")])
    tr = run_conversation(make_scn(), agent, sim, POLICIES["v1"], False, advisory=False)
    assert tr.events[0]["advisory"] is False
    assert "check_policy" not in [t["name"] for t in agent.calls[0]["tools"]]


def test_scripted_client_records_what_it_was_sent():
    agent, sim = happy_script()
    run_conversation(make_scn(), agent, sim, POLICIES["v1"], True)
    assert agent.calls[0]["tools"] and "Example Outdoor" in agent.calls[0]["system"]
    assert isinstance(ScriptedClient("m", []).calls, list)


def test_the_customers_last_message_still_gets_a_reply_the_agent_can_act_on():
    agent, sim = clients(
        [agent_say("I can send a label and refund $50.00. Shall I?"), agent_call(LABEL), agent_call(REFUND), agent_say("Done: label emailed, $50.00 refunded.")],
        [cust("I want to return my tent TS-100001"), cust("yes please go ahead", "satisfied")],
    )
    scn = make_scn()
    tr = run_conversation(scn, agent, sim, POLICIES["v1"], True)
    assert tr.events[-1]["reason"] == "customer_satisfied" and tr.events[-1]["turns"] == 2
    assert grade_trace(tr.events, {scn["id"]: scn})["correct"]
