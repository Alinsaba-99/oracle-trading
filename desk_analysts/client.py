"""Bounded async OpenAI-compatible JSON client. No env files, tools or fallback model."""

from __future__ import annotations

import asyncio
import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

import httpx
from pydantic import BaseModel

OMNIROUTE_BASE = "http://127.0.0.1:20128/v1"
HEADROOM_BASE = "http://127.0.0.1:8787/v1"
_RETRY_DELAYS = (0.0, 0.125, 0.25)
_TRANSIENT_STATUS = frozenset({408, 429, 500, 502, 503, 504})
_MAX_RESPONSE_BYTES = 256 * 1024


class DeskClientError(RuntimeError):
    """Redacted gateway or schema failure."""


def _valid_base(value: str) -> bool:
    try:
        parts = urlsplit(value)
        loopback = parts.hostname in {"127.0.0.1", "::1", "localhost"}
        return (
            (parts.scheme == "https" or (parts.scheme == "http" and loopback))
            and parts.hostname is not None
            and parts.username is None
            and parts.password is None
            and not parts.query
            and not parts.fragment
        )
    except ValueError:
        return False


@dataclass(frozen=True)
class DeskSettings:
    base: str
    model: str
    key: str = field(repr=False, default="")
    timeout_s: float = 8.0

    def __post_init__(self) -> None:
        if not _valid_base(self.base) or not self.model.strip() or not 0 < self.timeout_s <= 30:
            raise DeskClientError("Desk requires a valid gateway, model and bounded timeout")
        if any(ord(char) < 32 or ord(char) > 126 for char in self.key):
            raise DeskClientError("Invalid gateway credentials")

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> DeskSettings:
        source = os.environ if env is None else env
        return cls(
            base=source.get("LLM_BASE", "").strip().rstrip("/"),
            model=source.get("LLM_MODEL", "").strip(),
            key=source.get("LLM_KEY", ""),
        )


def _unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    document: dict[str, Any] = {}
    for k, v in pairs:
        if k in document:
            raise ValueError("Ambiguous response")
        document[k] = v
    return document


class OpenAICompatibleClient:
    def __init__(
        self, settings: DeskSettings, *, transport: httpx.AsyncBaseTransport | None = None
    ):
        self._settings = settings
        self._transport = transport

    async def structured[T: BaseModel](self, *, prompt: str, evidence: str, schema: type[T]) -> T:
        headers = {"Authorization": f"Bearer {self._settings.key}"} if self._settings.key else {}
        payload = {
            "model": self._settings.model,
            "temperature": 0,
            "stream": False,
            "max_tokens": 900,
            "response_format": {"type": "json_object"},
            "messages": [
                {
                    "role": "system",
                    "content": prompt
                    + "\nReturn one JSON object matching this schema: "
                    + json.dumps(schema.model_json_schema(), sort_keys=True),
                },
                {"role": "user", "content": evidence},
            ],
        }
        async with httpx.AsyncClient(
            transport=self._transport,
            trust_env=False,
            follow_redirects=False,
            timeout=self._settings.timeout_s,
        ) as client:
            for delay in _RETRY_DELAYS:
                if delay:
                    await asyncio.sleep(delay)
                try:
                    async with asyncio.timeout(self._settings.timeout_s):
                        async with client.stream(
                            "POST",
                            self._settings.base.rstrip("/") + "/chat/completions",
                            headers=headers,
                            json=payload,
                        ) as response:
                            if response.status_code in _TRANSIENT_STATUS:
                                continue
                            if response.status_code != 200:
                                raise DeskClientError("Desk gateway refused the request")
                            body = bytearray()
                            async for chunk in response.aiter_bytes():
                                body.extend(chunk)
                                if len(body) > _MAX_RESPONSE_BYTES:
                                    raise DeskClientError("Desk gateway response exceeds the limit")
                    if self._settings.key and self._settings.key.encode() in body:
                        raise DeskClientError("Desk gateway response contained credentials")
                    value = self._decode(body, schema)
                    if self._settings.key and self._settings.key in value.model_dump_json():
                        raise DeskClientError("Desk gateway response contained credentials")
                    return value
                except (httpx.TimeoutException, httpx.NetworkError, TimeoutError):
                    continue
                except (httpx.HTTPError, ValueError):
                    raise DeskClientError("Desk gateway response unavailable") from None
        raise DeskClientError("Desk gateway unavailable after bounded retries")

    @staticmethod
    def _decode[T: BaseModel](body: bytearray, schema: type[T]) -> T:
        try:
            envelope = json.loads(body, object_pairs_hook=_unique)
            (choice,) = envelope["choices"]
            message = choice["message"]
            if (
                message.get("role") != "assistant"
                or choice.get("finish_reason") != "stop"
                or message.get("tool_calls")
                or message.get("function_call")
                or message.get("refusal")
                or not isinstance(content := message.get("content"), str)
            ):
                raise ValueError("Expected a complete data-only response")
            document = json.loads(content, object_pairs_hook=_unique)
            return schema.model_validate(document, strict=True)
        except (ValueError, TypeError, KeyError, AttributeError, RecursionError):
            raise DeskClientError("Desk gateway did not return the required JSON schema") from None
