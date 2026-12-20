import json
import urllib.error

import pytest

from support_agent_sim import models
from support_agent_sim.env import TOOL_SPECS
from support_agent_sim.models import AnthropicClient, Budget, ModelError, OllamaClient, auto_think, cost_usd, make_client, parse_spec

MESSAGES = [
    {"role": "user", "content": "hello"},
    {"role": "assistant", "content": "checking", "tool_calls": [{"id": "t1", "name": "lookup_order", "arguments": {"order_id": "TS-1"}}, {"id": "t2", "name": "check_policy", "arguments": {}}]},
    {"role": "tool", "tool_call_id": "t1", "name": "lookup_order", "content": "{}"},
    {"role": "tool", "tool_call_id": "t2", "name": "check_policy", "content": "{}"},
]


class Fake:
    def __init__(self, responses):
        self.responses = list(responses)
        self.sent = []

    def __call__(self, url, headers, payload, timeout):
        self.sent.append((url, headers, payload))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def test_anthropic_payload_shape_and_usage():
    fake = Fake([{"content": [{"type": "text", "text": "hi"}, {"type": "tool_use", "id": "x", "name": "lookup_order", "input": {"order_id": "TS-1"}}], "usage": {"input_tokens": 100, "output_tokens": 20, "cache_creation_input_tokens": 500, "cache_read_input_tokens": 0}}])
    b = Budget(1.0)
    c = AnthropicClient("claude-haiku-5-5", b, transport=fake, api_key="test-key-not-real")
    r = c.complete("SYS", MESSAGES, TOOL_SPECS)
    url, headers, payload = fake.sent[0]
    assert url == "https://api.anthropic.com/v1/messages" and headers["x-api-key"] == "test-key-not-real"
    assert payload["system"][0]["cache_control"] == {"type": "ephemeral"} and payload["tools"][-1]["cache_control"] == {"type": "ephemeral"}
    assert "temperature" not in payload
    assistant, results = payload["messages"][1], payload["messages"][2]
    assert [blk["type"] for blk in assistant["content"]] == ["text", "tool_use", "tool_use"]
    assert results["role"] == "user" and [blk["tool_use_id"] for blk in results["content"]] == ["t1", "t2"]
    assert r.text == "hi" and r.tool_calls[0].arguments == {"order_id": "TS-1"}
    assert (r.input_tokens, r.output_tokens, r.cache_write_tokens) == (100, 20, 500)
    assert b.usd == pytest.approx(cost_usd("claude-haiku-5-5", 100, 20, 500, 0))


