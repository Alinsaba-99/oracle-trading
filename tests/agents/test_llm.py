"""Tests for the LLM protocol, HTTP client, and fallback chain."""

from __future__ import annotations

from collections.abc import Iterator
from unittest.mock import AsyncMock, patch

import httpx
import pytest
from pydantic import BaseModel

from agents.errors import ModelCallError
from agents.llm import FallbackLLMClient, LLMClient, OpenAICompatibleLLMClient

# ── Fixtures ─────────────────────────────────────────────────────────────────


class _TestModel(BaseModel):
    value: int
    label: str


class _DummyClient:
    """Minimal concrete LLMClient for protocol testing.

    Does NOT inherit from LLMClient to test structural subtyping.
    """

    def __init__(self, *, succeed: bool = True) -> None:
        self._succeed = succeed

    @property
    def model_name(self) -> str:
        return "dummy"

    async def structured_call(
        self,
        system_prompt: str = "",  # noqa: ARG002
        user_prompt: str = "",  # noqa: ARG002
        response_model: type[BaseModel] | None = None,  # noqa: ARG002
        temperature: float = 0.1,  # noqa: ARG002
        timeout_s: float = 30.0,  # noqa: ARG002
    ) -> BaseModel:
        if self._succeed:
            return _TestModel(value=1, label="ok")
        msg = "Dummy client failed"
        raise ModelCallError(msg)

    async def count_tokens(self, text: str) -> int:
        return len(text) // 4


# ── LLMClient protocol ──────────────────────────────────────────────────────


class TestLLMClientProtocol:
    """Verify that LLMClient behaves as a structural Protocol."""

    def test_protocol_is_structural(self) -> None:
        """A class with matching methods should satisfy the Protocol."""
        assert isinstance(_DummyClient(succeed=True), LLMClient)

    def test_protocol_checking(self) -> None:
        """Verify isinstance checks work with Protocol."""
        client = _DummyClient(succeed=True)
        assert isinstance(client, LLMClient)


# ── OpenAICompatibleLLMClient ───────────────────────────────────────────────

_BASE = "https://llm.example.invalid/v1"


@pytest.fixture
def mock_post() -> Iterator[AsyncMock]:
    with patch("httpx.AsyncClient.post", new_callable=AsyncMock) as post:
        yield post


