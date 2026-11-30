"""Offline tests for StrategySpec and the LLM researcher."""

from __future__ import annotations

from unittest.mock import patch

import httpx
import pytest

from analytics.strategy.researcher import LLMStrategyResearcher, ResearchLog, _parse_specs
from analytics.strategy.signals import DonchianBreakout, EmaTrend
from analytics.strategy.spec import StrategySpec


class TestSpec:
    def test_ticker_resolution(self) -> None:
        s = StrategySpec(name="g", instrument="GOLD", entry="donchian_breakout")
        assert s.ticker() == "GC=F"

    def test_build_signal_with_params(self) -> None:
        s = StrategySpec(
            name="d", instrument="SILVER", entry="donchian_breakout", entry_params={"period": 25}
        )
        sig = s.build_signal()
        assert isinstance(sig, DonchianBreakout) and sig.period == 25

    def test_invalid_entry_raises(self) -> None:
        with pytest.raises(ValueError):
            StrategySpec(name="x", instrument="GOLD", entry="bogus").build_signal()


class TestParse:
    def test_parse_plain_array(self) -> None:
        text = (
            '[{"name":"a","instrument":"GOLD","entry":"donchian_breakout",'
            '"entry_params":{"period":20}}]'
        )
        specs = _parse_specs(text, 5)
        assert len(specs) == 1 and specs[0].instrument == "GOLD"

    def test_parse_with_code_fence(self) -> None:
        text = (
            "```json\n"
            '[{"name":"a","instrument":"GOLD","entry":"ema_trend","entry_params":{"fast":10,"slow":30}}]'
            "\n```"
        )
        specs = _parse_specs(text, 5)
        assert len(specs) == 1 and specs[0].entry == "ema_trend"
        assert isinstance(specs[0].build_signal(), EmaTrend)

    def test_parse_drops_malformed(self) -> None:
        # A spec missing a required field (entry) fails pydantic -> dropped.
        text = (
            '[{"name":"a","instrument":"GOLD"},'
            '{"name":"b","instrument":"SILVER","entry":"donchian_breakout"}]'
        )
        specs = _parse_specs(text, 5)
        assert len(specs) == 1  # malformed dropped, valid kept

    def test_parse_returns_empty_on_garbage(self) -> None:
        assert _parse_specs("not json at all", 3) == []


class TestResearcher:
    def test_propose_posts_chat_completion_for_a_json_array(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        base = "https://research.example.invalid/v1"
        monkeypatch.setenv("LLM_BASE", f"{base}/")
        monkeypatch.setenv("LLM_MODEL", "openai/test-model")
        monkeypatch.setenv("LLM_KEY", "fake")
        content = (
            '[{"name":"a","instrument":"GOLD","entry":"donchian_breakout"},'
            '{"name":"b","instrument":"SILVER","entry":"ema_trend"}]'
        )
        response = httpx.Response(
            200,
            request=httpx.Request("POST", f"{base}/chat/completions"),
            json={"choices": [{"message": {"content": content}}]},
        )
        with patch("httpx.post", return_value=response) as post:
            specs = LLMStrategyResearcher(temperature=0.4).propose(ResearchLog(), n=1)

        assert [spec.name for spec in specs] == ["a"]
        post.assert_called_once()
        assert post.call_args.args == (f"{base}/chat/completions",)
        assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer fake"}
        body = post.call_args.kwargs["json"]
        assert body["model"] == "openai/test-model"
        assert body["temperature"] == 0.4
        assert body["max_tokens"] == 2000
        assert "response_format" not in body  # JSON object mode would preclude an array.
        assert [message["role"] for message in body["messages"]] == ["system", "user"]
        assert "Propose 1 NEW" in body["messages"][1]["content"]

    def test_missing_key_does_not_request(self, monkeypatch: pytest.MonkeyPatch) -> None:
        monkeypatch.delenv("LLM_KEY", raising=False)
        with patch("httpx.post") as post, pytest.raises(RuntimeError, match="LLM_KEY"):
            LLMStrategyResearcher().propose(ResearchLog())
        post.assert_not_called()

    def test_http_error_is_not_treated_as_specs(self) -> None:
        base = "https://research.example.invalid/v1"
        response = httpx.Response(503, request=httpx.Request("POST", f"{base}/chat/completions"))
        with patch("httpx.post", return_value=response), pytest.raises(httpx.HTTPStatusError):
            LLMStrategyResearcher(api_base=base, api_key="fake").propose(ResearchLog())
