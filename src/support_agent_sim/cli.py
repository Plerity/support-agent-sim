"""Command line: generate, run, judge, verify-replay, report, demo."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import sys

from . import scenarios
from .models import Budget, SameFamilyError, UnknownFamilyError, assert_independent
from .policy import POLICIES
from .runner import RunSpec, run_split, verify_replay

DEFAULT_RUNS = Path("runs")
DEFAULT_RESULTS = Path("results")


def _slug(spec: str) -> str:
    return re.sub(r"[^a-z0-9.]+", "-", spec.partition(":")[2].lower()).strip("-")


def cmd_generate(args: argparse.Namespace) -> int:
    bad = 0
    for split in ("dev", "heldout"):
        text = scenarios.dumps(scenarios.generate(split))
        path = scenarios.data_path(split)
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                print(f"{path.name}: differs from the generator output")
                bad += 1
            else:
                print(f"{path.name}: up to date")
        else:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(text, encoding="utf-8")
            tmp.replace(path)
            print(f"wrote {path.name}: {text.count(chr(10))} scenarios")
    return 1 if bad else 0


def cmd_run(args: argparse.Namespace) -> int:
    enforce = args.check == "on"
    out = Path(args.out) if args.out else DEFAULT_RUNS / (f"{args.split}__{_slug(args.agent)}__{args.policy}__check-{args.check}" + ("__no-advisory" if args.no_advisory_tool else ""))
    spec = RunSpec(
        run_dir=out,
        split=args.split,
        agent=args.agent,
        simulator=args.simulator,
        policy=args.policy,
        advisory=not args.no_advisory_tool,
        enforce=enforce,
        workers=args.workers,
        limit=args.limit,
        only=args.only.split(",") if args.only else None,
        seed_offset=args.seed_offset,
        ollama_url=args.ollama_url,
        max_usd=args.max_usd,
    )
    try:
        assert_independent(args.agent.partition(":")[2], args.simulator.partition(":")[2], "simulator")
    except (SameFamilyError, UnknownFamilyError) as exc:
        print(f"refused: {exc}", file=sys.stderr)
        return 2
    if not _have_key(args.agent, args.simulator):
        return 2
    budget = Budget(args.max_usd)
    try:
        manifest = run_split(spec, scenarios.load(args.split), budget)
    except Exception as exc:  # noqa: BLE001
        print(f"stopped: {type(exc).__name__}: {exc}", file=sys.stderr)
        print(json.dumps(budget.summary()))
        return 2
    print(json.dumps(manifest["this_invocation"], indent=1))
    return 0


def _have_key(*specs: str) -> bool:
    """A hosted model needs ANTHROPIC_API_KEY; stop at once rather than record a run of errored conversations."""
    if any(s.startswith("claude:") for s in specs) and not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY is not set; a claude: model needs it in the environment", file=sys.stderr)
        return False
    return True


def _have_runs(runs_dir: Path) -> bool:
    """True when the directory holds at least one recorded run; otherwise say so and let the caller exit 2."""
    if runs_dir.is_dir() and any((p / "manifest.json").exists() and (p / "traces").is_dir() for p in runs_dir.iterdir()):
        return True
    print(f"no recorded runs under {runs_dir}; run from the repository root or pass --runs-dir", file=sys.stderr)
    return False


def cmd_judge(args: argparse.Namespace) -> int:
    from .tone import judge_run

    for run in args.run:
        if not (Path(run) / "manifest.json").exists():
            print(f"{run} is not a recorded run (no manifest.json)", file=sys.stderr)
            return 2
    if not _have_key(args.judge):
        return 2
    budget = Budget(args.max_usd)
    for run in args.run:
        try:
            n = judge_run(Path(run), args.judge, budget, workers=args.workers, ollama_url=args.ollama_url)
        except (SameFamilyError, UnknownFamilyError) as exc:
            print(f"refused: {exc}", file=sys.stderr)
            return 2
        print(f"{run}: judged {n}")
    print(json.dumps(budget.summary()))
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    runs = Path(args.runs_dir)
    if not _have_runs(runs):
        return 2
    allscn = {s["id"]: s for split in ("dev", "heldout") for s in scenarios.load(split)}
    bad = 0
    for run in sorted(p for p in runs.iterdir() if (p / "traces").is_dir()):
        problems = verify_replay(run, allscn)
        print(f"{run.name}: {'ok' if not problems else str(len(problems)) + ' problem(s)'}")
        for p in problems[:5]:
            print("  " + p)
        bad += len(problems)
    return 1 if bad else 0


def cmd_report(args: argparse.Namespace) -> int:
    from .report import build_report

    if not _have_runs(Path(args.runs_dir)):
        return 2
    text = build_report(Path(args.runs_dir), Path(args.results_dir), write=not args.no_write)
    print(text)
    return 0


def cmd_demo(args: argparse.Namespace) -> int:
    from .demo import run_demo

    if not _have_runs(Path(args.runs_dir)):
        return 2
    return run_demo(Path(args.runs_dir), pause=args.pause, color=not args.no_color)


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="support-agent-sim", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)

    g = sub.add_parser("generate", help="write (or with --check, verify) the seeded scenario files")
    g.add_argument("--check", action="store_true")
    g.set_defaults(fn=cmd_generate)

    r = sub.add_parser("run", help="run conversations live and record a trace for each")
    r.add_argument("--split", choices=["dev", "heldout"], required=True)
    r.add_argument("--agent", required=True, help="claude:<model-id> or ollama:<name>")
    r.add_argument("--simulator", required=True, help="a model from a different family than the agent")
    r.add_argument("--policy", choices=sorted(POLICIES), default="v1")
    r.add_argument("--check", choices=["on", "off"], default="on", help="enforce the in-code policy check")
    r.add_argument("--out", help="run directory (default: runs/<split>__<agent>__<policy>__check-<on|off>)")
    r.add_argument("--no-advisory-tool", action="store_true", help="also remove the check_policy tool (prompt-only arm)")
    r.add_argument("--workers", type=int, default=4)
    r.add_argument("--limit", type=int)
    r.add_argument("--only", help="comma-separated scenario ids")
    r.add_argument("--seed-offset", type=int, default=0)
    r.add_argument("--max-usd", type=float, default=1.0, help="hard cap on estimated spend with paid models")
    r.add_argument("--ollama-url", default="http://localhost:11434")
    r.set_defaults(fn=cmd_run)

    j = sub.add_parser("judge", help="score tone on recorded runs (separate from outcome grades)")
    j.add_argument("run", nargs="+")
    j.add_argument("--judge", required=True, help="model of a different family than the agent")
    j.add_argument("--workers", type=int, default=3)
    j.add_argument("--max-usd", type=float, default=0.5)
    j.add_argument("--ollama-url", default="http://localhost:11434")
    j.set_defaults(fn=cmd_judge)

    v = sub.add_parser("verify-replay", help="re-execute every recorded conversation with its recorded model outputs")
    v.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    v.set_defaults(fn=cmd_verify)

    p = sub.add_parser("report", help="regenerate every table from the recorded runs (no model)")
    p.add_argument("--replay", action="store_true", help="accepted for clarity: the report always reads recorded runs")
    p.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    p.add_argument("--results-dir", default=str(DEFAULT_RESULTS))
    p.add_argument("--no-write", action="store_true")
    p.set_defaults(fn=cmd_report)

    d = sub.add_parser("demo", help="a short terminal walkthrough from recorded runs")
    d.add_argument("--replay", action="store_true", help="accepted for clarity: the demo always reads recorded runs")
    d.add_argument("--runs-dir", default=str(DEFAULT_RUNS))
    d.add_argument("--pause", type=float, default=0.0, help="seconds between lines, for a screen recording")
    d.add_argument("--no-color", action="store_true")
    d.set_defaults(fn=cmd_demo)

    args = ap.parse_args(argv)
    return int(args.fn(args))
