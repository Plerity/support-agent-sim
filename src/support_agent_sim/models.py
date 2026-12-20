"""Model clients: Anthropic Messages API, Ollama chat, a scripted fake and a replay client.

Standard library only (`urllib`). Every client takes a `transport` so tests never touch
a network. Keys come from the environment (`ANTHROPIC_API_KEY`); addresses come from
flags. Nothing here reads a file.
"""

from __future__ import annotations

from dataclasses import dataclass, field
import json
import os
import threading
import time
from typing import Any, Callable
import urllib.error
import urllib.parse
import urllib.request

# Assumed per-million-token rates (input, output) in USD, used only to enforce the spend
# cap and to print an estimate. Check them against your own invoice; token counts are
# the figures to trust. Unknown Claude models are priced high on purpose.
ASSUMED_RATES = {
    "claude-haiku-5-5": (1.0, 5.0),
    "claude-sonnet-5-5": (3.0, 15.0),
    "claude-opus-5-5": (5.0, 25.0),
}
DEFAULT_RATE = (5.0, 25.0)

FAMILY_PREFIXES = [
    ("claude", "anthropic"),
    ("qwen", "alibaba"),
    ("gpt-oss", "openai"),
    ("gpt", "openai"),
    ("gemma", "google"),
    ("gemini", "google"),
    ("llama", "meta"),
    ("mistral", "mistral"),
    ("deepseek", "deepseek"),
    ("granite", "ibm"),
    ("nemotron", "nvidia"),
]


class ModelError(RuntimeError):
    """A model call failed after retries."""


class BudgetExceeded(RuntimeError):
    """The spend cap was reached; no further paid call is made."""


class UnknownFamilyError(ValueError):
    """A model name is not in the family table; the independence check fails closed."""


class SameFamilyError(ValueError):
    """Agent and simulator (or judge) come from the same model family."""


def family_of(model: str) -> str:
    name = model.lower().split("/")[-1]
    for prefix, fam in FAMILY_PREFIXES:
        if name.startswith(prefix):
            return fam
    raise UnknownFamilyError(f"cannot tell the model family of {model!r}; add it to FAMILY_PREFIXES")


def assert_independent(a: str, b: str, what: str) -> None:
    fa, fb = family_of(a), family_of(b)
    if fa == fb:
        raise SameFamilyError(f"{what} {b!r} is from the same family ({fa}) as {a!r}")


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class ModelResponse:
    text: str
    tool_calls: list[ToolCall] = field(default_factory=list)
    input_tokens: int = 0  # uncached input
    output_tokens: int = 0
    model: str = ""
    latency_ms: int = 0
    cache_write_tokens: int = 0
    cache_read_tokens: int = 0

    def to_event(self) -> dict:
        usage = {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens}
        if self.cache_write_tokens or self.cache_read_tokens:
            usage["cache_write_tokens"] = self.cache_write_tokens
            usage["cache_read_tokens"] = self.cache_read_tokens
        return {
            "model": self.model,
            "text": self.text,
            "tool_calls": [{"id": t.id, "name": t.name, "arguments": t.arguments} for t in self.tool_calls],
            "usage": usage,
            "latency_ms": self.latency_ms,
        }

    @classmethod
    def from_event(cls, ev: dict) -> "ModelResponse":
        u = ev.get("usage", {})
        return cls(
            text=ev.get("text", ""),
            tool_calls=[ToolCall(t["id"], t["name"], t["arguments"]) for t in ev.get("tool_calls", [])],
            input_tokens=u.get("input_tokens", 0),
            output_tokens=u.get("output_tokens", 0),
            model=ev.get("model", ""),
            latency_ms=ev.get("latency_ms", 0),
            cache_write_tokens=u.get("cache_write_tokens", 0),
            cache_read_tokens=u.get("cache_read_tokens", 0),
        )