class TestOpenAICompatibleLLMClient:
    async def test_structured_call_success(self, mock_post: AsyncMock) -> None:
        mock_post.return_value = httpx.Response(
            200,
            request=httpx.Request("POST", f"{_BASE}/chat/completions"),
            json={"choices": [{"message": {"content": '{"value": 42, "label": "test"}'}}]},
        )
        client = OpenAICompatibleLLMClient(
            model="openai/gpt-4", api_base=f"{_BASE}/", api_key="fake", temperature=0.2, timeout_s=5
        )
        result = await client.structured_call(
            system_prompt="Be helpful", user_prompt="What is 42?", response_model=_TestModel
        )

        assert isinstance(result, _TestModel)
        assert result.value == 42
        assert result.label == "test"
        mock_post.assert_awaited_once_with(
            f"{_BASE}/chat/completions",
            headers={"Authorization": "Bearer fake"},
            json={
                "model": "gpt-4",
                "messages": [
                    {"role": "system", "content": "Be helpful"},
                    {"role": "user", "content": "What is 42?"},
                ],
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
            },
            timeout=5,
        )

    @pytest.mark.parametrize(
        ("payload", "error"),
        [
            ({"choices": [{"message": {"content": "not json"}}]}, "Malformed JSON"),
            ({"choices": [{"message": {"content": None}}]}, "Empty response"),
            ({"choices": []}, "Empty response"),
            ({"choices": [{"message": {}}]}, "Malformed chat completion response"),
        ],
    )
    async def test_structured_call_bad_response(
        self, mock_post: AsyncMock, payload: dict[str, object], error: str
    ) -> None:
        mock_post.return_value = httpx.Response(
            200, request=httpx.Request("POST", f"{_BASE}/chat/completions"), json=payload
        )
        client = OpenAICompatibleLLMClient(api_base=_BASE, api_key="fake")
        with pytest.raises(ModelCallError, match=error):
            await client.structured_call("", "", _TestModel)

    async def test_http_error_mapped_to_model_call_error(self, mock_post: AsyncMock) -> None:
        mock_post.return_value = httpx.Response(
            503, request=httpx.Request("POST", f"{_BASE}/chat/completions")
        )
        client = OpenAICompatibleLLMClient(api_base=_BASE, api_key="fake")
        with pytest.raises(ModelCallError, match="LLM call failed: HTTP 503"):
            await client.structured_call("", "", _TestModel)

    async def test_timeout_mapped_to_model_call_error(self, mock_post: AsyncMock) -> None:
        mock_post.side_effect = httpx.ReadTimeout("model unavailable")
        client = OpenAICompatibleLLMClient(api_base=_BASE, api_key="fake")
        with pytest.raises(ModelCallError, match="LLM call failed: ReadTimeout"):
            await client.structured_call("", "", _TestModel, timeout_s=2)
        assert mock_post.await_args is not None
        assert mock_post.await_args.kwargs["timeout"] == 2

    async def test_missing_key_does_not_request(self, mock_post: AsyncMock) -> None:
        client = OpenAICompatibleLLMClient(api_base=_BASE)
        with pytest.raises(ModelCallError, match="key is not configured"):
            await client.structured_call("", "", _TestModel)
        mock_post.assert_not_called()

    async def test_non_openai_model_requires_endpoint(
        self, mock_post: AsyncMock, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        monkeypatch.delenv("OPENAI_API_BASE", raising=False)
        monkeypatch.delenv("OPENAI_BASE_URL", raising=False)
        client = OpenAICompatibleLLMClient(model="claude-3-opus", api_key="fake")
        with pytest.raises(ModelCallError, match="explicit OpenAI-compatible endpoint"):
            await client.structured_call("", "", _TestModel)
        mock_post.assert_not_called()

    async def test_empty_explicit_base_does_not_fall_back_to_openai(
        self, mock_post: AsyncMock
    ) -> None:
        client = OpenAICompatibleLLMClient(api_base="", api_key="fake")
        with pytest.raises(ModelCallError, match="base URL is empty"):
            await client.structured_call("", "", _TestModel)
        mock_post.assert_not_called()

    def test_model_name(self) -> None:
        client = OpenAICompatibleLLMClient(model="openai/gpt-4")
        assert client.model_name == "openai/gpt-4"

    async def test_count_tokens(self) -> None:
        client = OpenAICompatibleLLMClient()
        assert await client.count_tokens("hello world") == 2


# ── FallbackLLMClient ───────────────────────────────────────────────────────


class TestFallbackLLMClient:
    """Tests for FallbackLLMClient's chain-of-responsibility pattern."""

    async def test_primary_succeeds(self) -> None:
        """Primary client succeeds — no fallback needed."""
        primary = _DummyClient(succeed=True)
        fallback = _DummyClient(succeed=False)
        client = FallbackLLMClient([primary, fallback])

        result = await client.structured_call(
            system_prompt="", user_prompt="", response_model=_TestModel
        )
        assert isinstance(result, _TestModel)
        assert result.value == 1

    async def test_fallback_called_on_failure(self) -> None:
        """Primary fails — fallback is called and returns result."""
        primary = _DummyClient(succeed=False)
        fallback = _DummyClient(succeed=True)
        client = FallbackLLMClient([primary, fallback])

        result = await client.structured_call(
            system_prompt="", user_prompt="", response_model=_TestModel
        )
        assert isinstance(result, _TestModel)
        assert result.value == 1

    async def test_all_clients_fail(self) -> None:
        """All clients fail — ModelCallError is raised."""
        primary = _DummyClient(succeed=False)
        fallback = _DummyClient(succeed=False)
        client = FallbackLLMClient([primary, fallback])

        with pytest.raises(ModelCallError, match="All LLM clients failed"):
            await client.structured_call(
                system_prompt="", user_prompt="", response_model=_TestModel
            )

    def test_model_name_joins_with_pipe(self) -> None:
        """model_name concatenates all client names."""
        a = _DummyClient()
        b = _DummyClient()
        client = FallbackLLMClient([a, b])
        assert client.model_name == "dummy|dummy"

    async def test_count_tokens_uses_primary(self) -> None:
        """count_tokens delegates to the primary client."""
        primary = _DummyClient()
        fallback = _DummyClient()
        client = FallbackLLMClient([primary, fallback])

        count = await client.count_tokens("hello world")
        assert count == 2  # len("hello world") // 4 = 2

    async def test_single_client_works(self) -> None:
        """Single client list works fine."""
        client = FallbackLLMClient([_DummyClient(succeed=True)])
        result = await client.structured_call(
            system_prompt="", user_prompt="", response_model=_TestModel
        )
        assert isinstance(result, _TestModel)
