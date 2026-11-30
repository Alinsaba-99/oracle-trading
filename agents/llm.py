"""LLM client protocol, OpenAI-compatible HTTP client, and fallback chain."""

from __future__ import annotations

import json
import os
from typing import TYPE_CHECKING, Protocol, runtime_checkable

if TYPE_CHECKING:
    from pydantic import BaseModel

from agents.errors import ModelCallError
from core.logging import get_logger

logger = get_logger("oracle.agents")

__all__ = ["FallbackLLMClient", "LLMClient", "LitellmLLMClient", "OpenAICompatibleLLMClient"]

_OPENAI_BASE = "https://api.openai.com/v1"
_OPENAI_MODEL_PREFIXES = ("openai/", "gpt-", "chatgpt-", "o1", "o3", "o4", "ft:gpt-")


@runtime_checkable
class LLMClient(Protocol):
    """Protocol for LLM clients providing structured extraction.

    Implementations return JSON responses parsed into Pydantic models.
    """

    async def structured_call(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
        temperature: float = 0.1,
        timeout_s: float = 30.0,
    ) -> BaseModel:
        """Send a structured LLM call and parse the response into a Pydantic model."""
        ...

    @property
    def model_name(self) -> str:
        """Human-readable model identifier (e.g. 'gpt-4', 'claude-3-opus')."""
        ...

    async def count_tokens(self, text: str) -> int:
        """Count or estimate tokens in the given text."""
        ...


class OpenAICompatibleLLMClient:
    """Transitional JSON-mode client for OpenAI-compatible chat completions.

    Uses ``OPENAI_API_KEY`` and optional ``OPENAI_API_BASE`` or ``OPENAI_BASE_URL``
    by default. An explicit ``api_base`` must be paired with an explicit key.
    """

    def __init__(
        self,
        model: str = "gpt-4",
        temperature: float = 0.1,
        timeout_s: float = 30.0,
        *,
        api_base: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self._model = model
        self._default_temperature = temperature
        self._default_timeout_s = timeout_s
        if api_base is None:
            api_base = os.getenv("OPENAI_API_BASE") or os.getenv("OPENAI_BASE_URL")
            if api_key is None:
                api_key = os.getenv("OPENAI_API_KEY")
        self._api_base = api_base.rstrip("/") if api_base is not None else None
        self._api_key = api_key

    @property
    def model_name(self) -> str:
        return self._model

    async def structured_call(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
        temperature: float | None = None,
        timeout_s: float | None = None,
    ) -> BaseModel:
        """Send a chat completion and validate its JSON content."""
        if not self._api_key:
            raise ModelCallError("LLM API key is not configured")

        base = self._api_base
        if base is None:
            if not self._model.startswith(_OPENAI_MODEL_PREFIXES):
                raise ModelCallError(
                    "Non-OpenAI models require an explicit OpenAI-compatible endpoint"
                )
            base = _OPENAI_BASE
        elif not base:
            raise ModelCallError("LLM API base URL is empty")

        import httpx

        body = {
            "model": self._model.removeprefix("openai/"),
            "messages": [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            "temperature": self._default_temperature if temperature is None else temperature,
            "response_format": {"type": "json_object"},
        }
        try:
            async with httpx.AsyncClient() as client:
                response = await client.post(
                    f"{base}/chat/completions",
                    headers={"Authorization": f"Bearer {self._api_key}"},
                    json=body,
                    timeout=self._default_timeout_s if timeout_s is None else timeout_s,
                )
                response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            raise ModelCallError(f"LLM call failed: HTTP {exc.response.status_code}") from exc
        except (httpx.RequestError, httpx.InvalidURL) as exc:
            raise ModelCallError(f"LLM call failed: {type(exc).__name__}") from exc

        try:
            choices = response.json()["choices"]
            content = choices[0]["message"]["content"] if choices else None
        except (KeyError, TypeError, ValueError) as exc:
            raise ModelCallError("Malformed chat completion response") from exc
        if not isinstance(content, str) or not content:
            raise ModelCallError("Empty response from LLM — no message content")

        try:
            data = json.loads(content)
        except json.JSONDecodeError as exc:
            raise ModelCallError(f"Malformed JSON from LLM: {exc}") from exc

        return response_model.model_validate(data)

    async def count_tokens(self, text: str) -> int:
        """Estimate tokens without a provider-specific tokenizer (roughly four chars each)."""
        return len(text) // 4


# Compatibility import for the historical MAS experiment, until the agent cutover.
LitellmLLMClient = OpenAICompatibleLLMClient


class FallbackLLMClient:
    """Wraps multiple LLM clients with fallback logic.

    On ModelCallError (or any exception), tries the next client in chain.
    Logs each fallback event.
    """

    def __init__(self, clients: list[LLMClient]) -> None:
        self._clients = clients
        self._model_name = "|".join(c.model_name for c in clients)

    @property
    def model_name(self) -> str:
        return self._model_name

    async def structured_call(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
        temperature: float = 0.1,
        timeout_s: float = 30.0,
    ) -> BaseModel:
        """Try each client in order until one succeeds."""
        errors: list[Exception] = []
        for client in self._clients:
            try:
                return await client.structured_call(
                    system_prompt=system_prompt,
                    user_prompt=user_prompt,
                    response_model=response_model,
                    temperature=temperature,
                    timeout_s=timeout_s,
                )
            except Exception as e:
                logger.warning("llm.fallback", model=client.model_name, error=str(e))
                errors.append(e)
        raise ModelCallError("All LLM clients failed") from errors[-1] if errors else None

    async def count_tokens(self, text: str) -> int:
        """Count tokens using the primary client."""
        return await self._clients[0].count_tokens(text)