class Budget:
    """Thread-safe token and spend counter with a hard cap for paid models."""

    def __init__(self, max_usd: float | None = None) -> None:
        self.max_usd = max_usd
        self._lock = threading.Lock()
        self.tokens: dict[str, list[int]] = {}
        self.usd = 0.0

    def check(self) -> None:
        if self.max_usd is not None and self.usd >= self.max_usd:
            raise BudgetExceeded(f"spend cap of ${self.max_usd:.2f} reached (estimated ${self.usd:.2f})")

    def add(self, model: str, input_tokens: int, output_tokens: int, paid: bool, cache_write: int = 0, cache_read: int = 0) -> None:
        with self._lock:
            t = self.tokens.setdefault(model, [0, 0, 0, 0, 0])
            t[0] += input_tokens
            t[1] += output_tokens
            t[2] += 1
            t[3] += cache_write
            t[4] += cache_read
            if paid:
                self.usd += cost_usd(model, input_tokens, output_tokens, cache_write, cache_read)

    def summary(self) -> dict:
        return {
            "estimated_usd": round(self.usd, 4),
            "tokens_by_model": {m: {"input": v[0], "output": v[1], "calls": v[2], "cache_write": v[3], "cache_read": v[4]} for m, v in self.tokens.items()},
        }


def cost_usd(model: str, input_tokens: int, output_tokens: int, cache_write: int = 0, cache_read: int = 0) -> float:
    """Estimated USD at the assumed rates: cache writes 1.25x and cache reads 0.1x the input rate."""
    rin, rout = ASSUMED_RATES.get(model, DEFAULT_RATE)
    return (input_tokens + cache_write * 1.25 + cache_read * 0.1) / 1e6 * rin + output_tokens / 1e6 * rout


Transport = Callable[[str, dict[str, str], dict, float], dict]


def urllib_transport(url: str, headers: dict[str, str], payload: dict, timeout: float) -> dict:
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers, method="POST")
    with urllib.request.urlopen(req, timeout=timeout) as resp:  # noqa: S310 (scheme is checked by callers)
        return json.loads(resp.read(8 * 1024 * 1024))


RETRYABLE = {408, 409, 429, 500, 502, 503, 504, 529}


def _post(transport: Transport, url: str, headers: dict, payload: dict, timeout: float, attempts: int = 5) -> dict:
    last: Exception | None = None
    for i in range(attempts):
        try:
            return transport(url, headers, payload, timeout)
        except urllib.error.HTTPError as exc:
            if exc.code not in RETRYABLE:
                # Log the status and type only: the body can echo request content.
                raise ModelError(f"HTTP {exc.code} from {urllib.parse.urlsplit(url).netloc}") from None
            last = exc
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as exc:
            last = exc
        time.sleep(min(30, 2**i))
    raise ModelError(f"model call failed after {attempts} attempts: {type(last).__name__}")


class ModelClient:
    name: str = ""
    paid: bool = False

    def complete(self, system: str, messages: list[dict], tools: list[dict] | None = None, *, json_mode: bool = False, max_tokens: int = 1024) -> ModelResponse:
        raise NotImplementedError

    @property
    def family(self) -> str:
        return family_of(self.name)


