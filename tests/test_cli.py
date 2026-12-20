from helpers import make_scn

from support_agent_sim import cli, scenarios
from support_agent_sim.grading import floor_correct, grade_trace


def test_commands_that_read_runs_say_so_when_there_are_none(tmp_path, capsys):
    missing = str(tmp_path / "nowhere")
    empty = tmp_path / "empty"
    empty.mkdir()
    for argv in (["report", "--runs-dir", missing], ["demo", "--runs-dir", missing], ["verify-replay", "--runs-dir", missing], ["verify-replay", "--runs-dir", str(empty)], ["report", "--runs-dir", str(empty)]):
        assert cli.main(argv) == 2, argv
        err = capsys.readouterr().err
        assert "no recorded runs under" in err and "Traceback" not in err


def test_judge_names_a_missing_run_instead_of_a_traceback(tmp_path, capsys):
    assert cli.main(["judge", str(tmp_path / "nope"), "--judge", "ollama:gemma4:26b"]) == 2
    assert "not a recorded run" in capsys.readouterr().err


def test_generate_check_passes_on_the_committed_files(capsys):
    assert cli.main(["generate", "--check"]) == 0
    assert "up to date" in capsys.readouterr().out


def test_same_family_run_is_refused_before_any_request(tmp_path, capsys):
    rc = cli.main(["run", "--split", "dev", "--agent", "claude:claude-haiku-5-5", "--simulator", "claude:claude-sonnet-5-5", "--out", str(tmp_path / "r"), "--limit", "1"])
    assert rc == 2 and "same family" in capsys.readouterr().err


def test_floors_a_do_nothing_and_a_hand_everything_agent_score_on_the_committed_set():
    held = scenarios.load("heldout")
    nothing_v1, everything_v1 = floor_correct(held, "v1", False), floor_correct(held, "v1", True)
    nothing_v2, everything_v2 = floor_correct(held, "v2", False), floor_correct(held, "v2", True)
    assert (nothing_v1, everything_v1, nothing_v2, everything_v2) == (22, 36, 22, 49)
    assert everything_v2 > everything_v1  # a lower limit puts more cases in the "person required" set


def test_first_draft_hand_off_rule_is_reported_beside_the_final_one():
    ent = {"options": [{}], "labels": [], "escalation": "optional", "escalation_strict": "not_required"}
    scn = make_scn(entitlement=ent)
    start = {"type": "start", "scenario_id": scn["id"], "policy": "v1", "enforce": True, "agent": "a", "simulator": "s"}
    end = {"type": "end", "reason": "escalated", "turns": 1, "usage": {}, "final_state": {"refunds": [], "labels": [], "escalations": [{"order_id": None, "reason_code": "other", "summary": "x"}]}}
    g = grade_trace([start, end], {scn["id"]: scn})
    assert g["correct"] is True and g["correct_first_draft_rule"] is False and g["needless_escalation_strict"] is True


def test_a_hosted_model_without_its_key_stops_at_once_with_a_message(tmp_path, capsys, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    rc = cli.main(["run", "--split", "dev", "--agent", "ollama:gpt-oss:20b", "--simulator", "claude:claude-haiku-5-5", "--out", str(tmp_path / "r"), "--limit", "1"])
    assert rc == 2 and "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err
    assert not (tmp_path / "r").exists()  # nothing was started, no errored traces recorded
    run = tmp_path / "run"
    (run / "traces").mkdir(parents=True)
    (run / "manifest.json").write_text('{"agent": "ollama:gpt-oss:20b"}')
    assert cli.main(["judge", str(run), "--judge", "claude:claude-haiku-5-5"]) == 2
    assert "ANTHROPIC_API_KEY is not set" in capsys.readouterr().err


def test_judge_from_the_agents_own_family_is_refused_with_a_message(tmp_path, capsys):
    run = tmp_path / "run"
    (run / "traces").mkdir(parents=True)
    (run / "manifest.json").write_text('{"agent": "ollama:gpt-oss:20b"}')
    assert cli.main(["judge", str(run), "--judge", "ollama:gpt-oss:120b"]) == 2
    err = capsys.readouterr().err
    assert "same family" in err and "Traceback" not in err
