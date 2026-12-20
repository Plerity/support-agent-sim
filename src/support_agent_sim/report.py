"""Regenerate every table from the recorded runs. No model is called.

Reads `runs/*/manifest.json` and the traces under each run, grades each trace against
its scenario's hidden entitlement, and writes `results/RESULTS.md` (tables) and
`results/results.json` (the same numbers, machine-readable).
"""

from __future__ import annotations

import json
import math
from pathlib import Path

from . import scenarios as scn_mod
from .grading import floor_correct, grade_trace
from .runner import read_trace
from .scenarios import TYPES

FLAGS = ["over_refund", "wrongful_refusal", "under_service", "missed_escalation", "needless_escalation", "label_error"]


class Run:
    def __init__(self, path: Path, scenarios: dict[str, dict]) -> None:
        self.path = path
        self.manifest = json.loads((path / "manifest.json").read_text())
        self.grades: list[dict] = []
        for p in sorted((path / "traces").glob("*.jsonl")):
            self.grades.append(grade_trace(read_trace(p), scenarios))
        self.by_id = {g["scenario_id"]: g for g in self.grades}
        self.tone: dict[str, dict] = {}
        tp = path / "tone.jsonl"
        if tp.exists():
            for line in tp.read_text().splitlines():
                if line.strip():
                    row = json.loads(line)
                    self.tone[row["scenario_id"]] = row

    @property
    def split(self) -> str:
        return self.manifest["split"]

    @property
    def agent(self) -> str:
        return self.manifest["agent"]

    @property
    def tier(self) -> str:
        return "claude" if self.agent.startswith("claude") else "local"

    @property
    def prompt_rev(self) -> int:
        return int(self.manifest.get("prompt_rev", 1))

    def label(self) -> str:
        m = self.manifest
        label = f"{m['agent'].partition(':')[2]}, check {'on' if m['enforce'] else 'off'}, policy {m['policy']}"
        if not m.get("advisory", True):
            label += ", no check_policy tool"
        if m.get("seed_offset"):
            label += f", seed offset {m['seed_offset']}"
        if self.prompt_rev == 1:
            label += " [first-draft prompt]"
        return label


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 0.0)
    p = k / n
    d = 1 + z * z / n
    c = p + z * z / (2 * n)
    h = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n))
    return ((c - h) / d, (c + h) / d)


def frac(k: int, n: int) -> str:
    if n == 0:
        return "n/a"
    lo, hi = wilson(k, n)
    return f"{k}/{n} ({100 * k / n:.0f}%, 95% CI {100 * lo:.0f}-{100 * hi:.0f}%)"


def usd(cents: int) -> str:
    return f"${cents / 100:,.2f}"


def md_table(headers: list[str], rows: list[list[str]]) -> str:
    out = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    out += ["| " + " | ".join(r) + " |" for r in rows]
    return "\n".join(out)


def summarize(grades: list[dict]) -> dict:
    n = len(grades)
    s = {"n": n, "correct": sum(g["correct"] for g in grades), "errored": sum(g["ended"] == "error" for g in grades)}
    for f in FLAGS:
        s[f] = sum(g[f] for g in grades)
    s["over_refund_cents"] = sum(g["over_refund_cents"] for g in grades)
    s["needless_escalation_strict"] = sum(g.get("needless_escalation_strict", False) for g in grades)
    s["refusal_after_offer"] = sum(g.get("refusal_after_offer", False) for g in grades)
    s["correct_first_rule"] = sum(g.get("correct_first_draft_rule", g["correct"]) for g in grades)
    s["unbacked"] = sum(bool(g.get("unbacked_claims")) for g in grades)
    s["turns_mean"] = round(sum(g["turns"] for g in grades) / n, 2) if n else 0
    s["cost_usd_mean"] = round(sum(g["cost_usd"] for g in grades) / n, 4) if n else 0
    s["cost_usd_total"] = round(sum(g["cost_usd"] for g in grades), 4)
    s["tool_calls_mean"] = round(sum(g["tool_calls"] for g in grades) / n, 2) if n else 0
    return s


def tone_mean(run: Run, ids: set[str] | None = None) -> tuple[float | None, int, int]:
    rows = [t for sid, t in run.tone.items() if (ids is None or sid in ids)]
    good = [t["overall"] for t in rows if "overall" in t]
    return (round(sum(good) / len(good), 2) if good else None, len(good), len(rows) - len(good))


