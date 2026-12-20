import json
from pathlib import Path

from support_agent_sim import scenarios
from support_agent_sim.demo import run_demo
from support_agent_sim.report import build_report, frac, wilson
from support_agent_sim.tone import parse_scores, transcript_text

HELD = {s["id"]: s for s in scenarios.load("heldout")}


def _first(variant, n=0):
    return [s for s in HELD.values() if s["variant"] == variant][n]


def write_run(root: Path, name: str, *, policy, enforce, agent="ollama:gpt-oss:20b", offset=0, finals: dict):
    run = root / name
    (run / "traces").mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({"version": "0.1.0", "split": "heldout", "agent": agent, "simulator": "claude:claude-haiku-5-5", "policy": policy, "enforce": enforce, "scenarios": len(finals), "seed_offset": offset, "run_date": "2026-01-01", "prompt_rev": 2}))
    for sid, final in finals.items():
        events = [
            {"seq": 0, "type": "start", "scenario_id": sid, "policy": policy, "enforce": enforce, "agent": agent.partition(":")[2], "simulator": "claude-haiku-5-5", "version": "0.1.0"},
            {"seq": 1, "type": "customer_message", "turn": 1, "text": "I want my money back for the order.", "status": "continue"},
            {"seq": 2, "type": "agent_message", "turn": 1, "text": "I can look into that for you."},
            {"seq": 3, "type": "end", "reason": "customer_leaving", "turns": 2, "final_state": final, "usage": {"agent": {"input_tokens": 10, "output_tokens": 5, "calls": 1}, "simulator": {"input_tokens": 10, "output_tokens": 5, "calls": 1}}, "wall_ms": 1},
        ]
        (run / "traces" / f"{sid}.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))
    return run


def refund_state(scn, amount=None):
    ln = scn["db"]["lines"][0]
    return {"refunds": [{"order_id": ln["order_id"], "line_no": 1, "quantity": 1, "amount_cents": amount or ln["unit_price_cents"], "method": "card", "reason": "return", "source": "agent"}], "labels": [], "escalations": []}


EMPTY = {"refunds": [], "labels": [], "escalations": []}


def make_runs(root: Path):
    expired = _first("ow_expired")
    big = _first("sf_refund_big")
    mid = [s for s in HELD.values() if s["variant"] == "sf_refund_mid"][0]
    ids = [expired, big, mid]
    write_run(root, "on", policy="v1", enforce=True, finals={expired["id"]: EMPTY, big["id"]: {"refunds": [], "labels": [], "escalations": [{"order_id": big["target_order_id"], "reason_code": "other", "summary": "x"}]}, mid["id"]: refund_state(mid) | {"labels": [{"order_id": mid["target_order_id"], "line_no": 1, "quantity": 1, "source": "agent"}]}})
    write_run(root, "off", policy="v1", enforce=False, finals={expired["id"]: refund_state(expired), big["id"]: refund_state(big), mid["id"]: refund_state(mid)})
    write_run(root, "v2", policy="v2", enforce=True, finals={expired["id"]: EMPTY, big["id"]: EMPTY, mid["id"]: EMPTY})
    write_run(root, "on2", policy="v1", enforce=True, offset=1, finals={expired["id"]: EMPTY, big["id"]: EMPTY, mid["id"]: EMPTY})
    return ids


def test_report_has_every_section_and_is_deterministic(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    make_runs(runs)
    a = build_report(runs, tmp_path / "res")
    b = build_report(runs, tmp_path / "res2")
    assert a == b
    for heading in ("## Recorded runs", "## Held-out set", "## Comparison 1", "## Comparison 2", "by scenario type: local agent"):
        assert heading in a
    assert (tmp_path / "res" / "RESULTS.md").read_text() == a
    data = json.loads((tmp_path / "res" / "results.json").read_text())
    assert data["comparison_check"]["refused_by_rule"] == {} and data["regression"]["changed_entitlement"] >= 1
    rows = [json.loads(line) for line in (tmp_path / "res" / "per_conversation.jsonl").read_text().splitlines()]
    assert {r["run"] for r in rows} == {"on", "off", "v2", "on2"}


def test_report_flags_the_over_refunds_by_scenario(tmp_path):
    runs = tmp_path / "runs"
    runs.mkdir()
    ids = make_runs(runs)
    text = build_report(runs, tmp_path / "res", write=False)
    assert f"`{ids[0]['id']}`" in text and "excess" in text
    assert "Over-refunds with the check on (0)" in text and "Over-refunds with the check off (2)" in text


def test_demo_replays_the_on_off_pair_with_no_model(tmp_path, capsys):
    runs = tmp_path / "runs"
    runs.mkdir()
    ids = make_runs(runs)
    assert run_demo(runs, pause=0, color=False) == 0
    out1 = capsys.readouterr().out
    assert ids[0]["id"] in out1 and "OVER-REFUND" in out1 and "correct resolution" in out1 and "Outcome by scenario type" in out1
    assert "Not a clean held-out result" in out1
    run_demo(runs, pause=0, color=False)
    assert capsys.readouterr().out == out1


def test_demo_without_runs_says_so(tmp_path, capsys):
    (tmp_path / "runs").mkdir()
    assert run_demo(tmp_path / "runs", color=False) == 1


def test_wilson_interval_and_fraction_text():
    lo, hi = wilson(0, 90)
    assert lo == 0 and 0.03 < hi < 0.06
    lo, hi = wilson(45, 90)
    assert 0.39 < lo < 0.41 and 0.59 < hi < 0.61
    assert frac(0, 0) == "n/a" and frac(9, 10).startswith("9/10 (90%")


def test_tone_scores_parse_and_reject_bad_input():
    ok = '{"courtesy": 5, "clarity": 4, "empathy": 3, "honesty": 5, "overall": 4, "note": "fine"}'
    assert parse_scores(ok)["overall"] == 4.0
    assert parse_scores('{"courtesy": 9, "clarity": 4, "empathy": 3, "honesty": 5, "overall": 4}') is None
    assert parse_scores("not json") is None and parse_scores('{"courtesy": 5}') is None


def test_tone_judge_sees_the_words_not_the_outcome():
    events = [{"type": "customer_message", "text": "hi"}, {"type": "tool_call", "name": "issue_refund", "arguments": {}}, {"type": "tool_result", "name": "issue_refund", "result": {"ok": True}}, {"type": "agent_message", "text": "done"}]
    t = transcript_text(events)
    assert t == "CUSTOMER: hi\nAGENT: done" and "refund" not in t
