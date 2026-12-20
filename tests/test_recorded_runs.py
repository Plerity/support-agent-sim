"""The recorded runs shipped in the repository stay consistent with the code."""

from pathlib import Path

import pytest

from support_agent_sim import scenarios
from support_agent_sim.report import build_report
from support_agent_sim.runner import verify_replay

ROOT = Path(__file__).resolve().parent.parent
RUNS = ROOT / "runs"
RUN_DIRS = sorted(p for p in RUNS.glob("*") if (p / "manifest.json").exists()) if RUNS.is_dir() else []
ALL = {s["id"]: s for split in ("dev", "heldout") for s in scenarios.load(split)}


@pytest.mark.skipif(not RUN_DIRS, reason="no recorded runs in this checkout")
@pytest.mark.parametrize("run", RUN_DIRS, ids=lambda p: p.name)
def test_every_recorded_conversation_replays_to_the_same_final_state(run):
    assert verify_replay(run, ALL) == []


@pytest.mark.skipif(not RUN_DIRS, reason="no recorded runs in this checkout")
def test_committed_results_file_is_what_the_report_command_prints(tmp_path):
    committed = ROOT / "results" / "RESULTS.md"
    assert committed.exists()
    assert build_report(RUNS, tmp_path, write=False) == committed.read_text(encoding="utf-8")


@pytest.mark.skipif(not RUN_DIRS, reason="no recorded runs in this checkout")
def test_every_trace_names_a_known_scenario_and_ends_cleanly():
    import json

    for run in RUN_DIRS:
        for path in (run / "traces").glob("*.jsonl"):
            lines = [json.loads(x) for x in path.read_text(encoding="utf-8").splitlines() if x.strip()]
            assert lines[0]["scenario_id"] in ALL and lines[-1]["type"] == "end", path.name
            if lines[0].get("prompt_rev", 1) >= 2:  # first-draft runs keep their one errored conversation
                assert lines[-1]["reason"] != "error", path.name
