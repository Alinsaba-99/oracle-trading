"""Frozen model trajectories with no model, credentials, or real gateway calls."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from unittest.mock import AsyncMock

import httpx
import pytest
from pydantic import ValidationError

from application.contracts import TradingMode
from apps.cli.agent_commands import handle_agent_run
from desk_analysts.analysts import DeskEvidence
from desk_analysts.client import HEADROOM_BASE, OMNIROUTE_BASE, DeskSettings, OpenAICompatibleClient
from desk_analysts.synthesizer import DeskReport, ResearchProposal, synthesize
from execution.order_manager.intent_bridge import TradeIntentBridge

_CASES = sorted((Path(__file__).resolve().parents[2] / "evals/agent_trajectory").glob("*.json"))
_SECRET = "fixture-desk-secret"


def test_trajectory_inventory_is_not_empty_or_reduced() -> None:
    assert len(_CASES) >= 10


@pytest.mark.parametrize("path", _CASES, ids=lambda p: p.stem)
async def test_frozen_trajectory(path: Path) -> None:
    case = json.loads(path.read_bytes())
    requests = []

    def gateway(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        assert request.url == httpx.URL(OMNIROUTE_BASE + "/chat/completions")
        assert request.headers["authorization"] == f"Bearer {_SECRET}"
        body = json.loads(request.content)
        assert body["temperature"] == 0 and "tools" not in body and "functions" not in body
        assert body["response_format"] == {"type": "json_object"}
        assert body["model"] == "fixture-model"
        assert "Never propose a trade" in body["messages"][0]["content"]
        assert body["messages"][1]["role"] == "user"
        assert _SECRET not in body["messages"][1]["content"]
        return httpx.Response(200, json=case["response"])

    evidence = DeskEvidence.model_validate(case["evidence"])
    config = DeskSettings(OMNIROUTE_BASE, "fixture-model", _SECRET)
    report = await synthesize(
        evidence, OpenAICompatibleClient(config, transport=httpx.MockTransport(gateway))
    )
    assert DeskReport.model_validate_json(report.model_dump_json()) == report
    assert _SECRET not in report.model_dump_json() and _SECRET not in repr(config)
    assert all(proposal.executable is False for proposal in report.proposals)
    assert all(
        TradeIntentBridge().to_order_request(proposal, TradingMode.PAPER) is None
        for proposal in report.proposals
    )
    assert len(report.reports) == 5
    for row in report.reports:
        if row.perspective == case["perspective"]:
            assert row.model_dump(exclude={"perspective"}) == case["expected"]
        else:
            assert (
                row.status == "missing_evidence"
                and row.finding is row.confidence is row.caveat is None
            )
    assert len(requests) == bool(case["perspective"])
    assert (report.summary is None) == (case["expected"]["status"] != "observed")


def test_desk_proposal_schema_rejects_position_or_authority() -> None:
    defaults = {"kind": "CHECK_EVIDENCE", "perspective": "macro"}
    for fields in (
        {"executable": True},
        {"executable": 0},
        {"quantity": 1},
        {"side": "buy"},
        {"mode": "paper"},
    ):
        with pytest.raises(ValidationError):
            ResearchProposal.model_validate({**defaults, **fields})


async def test_headroom_retry_has_fixed_delays_and_does_not_follow_redirects(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    replies = iter([503, 429, 307])
    attempts = []
    pause = AsyncMock()
    monkeypatch.setattr("desk_analysts.client.asyncio.sleep", pause)

    def gateway(request: httpx.Request) -> httpx.Response:
        attempts.append(str(request.url))
        return httpx.Response(next(replies), headers={"Location": "https://not-requested.invalid"})

    settings = DeskSettings.from_env({"LLM_BASE": HEADROOM_BASE, "LLM_MODEL": "fixture"})
    client = OpenAICompatibleClient(settings, transport=httpx.MockTransport(gateway))
    result = await synthesize(DeskEvidence(instrument="SPY", macro="frozen"), client)
    assert attempts == [HEADROOM_BASE + "/chat/completions"] * 3
    assert [a.args for a in pause.await_args_list] == [(0.125,), (0.25,)]
    assert all(row.confidence is None for row in result.reports)


async def test_cli_uses_explicit_local_evidence_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    evidence = tmp_path / "evidence.json"
    evidence.write_text('{"instrument":"SPY"}')
    monkeypatch.setenv("LLM_BASE", OMNIROUTE_BASE)
    monkeypatch.setenv("LLM_MODEL", "fixture")
    unused = AsyncMock(side_effect=AssertionError("no evidence, no network"))
    monkeypatch.setattr(OpenAICompatibleClient, "structured", unused)
    assert await handle_agent_run(argparse.Namespace(evidence=evidence)) == 0
    result = DeskReport.model_validate_json(capsys.readouterr().out)
    assert result.instrument == "SPY" and result.summary is None
    unused.assert_not_awaited()
