"""Immutable, research-only configuration for the prop execution and economics layers."""

from __future__ import annotations

from pathlib import Path
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

DrawdownMode = Literal["static", "trailing_eod"]
QualifyingDayBasis = Literal["profitable_day", "trade_opened"]


def _omit_if_unspecified(value: object) -> bool:
    return value is None


class _FrozenProfile(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", allow_inf_nan=False)


class ChallengeStep(_FrozenProfile):
    profit_target: float = Field(gt=0)
    daily_dd_limit: float = Field(gt=0, lt=1)
    max_dd_limit: float = Field(gt=0, lt=1)
    max_dd_mode: DrawdownMode
    consistency_best_day_cap: float | None = Field(default=None, gt=0, le=1)
    qualifying_days_required: int = Field(default=0, ge=0)
    qualifying_min_notional_pct: float = Field(default=0.05, ge=0, le=1)
    qualifying_min_abs_pnl_on_notional: float = Field(default=0.01, ge=0)
    max_days: int = Field(default=365, ge=1)
    # Contract metadata for FX profiles, not consumed by Hyro's closed-trade replay.
    qualifying_day_basis: QualifyingDayBasis | None = Field(
        default=None, exclude_if=_omit_if_unspecified
    )
    # Fraction of the phase's initial balance, not the day's opening equity.
    qualifying_min_daily_return_pct: float | None = Field(
        default=None, gt=0, exclude_if=_omit_if_unspecified
    )

    @model_validator(mode="after")
    def _check_days(self) -> Self:
        if self.qualifying_days_required > self.max_days:
            raise ValueError("qualifying days cannot exceed the step duration")
        if (self.qualifying_day_basis == "profitable_day") != (
            self.qualifying_min_daily_return_pct is not None
        ):
            raise ValueError("profitable-day rules require a minimum daily return and vice versa")
        return self


class FundedRules(_FrozenProfile):
    daily_dd_limit: float = Field(gt=0, lt=1)
    max_dd_limit: float = Field(gt=0, lt=1)
    max_dd_mode: DrawdownMode
    max_open_notional_mult: float = Field(default=2.0, gt=0)
    max_margin_pct: float = Field(default=0.25, gt=0, le=1)
    # Baseline isolated-margin conversion for the daily replay. Not venue metadata.
    margin_leverage: float = Field(default=10.0, ge=1)
    payout_cap_pct: float = Field(default=0.05, gt=0, le=1)
    auto_harvest_trigger_pct: float = Field(default=0.0485, gt=0, le=1)
    funded_dd_throttle_trigger: float = Field(default=0.04, gt=0, lt=1)
    funded_dd_throttle_scale: float = Field(default=0.50, gt=0, le=1)
    funded_dd_throttle_release: float = Field(default=0.02, ge=0, lt=1)

    @model_validator(mode="after")
    def _check_throttle(self) -> Self:
        if self.funded_dd_throttle_release >= self.funded_dd_throttle_trigger:
            raise ValueError("funded throttle release must lie below its trigger")
        return self


class CrashCooldown(_FrozenProfile):
    trailing_return_limit: float = Field(default=-0.30, gt=-1, lt=0)
    bars_4h: int = Field(default=42, ge=1)


class Guardrails(_FrozenProfile):
    max_single_weight: float = Field(default=0.06, gt=0, le=1)
    max_single_daily_vol_contrib: float = Field(default=0.004, gt=0)
    single_asset_crash_cooldown: CrashCooldown = Field(default_factory=CrashCooldown)
    soft_daily_stop: float = Field(default=0.025, gt=0, lt=1)
    daily_reset_utc_hour: int = Field(default=0, ge=0, lt=24)
    use_1h_intrabar_worst_case: bool = True


class MonteCarloRules(_FrozenProfile):
    method: Literal["stationary_block_bootstrap"] = "stationary_block_bootstrap"
    n_paths: int = Field(default=10_000, ge=1)
    mean_block_days: float = Field(default=8, ge=1)
    seed: int = Field(default=42, ge=0)
    haircuts: tuple[float, ...] = Field(default=(0.0, 0.20, 0.30, 0.40), min_length=1)
    horizon_days: int = Field(default=365, ge=1, le=365)

    @model_validator(mode="after")
    def _check_haircuts(self) -> Self:
        if any(not 0 <= cut <= 1 for cut in self.haircuts) or len(set(self.haircuts)) != len(
            self.haircuts
        ):
            raise ValueError("haircuts must be distinct fractions in [0, 1]")
        return self


class PropProfile(_FrozenProfile):
    profile_id: str = Field(pattern=r"^[a-z0-9_\-]+$")
    terms_note: str = "Research baseline; edit the JSON to reflect the actual contract."
    account_size_usd: float = Field(gt=0)
    challenge_fee_usd: float = Field(ge=0)
    activation_fee_usd: float = Field(default=0.0, ge=0)
    fee_refunded_on_first_payout: bool
    payout_split: float = Field(gt=0, le=1)
    min_payout_usd: float = Field(ge=0)
    min_order_notional_usd: float = Field(default=10.0, ge=0)
    steps: tuple[ChallengeStep, ...] = Field(min_length=1, max_length=2)
    funded: FundedRules
    guardrails: Guardrails = Field(default_factory=Guardrails)
    monte_carlo: MonteCarloRules = Field(default_factory=MonteCarloRules)
    # Contract metadata only; None leaves the HyroTrader models unchanged.
    allow_overnight_holding: bool | None = Field(default=None, exclude_if=_omit_if_unspecified)
    allow_weekend_holding: bool | None = Field(default=None, exclude_if=_omit_if_unspecified)


def load_prop_profile(path: Path) -> PropProfile:
    return PropProfile.model_validate_json(path.read_bytes())