class AnthropicClient(ModelClient):
    paid = True

    def __init__(self, model: str, budget: Budget | None = None, transport: Transport = urllib_transport, api_key: str | None = None, base_url: str = "https://api.anthropic.com") -> None:
        self.name = model
        self.budget = budget or Budget()
        self.transport = transport
        self._api_key = api_key if api_key is not None else os.environ.get("ANTHROPIC_API_KEY", "")
        parts = urllib.parse.urlsplit(base_url)
        if parts.scheme != "https" and not (parts.scheme == "http" and parts.hostname in ("localhost", "127.0.0.1", "::1")):
            raise ValueError("base_url must be https (or http on localhost for a test double)")
        self.url = base_url.rstrip("/") + "/v1/messages"

    @staticmethod
    def convert(messages: list[dict]) -> list[dict]:
        out: list[dict] = []
        for m in messages:
            role = m["role"]
            if role == "user":
                out.append({"role": "user", "content": m["content"]})
            elif role == "assistant":
                blocks: list[dict] = []
                if m.get("content"):
                    blocks.append({"type": "text", "text": m["content"]})
                for tc in m.get("tool_calls", []):
                    blocks.append({"type": "tool_use", "id": tc["id"], "name": tc["name"], "input": tc["arguments"]})
                out.append({"role": "assistant", "content": blocks or [{"type": "text", "text": "(no reply)"}]})
            elif role == "tool":
                block = {"type": "tool_result", "tool_use_id": m["tool_call_id"], "content": m["content"]}
                if out and out[-1]["role"] == "user" and isinstance(out[-1]["content"], list):
                    out[-1]["content"].append(block)
                else:
                    out.append({"role": "user", "content": [block]})
        return out

    def complete(self, system, messages, tools=None, *, json_mode=False, max_tokens=1024):  # noqa: ANN001
        if not self._api_key:
            raise ModelError("ANTHROPIC_API_KEY is not set")
        self.budget.check()
        # The system prompt and tool list are identical on every call of a conversation, so
        # they are cached (a cache read is billed at a fraction of the input rate).
        payload: dict[str, Any] = {
            "model": self.name,
            "max_tokens": max_tokens,
            "system": [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}],
            "messages": self.convert(messages),
        }
        if tools:
            specs = [{"name": t["name"], "description": t["description"], "input_schema": t["parameters"]} for t in tools]
            specs[-1]["cache_control"] = {"type": "ephemeral"}
            payload["tools"] = specs
        if json_mode:
            # Structured replies (the simulated customer, the tone judge) must not spend their token
            # budget on hidden reasoning: that truncated some replies in the first-draft runs.
            payload["thinking"] = {"type": "disabled"}
        headers = {"x-api-key": self._api_key, "anthropic-version": "2023-06-01", "content-type": "application/json"}
        t0 = time.monotonic()
        data = _post(self.transport, self.url, headers, payload, 120)
        ms = int((time.monotonic() - t0) * 1000)
        text = "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text")
        calls = [ToolCall(b["id"], b["name"], b.get("input") or {}) for b in data.get("content", []) if b.get("type") == "tool_use"]
        usage = data.get("usage", {})
        i_tok = int(usage.get("input_tokens", 0))
        cw = int(usage.get("cache_creation_input_tokens", 0) or 0)
        cr = int(usage.get("cache_read_input_tokens", 0) or 0)
        o_tok = int(usage.get("output_tokens", 0))
        self.budget.add(self.name, i_tok, o_tok, paid=True, cache_write=cw, cache_read=cr)
        return ModelResponse(text=text, tool_calls=calls, input_tokens=i_tok, output_tokens=o_tok, model=self.name, latency_ms=ms, cache_write_tokens=cw, cache_read_tokens=cr)


def auto_think(model: str) -> Any:
    """The `think` setting to send: reasoning models cannot switch thinking off, so ask
    for the lowest level; models known to accept `think: false` get it; others get none."""
    name = model.lower()
    if name.startswith("gpt-oss"):
        return "low"
    if name.startswith(("qwen3", "deepseek-r1", "gemma4")):
        return False
    return None


