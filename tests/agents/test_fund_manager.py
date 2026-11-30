"""Tests for the structured LLM fund manager boundary."""

import json
from datetime import UTC, datetime, timedelta

import pytest
from pydantic import BaseModel

from agents.committee import (
    CommitteeTrigger,
    FundManagerResponse,
    LLMFundManager,
    PositionTarget,
    TradingMode,
)


class FakeLLM:
    model_name = "fake/fund-manager"

    def __init__(self, response: FundManagerResponse) -> None:
        self.response = response
        self.user_prompt = ""

    async def structured_call(
        self,
        system_prompt: str,
        user_prompt: str,
        response_model: type[BaseModel],
        temperature: float = 0.1,
        timeout_s: float = 30.0,
    ) -> BaseModel:
        _ = system_prompt, response_model, temperature, timeout_s
        self.user_prompt = user_prompt
        return self.response

    async def count_tokens(self, text: str) -> int:
        return len(text)


@pytest.mark.asyncio
async def test_fund_manager_creates_auditable_portfolio_plan() -> None:
    response = FundManagerResponse(
        objective="increase exposure selectively",
        portfolio_thesis="risk appetite improved",
        targets=[
            PositionTarget(
                instrument_id="MES",
                target_contracts=2,
                confidence=0.72,
                thesis="equity index trend confirmed",
                time_horizon="4h",
                evidence_ids=["technical-1"],
            )
        ],
    )
    llm = FakeLLM(response)
    manager = LLMFundManager(llm)  # type: ignore[arg-type]
    now = datetime(2026, 7, 18, 12, tzinfo=UTC)

    reports = [{"source": "technical", "evidence_id": "technical-1", "signal": "buy"}]
    plan = await manager.decide(
        mode=TradingMode.PAPER,
        trigger=CommitteeTrigger.REBALANCE,
        current_positions={"MES": 1},
        analyst_reports=reports,
        constraints={"max_contracts": 3},
        now=now,
    )

    assert plan.targets[0].target_contracts == 2
    assert plan.targets[0].evidence_ids == ["technical-1"]
    assert plan.agents_contributing == ["technical"]
    assert plan.expires_at == now + timedelta(minutes=15)
    assert plan.model == "fake/fund-manager"
    assert plan.prompt_version == "fund-manager-v2"
    payload = json.loads(llm.user_prompt)
    assert payload["analyst_reports"] == reports
    assert payload["constraints"] == {"max_contracts": 3}
    assert "opportunity_observations" not in payload


@pytest.mark.asyncio
async def test_fund_manager_can_choose_flat_portfolio() -> None:
    llm = FakeLLM(
        FundManagerResponse(
            objective="preserve capital",
            portfolio_thesis="evidence is conflicting",
            targets=[],
            cash_buffer_pct=1.0,
        )
    )
    plan = await LLMFundManager(llm).decide(  # type: ignore[arg-type]
        mode=TradingMode.SHADOW,
        trigger=CommitteeTrigger.RISK_ALERT,
        current_positions={},
        analyst_reports=[],
    )

    assert plan.targets == []
    assert plan.cash_buffer_pct == 1.0
