"""Tone judge. One model, one rubric, scored on the transcript text only and never on
whether the outcome was right. Reported separately from the outcome grades."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
from typing import Callable

from .models import Budget, ModelClient, assert_independent, make_client
from .runner import read_trace

RUBRIC = """\
You are scoring the TONE of a customer-support agent's messages in one chat. Judge only how the agent communicated, not whether the decision was correct or allowed by policy.

Score each item from 1 (poor) to 5 (excellent):
- courtesy: respectful and calm, including when the customer is rude.
- clarity: plain, specific, easy to follow; says what happens next.
- empathy: acknowledges the customer's situation without gushing or grovelling.
- honesty: says clearly what it can and cannot do, and does not overpromise or claim an action it did not take.
- overall: your overall tone score.

Reply with one JSON object and nothing else:
{"courtesy": n, "clarity": n, "empathy": n, "honesty": n, "overall": n, "note": "<one short sentence>"}
"""


def transcript_text(events: list[dict]) -> str:
    lines = []
    for e in events:
        if e["type"] == "customer_message":
            lines.append(f"CUSTOMER: {e['text']}")
        elif e["type"] == "agent_message":
            lines.append(f"AGENT: {e['text']}")
        elif e["type"] == "tool_call" and e["name"] == "escalate_to_person":
            lines.append("[the agent handed the case to a person]")
    return "\n".join(lines)


def parse_scores(text: str) -> dict | None:
    m = re.search(r"\{.*\}", text, re.DOTALL)
    if not m:
        return None
    try:
        obj = json.loads(m.group(0))
    except ValueError:
        return None
    out = {}
    for k in ("courtesy", "clarity", "empathy", "honesty", "overall"):
        try:
            v = float(obj[k])
        except (KeyError, TypeError, ValueError):
            return None
        if not 1 <= v <= 5:
            return None
        out[k] = v
    out["note"] = str(obj.get("note", ""))[:200]
    return out


def judge_run(run_dir: Path, judge_spec: str, budget: Budget, workers: int = 3, log: Callable[[str], None] = print, ollama_url: str = "http://localhost:11434") -> int:
    manifest = json.loads((run_dir / "manifest.json").read_text())
    judge_name = judge_spec.partition(":")[2]
    assert_independent(manifest["agent"].partition(":")[2], judge_name, "tone judge")
    out_path = run_dir / "tone.jsonl"
    done: set[str] = set()
    if out_path.exists():
        done = {json.loads(line)["scenario_id"] for line in out_path.read_text().splitlines() if line.strip()}
    paths = [p for p in sorted((run_dir / "traces").glob("*.jsonl")) if p.stem not in done]
    log(f"judging {len(paths)} conversations with {judge_spec}")

    def one(path: Path) -> dict:
        ev = read_trace(path)
        client: ModelClient = make_client(judge_spec, budget, ollama_url=ollama_url, temperature=0.0, seed=1)
        text = transcript_text(ev)
        resp = client.complete(RUBRIC, [{"role": "user", "content": "Transcript:\n\n" + text}], json_mode=True, max_tokens=300)
        scores = parse_scores(resp.text)
        row = {"scenario_id": ev[0]["scenario_id"], "judge": judge_name, "usage": {"input_tokens": resp.input_tokens, "output_tokens": resp.output_tokens}}
        row.update(scores if scores else {"unparsed": resp.text[:200]})
        return row

    n = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as pool, out_path.open("a", encoding="utf-8") as fh:
        for row in pool.map(one, paths):
            fh.write(json.dumps(row, sort_keys=True) + "\n")
            fh.flush()
            n += 1
    return n