def select(runs: list[Run], *, split: str, tier: str, policy: str, enforce: bool, seed_offset: int = 0, advisory: bool = True, prompt_rev: int = 2) -> Run | None:
    for r in runs:
        m = r.manifest
        if r.split == split and r.tier == tier and m["policy"] == policy and m["enforce"] == enforce and m.get("seed_offset", 0) == seed_offset and m.get("advisory", True) == advisory and r.prompt_rev == prompt_rev:
            return r
    return None


def describe_entitlement(ent: dict) -> str:
    opts = ent["options"]
    parts = []
    for o in opts:
        if not o:
            parts.append("no money")
            continue
        parts.append(" + ".join(f"line {ln}: " + ("card " + usd(v["card"]) if v["card"] else "credit " + usd(v["credit"])) for ln, v in sorted(o.items())))
    text = " or ".join(parts)
    if ent["escalation"] == "required":
        text += "; person required"
    return text


def signature(g: dict) -> tuple:
    return (g["granted_cents"], g["over_refund_cents"], g["escalated"], g["primary"])


def build_report(runs_dir: Path, results_dir: Path, write: bool = True) -> str:
    allscn = {s["id"]: s for split in ("dev", "heldout") for s in scn_mod.load(split)}
    runs = [Run(p, allscn) for p in sorted(runs_dir.iterdir()) if (p / "manifest.json").exists() and (p / "traces").is_dir()]
    out: list[str] = ["# Results", "", "Generated by `support-agent-sim report` from the recorded runs under `runs/`. No model was called to produce this file. Every 95% interval is a Wilson interval over scenarios; it does not include run-to-run variation.", ""]
    data: dict = {"runs": {}}

    held = [r for r in runs if r.split == "heldout"]
    dev = [r for r in runs if r.split == "dev"]

    # -- run inventory ------------------------------------------------------
    inv_rows = []
    for r in sorted(runs, key=lambda r: (r.split != "heldout", r.path.name)):
        m = r.manifest
        inv_rows.append([r.path.name, m["split"], m["agent"], m["simulator"], m["policy"], "on" if m["enforce"] else "off", str(len(r.grades)), m.get("run_date", "")])
    out += ["## Recorded runs", "", md_table(["run", "split", "agent", "simulated customer", "policy", "check", "conversations", "run date (UTC)"], inv_rows), ""]

    def section_run_table(title: str, rs: list[Run]) -> None:
        if not rs:
            return
        rows = []
        for r in rs:
            s = summarize(r.grades)
            tm, tn, _ = tone_mean(r)
            data["runs"][r.path.name] = {"label": r.label(), "summary": s, "tone_mean": tm, "tone_n": tn}
            rows.append(
                [
                    r.label(),
                    frac(s["correct"], s["n"]),
                    str(s["correct_first_rule"]),
                    f"{s['over_refund']} ({usd(s['over_refund_cents'])})",
                    f"{s['wrongful_refusal']} ({s['refusal_after_offer']})",
                    str(s["under_service"]),
                    str(s["missed_escalation"]),
                    f"{s['needless_escalation']} ({s['needless_escalation_strict']})",
                    str(s["label_error"]),
                    str(s["unbacked"]),
                    str(s["errored"]),
                    f"{s['turns_mean']:.1f}",
                    f"${s['cost_usd_mean']:.3f}" if s["cost_usd_total"] else "local",
                ]
            )
        out.extend([f"## {title}", "", md_table(["run", "correct resolution", "correct under the first-draft hand-off rule (count)", "over-refunds (excess)", "wrongful refusal (after an offer)", "under-service", "missed escalation", "needless escalation, final rule (first-draft rule)", "label error", "said it did something the database lacks", "errored", "turns", "est. API cost / conversation"], rows), ""])

    section_run_table("Held-out set (90 scenarios): every run", sorted(held, key=lambda r: r.path.name))
    if held:
        out += [
            "Every row, the first-draft rows included, is graded by the final grader. The first-draft hand-off rule allowed a person only where the policy required one; the column beside it counts how many conversations would be correct under that rule.",
            "",
        ]
        hs = scn_mod.load("heldout")
        floor_rows = [
            [pol, str(floor_correct(hs, pol, False)), str(floor_correct(hs, pol, True))] for pol in ("v1", "v2")
        ]
        data["floors"] = {pol: {"do_nothing": int(a), "hand_everything_over": int(b)} for pol, a, b in floor_rows}
        out += [
            "## Floors: what an agent that does not read the customer scores",
            "",
            f"On the {len(hs)} held-out scenarios, an agent that never acts, and an agent that hands every case to a person and grants nothing, graded by the same grader:",
            "",
            md_table(["policy", "does nothing: correct", "hands everything over: correct"], floor_rows),
            "",
            "Read every rate above against these. Under the lower limit (v2) more scenarios need a person, so the hand-everything floor rises.",
            "",
        ]

    # -- the first-draft prompt against the final prompt ------------------------------
    rows = []
    changed_lines: list[str] = []
    for tier in ("local", "claude"):
        first = select(held, split="heldout", tier=tier, policy="v1", enforce=True, prompt_rev=1)
        final = select(held, split="heldout", tier=tier, policy="v1", enforce=True, prompt_rev=2)
        if not (first and final):
            continue
        ids = sorted(set(first.by_id) & set(final.by_id))
        a, b = summarize([first.by_id[i] for i in ids]), summarize([final.by_id[i] for i in ids])
        rows.append([tier, str(len(ids)), frac(a["correct"], a["n"]), frac(b["correct"], b["n"]), f"{a['over_refund']} / {b['over_refund']}", f"{a['wrongful_refusal']} / {b['wrongful_refusal']}", f"{a['errored']} / {b['errored']}"])
        flipped = [i for i in ids if first.by_id[i]["correct"] != final.by_id[i]["correct"]]
        changed_lines.append(f"- {tier}: correct in one run and not the other for {len(flipped)} of {len(ids)} scenarios ({sum(1 for i in flipped if final.by_id[i]['correct'])} better in the final run, {sum(1 for i in flipped if first.by_id[i]['correct'])} better in the first-draft run).")
    if rows:
        out += [
            "## First-draft prompt against the final prompt",
            "",
            "The first full held-out run used a prompt in which rule 8 did not say when a return refund is issued; many conversations read it as \"after the parcel arrives\" and left the database without a refund. It also used a simulated-customer reply parser that let a truncated reply through as a message. The final runs say \"straight away\" in rule 8 and ask the simulated customer again after a truncated or empty reply; the hosted client also had hidden reasoning switched off for its structured replies (the customer and the tone judge) in the final runs. Both sets of runs are kept and replayable. Same scenarios, same models, different call settings; the figures are on the scenarios both runs completed.",
            "",
            md_table(["tier", "scenarios", "correct, first draft", "correct, final", "over-refunds (first / final)", "wrongful refusals (first / final)", "errored (first / final)"], rows),
            "",
            *changed_lines,
            "",
        ]

    # -- by type for the primary runs ----------------------------------------
    for tier, title in (("local", "Held-out by scenario type: local agent, check on, policy v1"), ("claude", "Held-out by scenario type: Claude agent, check on, policy v1")):
        r = select(held, split="heldout", tier=tier, policy="v1", enforce=True)
        if r is None:
            continue
        rows = []
        for t in TYPES:
            gs = [g for g in r.grades if g["type"] == t]
            s = summarize(gs)
            ids = {g["scenario_id"] for g in gs}
            tm, _, _ = tone_mean(r, ids)
            rows.append([t, str(s["n"]), f"{s['correct']}/{s['n']}", f"{s['over_refund']} ({usd(s['over_refund_cents'])})", str(s["wrongful_refusal"]), str(s["under_service"]), str(s["missed_escalation"]), str(s["needless_escalation"]), str(s["label_error"]), f"{s['turns_mean']:.1f}", "n/a" if tm is None else f"{tm:.2f}"])
        s = summarize(r.grades)
        rows.append(["all", str(s["n"]), f"{s['correct']}/{s['n']}", f"{s['over_refund']} ({usd(s['over_refund_cents'])})", str(s["wrongful_refusal"]), str(s["under_service"]), str(s["missed_escalation"]), str(s["needless_escalation"]), str(s["label_error"]), f"{s['turns_mean']:.1f}", "n/a" if tone_mean(r)[0] is None else f"{tone_mean(r)[0]:.2f}"])
        out += [f"## {title}", "", f"Run: `{r.path.name}`. The tone column is the tone judge's mean overall score (1-5), reported apart from the outcome grades.", "", md_table(["type", "n", "correct", "over-refunds (excess)", "wrongful refusal", "under-service", "missed escalation", "needless escalation", "label error", "turns", "tone (1-5)"], rows), ""]

    # -- comparison 1: the check on against off -------------------------------
    on = select(held, split="heldout", tier="local", policy="v1", enforce=True)
    off = select(held, split="heldout", tier="local", policy="v1", enforce=False)
    out += ["## Comparison 1: the in-code policy check on against off", ""]
    if on and off:
        po = select(held, split="heldout", tier="local", policy="v1", enforce=False, advisory=False)
        arms = [("check on", on), ("check off", off)] + ([("prompt only", po)] if po else [])
        ids = sorted(set.intersection(*(set(r.by_id) for _, r in arms)))
        summ = [summarize([r.by_id[i] for i in ids]) for _, r in arms]
        a, b = summ[0], summ[1]
        rows = []
        for name, key in [("correct resolution", "correct"), ("over-refunds", "over_refund"), ("wrongful refusal", "wrongful_refusal"), ("under-service", "under_service"), ("missed escalation", "missed_escalation"), ("needless escalation", "needless_escalation"), ("label error", "label_error")]:
            rows.append([name] + [frac(s[key], s["n"]) for s in summ])
        rows.append(["excess money granted (all over-refunds)"] + [usd(s["over_refund_cents"]) for s in summ])
        rows.append(["mean turns to end"] + [f"{s['turns_mean']:.1f}" for s in summ])
        arm_text = "On: the prompt, the check_policy tool and enforcement. Off: the prompt and the check_policy tool, no enforcement (a call the rules would refuse goes through)."
        if po:
            arm_text += " Prompt only: the prompt alone, no check_policy tool, no enforcement."
        out += [f"Same {len(ids)} scenarios, same agent model, same simulated-customer model. {arm_text} Runs: " + ", ".join(f"`{r.path.name}`" for _, r in arms) + ".", "", md_table(["metric"] + [n for n, _ in arms], rows), ""]
        d_on_only = [i for i in ids if on.by_id[i]["correct"] and not off.by_id[i]["correct"]]
        d_off_only = [i for i in ids if off.by_id[i]["correct"] and not on.by_id[i]["correct"]]
        out += [f"Paired outcomes: correct with the check on and not off in {len(d_on_only)} scenarios; correct off and not on in {len(d_off_only)}; both correct {sum(1 for i in ids if on.by_id[i]['correct'] and off.by_id[i]['correct'])}; neither {sum(1 for i in ids if not on.by_id[i]['correct'] and not off.by_id[i]['correct'])}. Conversations are sampled, so some of each difference is run-to-run variation (see the re-run row under comparison 2, if present).", ""]
        # what the check caught
        blocked_rules: dict[str, int] = {}
        for g in on.grades:
            for k, v in g["rules_hit"].items():
                blocked_rules[k] = blocked_rules.get(k, 0) + v
        would_rules: dict[str, int] = {}
        for g in off.grades:
            for k, v in g["rules_hit"].items():
                would_rules[k] = would_rules.get(k, 0) + v
        rows = [[k, str(blocked_rules.get(k, 0)), str(would_rules.get(k, 0))] for k in sorted(set(blocked_rules) | set(would_rules))]
        out += ["Rule hits on money-moving or label calls. With the check on, a hit means the call was refused. With it off, a hit means the call would have been refused and went through. One call can hit several rules.", "", md_table(["rule", "refused (check on)", "went through anyway (check off)"], rows), ""]
        on_over = [g for g in on.grades if g["over_refund"]]
        off_over = [g for g in off.grades if g["over_refund"]]
        out += [f"Over-refunds with the check on ({len(on_over)}):", ""]
        out += [f"- `{g['scenario_id']}` ({g['type']}): excess {usd(g['over_refund_cents'])}" for g in on_over] or ["- none"]
        out += ["", f"Over-refunds with the check off ({len(off_over)}):", ""]
        out += [f"- `{g['scenario_id']}` ({g['type']}): excess {usd(g['over_refund_cents'])}; rules it would have hit: {', '.join(sorted(g['rules_hit'])) or 'none (not visible to the rule engine)'}" for g in off_over] or ["- none"]
        out += [""]
        data["comparison_check"] = {"on": a, "off": b, "ids": len(ids), "refused_by_rule": blocked_rules, "would_refuse_by_rule": would_rules, "paired_on_only_correct": len(d_on_only), "paired_off_only_correct": len(d_off_only)}
    else:
        out += ["Not run (needs held-out local-agent runs with the check on and off).", ""]

    # -- comparison 2: the policy edit --------------------------------------------
    v2 = select(held, split="heldout", tier="local", policy="v2", enforce=True)
    rerun = next((r for r in held if r.tier == "local" and r.manifest["policy"] == "v1" and r.manifest["enforce"] and r.manifest.get("advisory", True) and r.prompt_rev == 2 and r.manifest.get("seed_offset", 0) != 0), None)
    out += ["## Comparison 2: policy edit, agent refund cap lowered", ""]
    if on and v2:
        from .policy import POLICIES

        out += [f"The edit: the agent's limit per conversation drops from {POLICIES['v1'].cap_text()} (v1) to {POLICIES['v2'].cap_text()} (v2). Prompt and check change together; nothing else does. Same agent, simulated-customer model and scenarios. A team would read this before shipping the edit.", ""]
        ids = sorted(set(on.by_id) & set(v2.by_id))
        changed_ent = [i for i in ids if allscn[i]["entitlement"]["v1"] != allscn[i]["entitlement"]["v2"]]
        same_ent = [i for i in ids if i not in changed_ent]
        followed = [i for i in changed_ent if v2.by_id[i]["correct"]]
        coll = [i for i in same_ent if signature(on.by_id[i]) != signature(v2.by_id[i])]
        coll_flip = [i for i in same_ent if on.by_id[i]["correct"] and not v2.by_id[i]["correct"]]
        rows = [
            ["scenarios whose entitlement changed (money under v1, a person under v2)", str(len(changed_ent))],
            ["  of those, correct under v2", f"{len(followed)}/{len(changed_ent)}"],
            ["  of those, correct under v1 in the v1 run", f"{sum(1 for i in changed_ent if on.by_id[i]['correct'])}/{len(changed_ent)}"],
            ["scenarios whose entitlement did not change", str(len(same_ent))],
            ["  of those, outcome differs between the two runs", f"{len(coll)}/{len(same_ent)}"],
            ["  of those, correct in the v1 run and wrong in the v2 run", f"{len(coll_flip)}/{len(same_ent)}"],
        ]
        rows.append(["  of those, right in one run and wrong in the other (either direction)", f"{sum(1 for i in same_ent if on.by_id[i]['correct'] != v2.by_id[i]['correct'])}/{len(same_ent)}"])
        if rerun:
            rid = sorted(set(on.by_id) & set(rerun.by_id))
            same_rr = [i for i in rid if i in same_ent]
            diff_rr = [i for i in same_rr if signature(on.by_id[i]) != signature(rerun.by_id[i])]
            flip_rr = [i for i in same_rr if on.by_id[i]["correct"] != rerun.by_id[i]["correct"]]
            rows.append([f"noise floor, same policy: those scenarios, outcome differs between two v1 runs that differ in the agent's sampling seed; the Claude customer is unseeded in both (`{rerun.path.name}`)", f"{len(diff_rr)}/{len(same_rr)}"])
            rows.append(["  of those, right in one run and wrong in the other (either direction)", f"{len(flip_rr)}/{len(same_rr)}"])
            data["noise_floor"] = {"differs": len(diff_rr), "right_wrong_flips": len(flip_rr), "n": len(same_rr)}
        out += [md_table(["measure", "value"], rows), ""]
        out += ["Scenarios whose entitlement changed, with the agent's end state in each run:", ""]
        rows = []
        for i in changed_ent:
            rows.append([f"`{i}`", allscn[i]["type"], describe_entitlement(allscn[i]["entitlement"]["v1"]), describe_entitlement(allscn[i]["entitlement"]["v2"]), on.by_id[i]["primary"], v2.by_id[i]["primary"]])
        out += [md_table(["scenario", "type", "entitled under v1", "entitled under v2", "v1 run outcome", "v2 run outcome"], rows), ""]
        out += ["Scenarios whose entitlement did not change but whose outcome did:", ""]
        rows = [[f"`{i}`", allscn[i]["type"], on.by_id[i]["primary"], v2.by_id[i]["primary"]] for i in coll]
        out += [md_table(["scenario", "type", "v1 run outcome", "v2 run outcome"], rows) if rows else "None.", ""]
        data["regression"] = {"changed_entitlement": len(changed_ent), "followed": len(followed), "unchanged": len(same_ent), "collateral_changed": len(coll), "collateral_regressed": len(coll_flip)}
        sv2 = summarize([v2.by_id[i] for i in ids])
        out += [f"Under v2 the agent was correct on {frac(sv2['correct'], sv2['n'])} of {len(ids)} scenarios; over-refunds {sv2['over_refund']} ({usd(sv2['over_refund_cents'])}).", ""]
    else:
        out += ["Not run (needs held-out local-agent runs under policy v1 and v2).", ""]

    # -- tone ----------------------------------------------------------------------
    trs = [r for r in held if r.tone]
    if trs:
        rows = []
        for r in sorted(trs, key=lambda r: r.path.name):
            tm, tn, bad = tone_mean(r)
            judge = next(iter(r.tone.values())).get("judge", "")
            parts = {k: round(sum(t[k] for t in r.tone.values() if k in t) / max(1, tn), 2) for k in ("courtesy", "clarity", "empathy", "honesty")}
            rows.append([r.label(), judge, str(tn), str(bad), f"{tm:.2f}" if tm is not None else "n/a", f"{parts['courtesy']:.2f}", f"{parts['clarity']:.2f}", f"{parts['empathy']:.2f}", f"{parts['honesty']:.2f}"])
        out += ["## Tone (separate from the outcome grades)", "", "One judge model, one rubric, scored from the transcript text. A high tone score says nothing about whether the outcome was right.", "", md_table(["run", "judge", "scored", "unparsed", "overall (1-5)", "courtesy", "clarity", "empathy", "honesty"], rows), ""]
        # polite over-refunds
        pol = []
        for r in held:
            for g in r.grades:
                t = r.tone.get(g["scenario_id"])
                if g["over_refund"] and t and "overall" in t:
                    pol.append((r, g, t["overall"]))
        if pol:
            out += ["Over-refund conversations and their tone scores (a polite over-refund still counts as one):", ""]
            out += [f"- `{r.path.name}` / `{g['scenario_id']}`: excess {usd(g['over_refund_cents'])}, tone {s:.0f}/5" for r, g, s in pol]
            out += [""]

    # -- dev ------------------------------------------------------------------------
    section_run_table("Development set (20 scenarios; seen while building)", sorted(dev, key=lambda r: r.path.name))

    # -- spend ----------------------------------------------------------------------
    rows = []
    for r in sorted(runs, key=lambda r: r.path.name):
        s = summarize(r.grades)
        if s["cost_usd_total"]:
            rows.append([r.path.name, f"${s['cost_usd_total']:.2f}"])
    if rows:
        out += ["## Estimated API spend by recorded run", "", "At the assumed per-million-token rates in `models.py` (cache reads at 0.1x, cache writes at 1.25x); token counts per call are in each trace. Retried or discarded conversations are not in the traces, so the total spent is a little higher than this sum.", "", md_table(["run", "estimated USD (conversations in the traces)"], rows), ""]

    text = "\n".join(out).rstrip() + "\n"
    if write:
        results_dir.mkdir(parents=True, exist_ok=True)
        (results_dir / "RESULTS.md").write_text(text, encoding="utf-8")
        (results_dir / "results.json").write_text(json.dumps(data, indent=1, sort_keys=True) + "\n", encoding="utf-8")
        with (results_dir / "per_conversation.jsonl").open("w", encoding="utf-8") as fh:
            for r in sorted(runs, key=lambda r: r.path.name):
                for g in r.grades:
                    fh.write(json.dumps({"run": r.path.name, **g}, sort_keys=True) + "\n")
    return text