class OllamaClient(ModelClient):
    paid = False

    def __init__(self, model: str, base_url: str = "http://localhost:11434", budget: Budget | None = None, transport: Transport = urllib_transport, think: Any = "auto", temperature: float = 0.2, seed: int | None = None) -> None:
        if not base_url.startswith(("http://", "https://")):
            raise ValueError("base_url must be http or https")
        self.name = model
        self.url = base_url.rstrip("/") + "/api/chat"
        self.budget = budget or Budget()
        self.transport = transport
        if think == "auto":
            think = auto_think(model)
        self.think = think
        self.temperature = temperature
        self.seed = seed

    @staticmethod
    def convert(system: str, messages: list[dict]) -> list[dict]:
        out: list[dict] = [{"role": "system", "content": system}]
        for m in messages:
            if m["role"] == "assistant":
                msg: dict[str, Any] = {"role": "assistant", "content": m.get("content", "")}
                if m.get("tool_calls"):
                    msg["tool_calls"] = [{"function": {"name": tc["name"], "arguments": tc["arguments"]}} for tc in m["tool_calls"]]
                out.append(msg)
            elif m["role"] == "tool":
                out.append({"role": "tool", "tool_name": m["name"], "content": m["content"]})
            else:
                out.append({"role": "user", "content": m["content"]})
        return out

    def complete(self, system, messages, tools=None, *, json_mode=False, max_tokens=1024):  # noqa: ANN001
        # No num_ctx here: changing the context size makes the server reload the model.
        options: dict[str, Any] = {"temperature": self.temperature, "num_predict": max(max_tokens, 2048) if self.think else max_tokens}
        if self.seed is not None:
            options["seed"] = self.seed
        payload: dict[str, Any] = {"model": self.name, "messages": self.convert(system, messages), "stream": False, "options": options}
        if self.think is not None:
            payload["think"] = self.think
        if tools:
            payload["tools"] = [{"type": "function", "function": {"name": t["name"], "description": t["description"], "parameters": t["parameters"]}} for t in tools]
        if json_mode:
            payload["format"] = "json"
        t0 = time.monotonic()
        data = _post(self.transport, self.url, {"content-type": "application/json"}, payload, 900)
        ms = int((time.monotonic() - t0) * 1000)
        msg = data.get("message", {})
        calls = []
        for i, tc in enumerate(msg.get("tool_calls") or []):
            fn = tc.get("function", {})
            args = fn.get("arguments") or {}
            if isinstance(args, str):
                try:
                    args = json.loads(args)
                except ValueError:
                    args = {"_unparsed": args}
            calls.append(ToolCall(f"call_{i}_{int(time.time() * 1000) % 100000}", fn.get("name", ""), args))
        i_tok = int(data.get("prompt_eval_count", 0))
        o_tok = int(data.get("eval_count", 0))
        self.budget.add(self.name, i_tok, o_tok, paid=False)
        return ModelResponse(text=msg.get("content", "") or "", tool_calls=calls, input_tokens=i_tok, output_tokens=o_tok, model=self.name, latency_ms=ms)


class ScriptedClient(ModelClient):
    """Returns pre-written responses in order. Used by the tests."""

    def __init__(self, model: str, script: list[ModelResponse | dict]) -> None:
        self.name = model
        self.script = list(script)
        self.calls: list[dict] = []

    def complete(self, system, messages, tools=None, *, json_mode=False, max_tokens=1024):  # noqa: ANN001
        self.calls.append({"system": system, "messages": list(messages), "tools": tools})
        if not self.script:
            raise ModelError("scripted client ran out of responses")
        r = self.script.pop(0)
        if isinstance(r, dict):
            r = ModelResponse(text=r.get("text", ""), tool_calls=[ToolCall(t.get("id", f"t{i}"), t["name"], t["arguments"]) for i, t in enumerate(r.get("tool_calls", []))], model=self.name)
        return r


class ReplayClient(ModelClient):
    """Feeds back the model outputs recorded in a trace. Never opens a connection."""

    def __init__(self, model: str, recorded: list[dict]) -> None:
        self.name = model
        self.recorded = list(recorded)
        self.pos = 0

    def complete(self, system, messages, tools=None, *, json_mode=False, max_tokens=1024):  # noqa: ANN001
        if self.pos >= len(self.recorded):
            raise ModelError("replay ran out of recorded model calls")
        ev = self.recorded[self.pos]
        self.pos += 1
        return ModelResponse.from_event(ev)

    @property
    def exhausted(self) -> bool:
        return self.pos == len(self.recorded)


def parse_spec(spec: str) -> tuple[str, str]:
    """`claude:<id>` or `ollama:<name>` to (kind, model)."""
    kind, _, model = spec.partition(":")
    if kind not in ("claude", "ollama") or not model:
        raise ValueError(f"model spec must look like claude:<model-id> or ollama:<name>, got {spec!r}")
    return kind, model


def make_client(spec: str, budget: Budget, *, ollama_url: str = "http://localhost:11434", think: Any = "auto", temperature: float = 0.2, seed: int | None = None) -> ModelClient:
    kind, model = parse_spec(spec)
    if kind == "claude":
        return AnthropicClient(model, budget)
    return OllamaClient(model, ollama_url, budget, think=think, temperature=temperature, seed=seed)
