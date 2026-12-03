"""Agent loop tests with a scripted fake Claude client (no API calls)."""

from types import SimpleNamespace as NS

import pytest

from gbpower import agent as agent_mod
from gbpower.agent import SYSTEM_PROMPT, GBPowerAgent


def text(t):
    return NS(type="text", text=t)


def tool_use(id_, name, inp):
    return NS(type="tool_use", id=id_, name=name, input=inp)


class FakeClient:
    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []
        self.beta = NS(messages=NS(create=self._create))

    def _create(self, **kw):
        self.calls.append({**kw, "messages": list(kw["messages"])})
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def msg(stop, *content):
    return NS(stop_reason=stop, content=list(content))


@pytest.fixture
def fake_tools(monkeypatch):
    def call_tool(name, args):
        return '{"error": "ValueError: bad"}' if name == "bad" else f'{{"row_count": 1, "tool": "{name}"}}'
    monkeypatch.setattr(agent_mod, "call_tool", call_tool)


def test_parallel_tools_return_in_one_message_then_answer(fake_tools):
    client = FakeClient([
        msg("tool_use", text("Fetching."), tool_use("a", "get_imbalance_prices", {}), tool_use("b", "bad", {})),
        msg("end_turn", text("SSP averaged £120/MWh.")),
    ])
    ag = GBPowerAgent(client=client, report=lambda m: None)
    assert ag.ask("avg SSP?") == "SSP averaged £120/MWh."

    results = ag.messages[2]
    assert results["role"] == "user"
    assert [r["tool_use_id"] for r in results["content"]] == ["a", "b"]
    assert "is_error" not in results["content"][0] and results["content"][1]["is_error"] is True

    req = client.calls[0]
    assert req["system"] == SYSTEM_PROMPT  # stable, so the prefix caches
    assert req["fallbacks"] == "default" and req["thinking"] == {"type": "adaptive"}
    assert "avg SSP?" in req["messages"][0]["content"]


def test_conversation_continues_across_questions(fake_tools):
    client = FakeClient([msg("end_turn", text("one")), msg("end_turn", text("two"))])
    ag = GBPowerAgent(client=client, report=lambda m: None)
    ag.ask("q1")
    ag.ask("q2")
    assert len(client.calls[1]["messages"]) == 3  # q1, answer, q2


def test_api_error_rolls_back_the_turn(fake_tools):
    client = FakeClient([
        msg("end_turn", text("first")),
        msg("tool_use", tool_use("a", "get_imbalance_prices", {})),
        RuntimeError("boom"),
    ])
    ag = GBPowerAgent(client=client, report=lambda m: None)
    ag.ask("q1")
    with pytest.raises(RuntimeError):
        ag.ask("q2")
    assert len(ag.messages) == 2


def test_refusal_and_truncation(fake_tools):
    ag = GBPowerAgent(client=FakeClient([msg("refusal")]), report=lambda m: None)
    assert "declined" in ag.ask("x")
    ag = GBPowerAgent(client=FakeClient([msg("max_tokens", text("partial"))]), report=lambda m: None)
    out = ag.ask("x")
    assert out.startswith("partial") and "cut off" in out
