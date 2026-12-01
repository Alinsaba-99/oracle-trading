"""Local synthesis produces a report and research questions, never position targets."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, field_validator

from desk_analysts.analysts import AnalystReport, DeskEvidence, Perspective, analyze_desk
from desk_analysts.client import OpenAICompatibleClient


class ResearchProposal(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    kind: Literal["CHECK_EVIDENCE", "REVIEW_LIMITATIONS"]
    perspective: Perspective
    executable: Literal[False] = False

    @field_validator("executable", mode="before")
    @classmethod
    def deny_execution(cls, value: object) -> bool:
        if value is not False:
            raise ValueError("Desk proposals cannot be executed")
        return False


class DeskReport(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    schema_version: Literal["oracle.desk.v1"] = "oracle.desk.v1"
    instrument: str
    reports: tuple[AnalystReport, ...]
    summary: str | None
    proposals: tuple[ResearchProposal, ...]


async def synthesize(evidence: DeskEvidence, client: OpenAICompatibleClient) -> DeskReport:
    reports = await analyze_desk(evidence, client)
    observed = sum(report.status == "observed" for report in reports)
    summary = (
        f"{observed} of {len(reports)} perspectives returned observations." if observed else None
    )
    proposals = tuple(
        ResearchProposal(
            kind="REVIEW_LIMITATIONS" if report.finding else "CHECK_EVIDENCE",
            perspective=report.perspective,
        )
        for report in reports
        if report.caveat or report.finding is None
    )
    return DeskReport(
        instrument=evidence.instrument, reports=reports, summary=summary, proposals=proposals
    )
