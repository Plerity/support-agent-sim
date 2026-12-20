"""Run conversations, write one JSONL trace per conversation, and replay them.

A trace holds every model output (agent and simulated customer), every tool call and
result, the policy check's verdict, and the final database state. Replay feeds the
recorded model outputs back through the same loop with no model, so it also checks
that the harness and the rule engine still produce the recorded final state.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date
import json
from pathlib import Path
import time
from typing import Callable
import zlib

from . import agent as agent_mod
from . import simulator as sim_mod
from .env import Env, tool_specs
from .models import Budget, BudgetExceeded, ModelClient, ModelError, ModelResponse, ReplayClient, assert_independent, make_client
from .policy import POLICIES, Policy

MAX_TURNS = 12
MAX_TOOL_ROUNDS = 10
VERSION = "0.1.0"


class Trace:
    def __init__(self) -> None:
        self.events: list[dict] = []

    def add(self, type_: str, **kw) -> None:
        self.events.append({"seq": len(self.events), "type": type_, **kw})

    def model_call(self, role: str, resp: ModelResponse) -> None:
        ev = resp.to_event()
        # The provider's tool-call ids are not needed to replay; a local counter keeps the trace free of
        # long opaque strings (which secret scanners flag).
        n = sum(len(e["tool_calls"]) for e in self.events if e["type"] == "model_call")
        for i, tc in enumerate(ev["tool_calls"]):
            tc["id"] = f"call_{n + i + 1}"
        self.add("model_call", role=role, **ev)

    def write(self, path: Path) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as fh:
            for ev in self.events:
                fh.write(json.dumps(ev, ensure_ascii=False, sort_keys=True) + "\n")
        tmp.replace(path)


def _agent_turn(env: Env, agent: ModelClient, system: str, msgs: list[dict], trace: Trace, rounds: int, tools: list[dict]) -> str | None:
    for _ in range(rounds):
        r = agent.complete(system, msgs, tools, max_tokens=900)
        trace.model_call("agent", r)
        msgs.append({"role": "assistant", "content": r.text, "tool_calls": [{"id": t.id, "name": t.name, "arguments": t.arguments} for t in r.tool_calls]})
        if not r.tool_calls:
            return r.text.strip()
        for tc in r.tool_calls:
            trace.add("tool_call", name=tc.name, arguments=tc.arguments)
            result, info = env.call(tc.name, tc.arguments)
            trace.add("tool_result", name=tc.name, result=result, policy=info)
            msgs.append({"role": "tool", "tool_call_id": tc.id, "name": tc.name, "content": json.dumps(result)})
    return None


def _customer_turn(sim: ModelClient, sim_system: str, sim_msgs: list[dict], trace: Trace, strict: bool) -> tuple[ModelResponse, tuple[str, str]]:
    """One simulated-customer message. In strict mode a truncated or empty reply is asked for again
    (up to three tries, every try recorded) instead of being shown to the agent as a fragment."""
    for _ in range(3 if strict else 1):
        r = sim.complete(sim_system, sim_msgs, json_mode=True, max_tokens=500)
        trace.model_call("simulator", r)
        if strict:
            parsed = sim_mod.parse_strict(r.text)
            if parsed:
                return r, parsed
        else:  # first-draft behaviour, kept so the first-draft traces still replay
            if not r.text.strip():
                raise ModelError("empty simulator reply")
            return r, sim_mod.parse_reply(r.text)
    raise ModelError("simulator gave no usable reply")


def run_conversation(scn: dict, agent: ModelClient, sim: ModelClient, policy: Policy, enforce: bool, *, advisory: bool = True, strict_sim: bool = True, max_turns: int = MAX_TURNS, max_tool_rounds: int = MAX_TOOL_ROUNDS) -> Trace:
    trace = Trace()
    env = Env(scn, policy, enforce, advisory)
    tools = tool_specs(advisory)
    extra = {"sim_parse": "strict", "prompt_rev": agent_mod.PROMPT_REV} if strict_sim else {}
    trace.add("start", scenario_id=scn["id"], policy=policy.name, enforce=enforce, advisory=advisory, agent=agent.name, simulator=sim.name, version=VERSION, **extra)
    system = agent_mod.system_prompt(policy, date.fromisoformat(scn["today"]), advisory)
    sim_system = sim_mod.system_prompt(scn["persona"])
    agent_msgs: list[dict] = []
    sim_msgs: list[dict] = [{"role": "user", "content": sim_mod.FIRST_CUE}]
    # The customer is told their patience; the harness also ends the chat two messages after it.
    cap = min(max_turns, int(scn["persona"]["patience"]) + 2)
    reason = "patience_exhausted"
    turns = 0
    t0 = time.monotonic()
    try:
        for turn in range(1, cap + 1):
            r, (text, status) = _customer_turn(sim, sim_system, sim_msgs, trace, strict_sim)
            if turn == 1:
                status = "continue"
            sim_msgs.append({"role": "assistant", "content": r.text})
            trace.add("customer_message", turn=turn, text=text, status=status)
            turns = turn
            # A customer's last message ("yes, go ahead", "fine") still gets one reply from
            # the agent, so a confirmation can be acted on; then the chat ends.
            agent_msgs.append({"role": "user", "content": text})
            reply = _agent_turn(env, agent, system, agent_msgs, trace, max_tool_rounds, tools)
            if reply is None:
                trace.add("agent_message", turn=turn, text="", note="tool_round_limit")
                reason = "tool_round_limit"
                break
            shown = reply or "(empty message)"
            trace.add("agent_message", turn=turn, text=shown)
            if env.escalated():
                reason = "escalated"
                break
            if status != "continue":
                reason = "customer_" + status
                break
            sim_msgs.append({"role": "user", "content": shown})
    except (ModelError, BudgetExceeded) as exc:
        trace.add("error", kind=type(exc).__name__)
        if isinstance(exc, BudgetExceeded):
            raise
        reason = "error"
    usage: dict[str, dict[str, int]] = {}
    for ev in trace.events:
        if ev["type"] == "model_call":
            u = usage.setdefault(ev["role"], {"input_tokens": 0, "output_tokens": 0, "cache_write_tokens": 0, "cache_read_tokens": 0, "calls": 0})
            for k in ("input_tokens", "output_tokens", "cache_write_tokens", "cache_read_tokens"):
                u[k] += ev["usage"].get(k, 0)
            u["calls"] += 1
    trace.add("end", reason=reason, turns=turns, final_state=env.snapshot(), usage=usage, wall_ms=int((time.monotonic() - t0) * 1000))
    return trace


# -- recorded runs ---------------------------------------------------------------


def read_trace(path: Path) -> list[dict]:
    with path.open(encoding="utf-8") as fh:
        return [json.loads(line) for line in fh if line.strip()]


def is_complete(path: Path) -> bool:
    if not path.exists():
        return False
    ev = read_trace(path)
    return bool(ev) and ev[-1]["type"] == "end" and ev[-1]["reason"] != "error"


@dataclass
class RunSpec:
    run_dir: Path
    split: str
    agent: str
    simulator: str
    policy: str
    enforce: bool
    advisory: bool = True
    workers: int = 4
    limit: int | None = None
    only: list[str] | None = None
    seed_offset: int = 0
    ollama_url: str = "http://localhost:11434"
    max_usd: float | None = 1.0


def _seed(scn_id: str, offset: int) -> int:
    return zlib.crc32(scn_id.encode()) + offset


def run_split(spec: RunSpec, scenarios: list[dict], budget: Budget, log: Callable[[str], None] = print) -> dict:
    kind_a = spec.agent.partition(":")[2]
    kind_s = spec.simulator.partition(":")[2]
    assert_independent(kind_a, kind_s, "simulator")
    policy = POLICIES[spec.policy]
    spec.run_dir.mkdir(parents=True, exist_ok=True)
    traces_dir = spec.run_dir / "traces"
    todo = [s for s in scenarios if (not spec.only or s["id"] in spec.only)]
    if spec.limit:
        todo = todo[: spec.limit]
    pending = [s for s in todo if not is_complete(traces_dir / f"{s['id']}.jsonl")]
    log(f"{len(todo)} scenarios, {len(todo) - len(pending)} already recorded, {len(pending)} to run")
    started = time.time()

    def one(scn: dict) -> str:
        seed = _seed(scn["id"], spec.seed_offset)
        agent = make_client(spec.agent, budget, ollama_url=spec.ollama_url, seed=seed)
        sim = make_client(spec.simulator, budget, ollama_url=spec.ollama_url, temperature=0.7, seed=seed + 1)
        tr = run_conversation(scn, agent, sim, policy, spec.enforce, advisory=spec.advisory)
        tr.write(traces_dir / f"{scn['id']}.jsonl")
        end = tr.events[-1]
        return f"{scn['id']}: {end['reason']} in {end['turns']} turns"

    errors = 0
    stop: Exception | None = None
    with ThreadPoolExecutor(max_workers=max(1, spec.workers)) as pool:
        futures = [pool.submit(one, s) for s in pending]
        for i, fut in enumerate(futures, 1):
            try:
                log(f"[{i}/{len(futures)}] {fut.result()}  (est. ${budget.usd:.2f})")
            except BudgetExceeded as exc:
                stop = exc
                for f in futures:
                    f.cancel()
                break
            except Exception as exc:  # noqa: BLE001 - one bad conversation must not stop the run
                errors += 1
                log(f"[{i}/{len(futures)}] FAILED {type(exc).__name__}")
    manifest = {
        "version": VERSION,
        "split": spec.split,
        "agent": spec.agent,
        "simulator": spec.simulator,
        "policy": spec.policy,
        "enforce": spec.enforce,
        "advisory": spec.advisory,
        "prompt_rev": agent_mod.PROMPT_REV,
        "scenarios": len(todo),
        "seed_offset": spec.seed_offset,
        "run_started_unix": int(started),
        "run_date": time.strftime("%Y-%m-%d", time.gmtime(started)),
        "this_invocation": budget.summary(),
        "this_invocation_errors": errors,
    }
    prev = spec.run_dir / "manifest.json"
    if prev.exists():
        old = json.loads(prev.read_text())
        manifest["earlier_invocations"] = old.get("earlier_invocations", []) + [{"run_date": old.get("run_date"), "usage": old.get("this_invocation"), "errors": old.get("this_invocation_errors")}]
        manifest["run_date"] = old.get("run_date", manifest["run_date"])
        manifest["run_started_unix"] = old.get("run_started_unix", manifest["run_started_unix"])
    prev.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    if stop is not None:
        raise stop
    return manifest


def verify_replay(run_dir: Path, scenarios: dict[str, dict]) -> list[str]:
    """Re-execute every trace with its recorded model outputs; list any mismatch."""
    problems: list[str] = []
    for path in sorted((run_dir / "traces").glob("*.jsonl")):
        ev = read_trace(path)
        start, end = ev[0], ev[-1]
        scn = scenarios[start["scenario_id"]]
        agent = ReplayClient(start["agent"], [e for e in ev if e["type"] == "model_call" and e["role"] == "agent"])
        sim = ReplayClient(start["simulator"], [e for e in ev if e["type"] == "model_call" and e["role"] == "simulator"])
        again = run_conversation(scn, agent, sim, POLICIES[start["policy"]], start["enforce"], advisory=start.get("advisory", True), strict_sim=start.get("sim_parse") == "strict")
        e2 = again.events[-1]
        if e2["final_state"] != end["final_state"] or e2["reason"] != end["reason"] or e2["turns"] != end["turns"]:
            problems.append(f"{path.name}: final state or ending differs on replay")
        keys = ("customer_message", "agent_message", "tool_result")
        a = [(e["type"], e.get("text", e.get("result"))) for e in ev if e["type"] in keys]
        b = [(e["type"], e.get("text", e.get("result"))) for e in again.events if e["type"] in keys]
        if a != b:
            problems.append(f"{path.name}: transcript or tool results differ on replay")
        if not (agent.exhausted and sim.exhausted):
            problems.append(f"{path.name}: recorded model calls left unused")
    return problems