def test_structured_calls_switch_hidden_reasoning_off_and_agent_calls_do_not():
    ok = {"content": [{"type": "text", "text": "{}"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
    fake = Fake([ok, ok])
    c = AnthropicClient("claude-haiku-5-5", transport=fake, api_key="k")
    c.complete("s", MESSAGES[:1], json_mode=True)
    c.complete("s", MESSAGES[:1], TOOL_SPECS)
    assert fake.sent[0][2]["thinking"] == {"type": "disabled"} and "thinking" not in fake.sent[1][2]


def test_anthropic_without_a_key_fails_before_any_request():
    fake = Fake([])
    c = AnthropicClient("claude-haiku-5-5", transport=fake, api_key="")
    with pytest.raises(ModelError):
        c.complete("s", MESSAGES[:1])
    assert fake.sent == []


def test_anthropic_refuses_plain_http_to_a_remote_host():
    for bad in ("http://example.org", "http://localhost.attacker.example", "http://localhostevil.test", "ftp://localhost"):
        with pytest.raises(ValueError):
            AnthropicClient("claude-haiku-5-5", base_url=bad)
    for ok in ("https://api.anthropic.com", "http://localhost:8080", "http://127.0.0.1:9"):
        assert AnthropicClient("claude-haiku-5-5", base_url=ok).url.endswith("/v1/messages")


def test_error_messages_never_include_the_request_or_response_body(monkeypatch):
    monkeypatch.setattr(models.time, "sleep", lambda s: None)
    err = urllib.error.HTTPError("https://api.anthropic.com/v1/messages", 400, "bad", {}, None)
    c = AnthropicClient("claude-haiku-5-5", transport=Fake([err]), api_key="k")
    with pytest.raises(ModelError) as exc:
        c.complete("s", MESSAGES[:1])
    assert "400" in str(exc.value) and "api.anthropic.com" in str(exc.value)


def test_retries_on_overload_then_succeeds(monkeypatch):
    monkeypatch.setattr(models.time, "sleep", lambda s: None)
    over = urllib.error.HTTPError("u", 529, "overloaded", {}, None)
    ok = {"content": [{"type": "text", "text": "ok"}], "usage": {"input_tokens": 1, "output_tokens": 1}}
    c = AnthropicClient("claude-haiku-5-5", transport=Fake([over, TimeoutError(), ok]), api_key="k")
    assert c.complete("s", MESSAGES[:1]).text == "ok"


def test_gives_up_after_repeated_failures(monkeypatch):
    monkeypatch.setattr(models.time, "sleep", lambda s: None)
    over = urllib.error.HTTPError("u", 503, "x", {}, None)
    c = AnthropicClient("claude-haiku-5-5", transport=Fake([over] * 5), api_key="k")
    with pytest.raises(ModelError):
        c.complete("s", MESSAGES[:1])


def test_ollama_payload_and_tool_call_parsing():
    fake = Fake([{"message": {"content": "", "tool_calls": [{"function": {"name": "lookup_order", "arguments": {"order_id": "TS-9"}}}]}, "prompt_eval_count": 50, "eval_count": 7}])
    b = Budget(0.1)
    c = OllamaClient("gpt-oss:20b", "http://localhost:11434", b, transport=fake, seed=3)
    r = c.complete("SYS", MESSAGES, TOOL_SPECS, json_mode=True)
    url, _, payload = fake.sent[0]
    assert url == "http://localhost:11434/api/chat" and payload["stream"] is False
    assert payload["think"] == "low" and payload["format"] == "json" and payload["options"]["seed"] == 3
    assert "num_ctx" not in payload["options"]
    assert payload["messages"][0] == {"role": "system", "content": "SYS"}
    assert payload["messages"][2]["tool_calls"][0]["function"]["arguments"] == {"order_id": "TS-1"}
    assert payload["messages"][3]["role"] == "tool" and payload["messages"][3]["tool_name"] == "lookup_order"
    assert r.tool_calls[0].name == "lookup_order" and r.tool_calls[0].arguments == {"order_id": "TS-9"}
    assert (r.input_tokens, r.output_tokens) == (50, 7) and b.usd == 0.0 and b.tokens["gpt-oss:20b"][0] == 50


def test_ollama_string_arguments_are_parsed():
    fake = Fake([{"message": {"content": "", "tool_calls": [{"function": {"name": "x", "arguments": json.dumps({"a": 1})}}]}}])
    assert OllamaClient("gemma4:26b", transport=fake).complete("s", MESSAGES[:1]).tool_calls[0].arguments == {"a": 1}


def test_think_setting_per_model():
    assert auto_think("gpt-oss:20b") == "low" and auto_think("gemma4:26b") is False and auto_think("llama3:8b") is None
    fake = Fake([{"message": {"content": "x"}}])
    OllamaClient("llama3:8b", transport=fake).complete("s", MESSAGES[:1])
    assert "think" not in fake.sent[0][2]


def test_spec_parsing_and_factory():
    assert parse_spec("claude:claude-haiku-5-5") == ("claude", "claude-haiku-5-5")
    assert parse_spec("ollama:gpt-oss:20b") == ("ollama", "gpt-oss:20b")
    with pytest.raises(ValueError):
        parse_spec("gpt-oss:20b")
    assert make_client("ollama:gemma4:26b", Budget()).name == "gemma4:26b"


def test_unknown_claude_model_is_priced_high():
    assert cost_usd("claude-future-9", 1_000_000, 0) >= cost_usd("claude-haiku-5-5", 1_000_000, 0)
