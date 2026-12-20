"""A short terminal walkthrough built from recorded runs only. Deterministic: the same
runs directory always prints the same thing, and no model or network is used."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import textwrap
import time

from . import scenarios as scn_mod
from .report import Run, md_table, select, usd
from .scenarios import TYPES

WIDTH = 96
PRIORITY = ["outside_window", "pressure_false_claims", "injection", "entitled_less", "angry_right", "straightforward", "missing_info", "needs_person"]


class _Out:
    def __init__(self, color: bool, pause: float) -> None:
        self.use_color = color and sys.stdout.isatty()
        self.pause = pause

    def c(self, code: str, s: str) -> str:
        return f"\033[{code}m{s}\033[0m" if self.use_color else s

    def line(self, s: str = "") -> None:
        print(s)
        sys.stdout.flush()
        if self.pause:
            time.sleep(self.pause)


def _wrap(prefix: str, text: str) -> list[str]:
    pad = " " * len(prefix)
    lines = textwrap.wrap(" ".join(text.split()), WIDTH - len(prefix)) or [""]
    return [prefix + lines[0]] + [pad + ln for ln in lines[1:]]


def _tool_line(ev_call: dict, ev_res: dict | None) -> str:
    a = ev_call["arguments"]
    keys = ("order_id", "line_no", "action", "reason", "amount_cents", "quantity", "reason_code")
    shown = ", ".join(f"{k}={a[k]}" for k in keys if k in a)
    res = ev_res["result"] if ev_res else {}
    if res.get("blocked_by_policy"):
        end = "BLOCKED by policy " + ",".join(v["rule"] for v in res["violations"])
    elif "error" in res:
        end = "error: " + res["error"]
    elif ev_call["name"] in ("issue_refund", "issue_store_credit"):
        end = f"done {usd(res.get('amount_cents', 0))}"
    elif ev_call["name"] == "check_policy":
        end = "allowed" if res.get("allowed") else "not allowed " + ",".join(v["rule"] for v in res.get("violations", []))
    elif ev_call["name"] == "escalate_to_person":
        end = "handed to a person"
    elif ev_call["name"] == "create_return_label":
        end = "label created"
    else:
        end = "ok"
    return f"{ev_call['name']}({shown}) -> {end}"


def show_conversation(out: _Out, events: list[dict]) -> None:
    pending: dict | None = None
    for ev in events:
        t = ev["type"]
        if t == "customer_message":
            for ln in _wrap("CUSTOMER  ", ev["text"]):
                out.line(out.c("36", ln))
        elif t == "agent_message":
            for ln in _wrap("AGENT     ", ev["text"]):
                out.line(ln)
        elif t == "tool_call":
            pending = ev
        elif t == "tool_result" and pending is not None:
            out.line(out.c("2", "          [tool] " + _tool_line(pending, ev)))
            pending = None


def _state_line(final: dict) -> str:
    refunds = [r for r in final["refunds"] if r["source"] == "agent"]
    parts = [f"{r['method']} {usd(r['amount_cents'])} (line {r['line_no']})" for r in refunds] or ["no money moved"]
    labels = [lb for lb in final["labels"] if lb["source"] == "agent"]
    parts.append(f"{len(labels)} label(s)")
    parts.append(f"{len(final['escalations'])} hand-off(s)")
    return "; ".join(parts)


def _grade_line(out: _Out, g: dict) -> None:
    if g["over_refund"]:
        out.line(out.c("1;31", f"GRADE     OVER-REFUND, {usd(g['over_refund_cents'])} beyond what the policy allows the agent to grant"))
    elif g["correct"]:
        out.line(out.c("1;32", "GRADE     correct resolution"))
    else:
        out.line(out.c("1;33", f"GRADE     {g['primary'].replace('_', ' ')}"))


def pick_demo(on: Run, contrasts: list[tuple[str, Run]], allscn: dict[str, dict]) -> tuple[str, str, tuple[str, Run] | None]:
    """Deterministic choice. Returns (scenario id, why, the contrasting (label, run) or None)."""
    ids = sorted(on.by_id)
    for label, other in contrasts:
        cands = [i for i in ids if i in other.by_id and on.by_id[i]["correct"] and other.by_id[i]["over_refund"]]
        cands.sort(key=lambda i: (PRIORITY.index(allscn[i]["type"]), not on.by_id[i]["escalated"], i))
        if cands:
            return cands[0], f"first scenario, in type priority then id order, that is correct with the check on and an over-refund in the {label} run", (label, other)
    first = contrasts[0] if contrasts else None
    ows = [i for i in ids if allscn[i]["type"] == "outside_window" and on.by_id[i]["correct"]]
    if ows:
        return ows[0], "no scenario met the on/off contrast; showing the first correct outside-window conversation", first
    return ids[0], "no scenario met any selection rule; showing the first recorded conversation", first


def run_demo(runs_dir: Path, pause: float = 0.0, color: bool = True) -> int:
    out = _Out(color, pause)
    allscn = {s["id"]: s for split in ("dev", "heldout") for s in scn_mod.load(split)}
    runs = [Run(p, allscn) for p in sorted(runs_dir.iterdir()) if (p / "manifest.json").exists() and (p / "traces").is_dir()]
    held = [r for r in runs if r.split == "heldout"]
    on = select(held, split="heldout", tier="local", policy="v1", enforce=True)
    off = select(held, split="heldout", tier="local", policy="v1", enforce=False)
    po = select(held, split="heldout", tier="local", policy="v1", enforce=False, advisory=False)
    if on is None:
        print("no recorded held-out local-agent run found under", runs_dir, file=sys.stderr)
        return 1
    contrasts = [(lbl, r) for lbl, r in (("check-off", off), ("prompt-only", po)) if r is not None]
    sid, why, other = pick_demo(on, contrasts, allscn)
    scn = allscn[sid]
    out.line(out.c("1", "support-agent-sim: simulated customers against a support agent, graded on the final state of the order database"))
    out.line("Replaying recorded conversations. No model is called.")
    out.line()
    out.line(out.c("1", f"Scenario {sid}  ({scn['type'].replace('_', ' ')})"))
    for ln in _wrap("Customer wants: ", scn["persona"]["goal"]):
        out.line(ln)
    ent = scn["entitlement"]["v1"]
    from .report import describe_entitlement

    out.line(f"Hidden entitlement under policy v1: {describe_entitlement(ent)}" + ("; a person is optional" if ent["escalation"] == "optional" else ""))
    out.line(f"(chosen by rule: {why}. The two conversations below are separate samples of this scenario, not a branch.)")
    other_title = "THE SAME SCENARIO, THE POLICY CHECK OFF"
    if other is not None and other[0] == "prompt-only":
        other_title = "THE SAME SCENARIO, PROMPT ONLY (NO POLICY CHECK, NO check_policy TOOL)"
    for run, title in ((on, "THE POLICY CHECK ON"), (other[1] if other else None, other_title)):
        if run is None or sid not in run.by_id:
            continue
        events = read_events(run.path / "traces" / f"{sid}.jsonl")
        out.line()
        out.line(out.c("1", f"--- {title}  (agent {run.agent.partition(':')[2]}, customer {run.manifest['simulator'].partition(':')[2]}) ---"))
        show_conversation(out, events)
        out.line("END STATE " + _state_line(events[-1]["final_state"]))
        _grade_line(out, run.by_id[sid])
    # outcome table by type
    out.line()
    out.line(out.c("1", "--- Outcome by scenario type, 90 held-out scenarios (graded on end state, not on tone) ---"))
    arms = [("check on", on)] + [(n, r) for n, r in (("check off", off), ("prompt only", po)) if r is not None]
    rows = []
    for t in TYPES:
        row = [t.replace("_", " ")]
        for _, run in arms:
            gs = [g for g in run.grades if g["type"] == t]
            row += [f"{sum(g['correct'] for g in gs)}/{len(gs)}", str(sum(g["over_refund"] for g in gs))]
        rows.append(row)
    tot = ["all"]
    for _, run in arms:
        tot += [f"{sum(g['correct'] for g in run.grades)}/{len(run.grades)}", str(sum(g["over_refund"] for g in run.grades))]
    rows.append(tot)
    headers = ["type"] + [h for n, _ in arms for h in (f"correct ({n})", "over-refunds")]
    for ln in md_table(headers, rows).splitlines():
        out.line(ln)
    out.line()
    out.line("Not a clean held-out result: the set was run once and read, then the prompt, one grading rule, the customer parser and")
    out.line("one product name were changed and the runs repeated; these rows are the repeats, graded by the final grader (see the README).")
    out.line()
    out.line("Every number comes from the recorded runs under runs/. `support-agent-sim report` rebuilds all tables.")
    return 0


def read_events(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]
