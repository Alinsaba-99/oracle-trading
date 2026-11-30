"""Read-only report generation on explicitly submitted evidence (no side effects)."""

from fastapi import APIRouter, Depends, HTTPException

from apps.api.auth import require_permission
from desk_analysts.analysts import DeskEvidence
from desk_analysts.client import DeskClientError, DeskSettings, OpenAICompatibleClient
from desk_analysts.synthesizer import DeskReport, synthesize

router = APIRouter(prefix="/desk", tags=["desk"])


@router.post(
    "/report", dependencies=[Depends(require_permission("desk", "read", allow_keyless_dev=False))]
)
async def report(evidence: DeskEvidence) -> DeskReport:
    try:
        client = OpenAICompatibleClient(DeskSettings.from_env())
    except DeskClientError:
        raise HTTPException(503, "Desk gateway is not configured") from None
    return await synthesize(evidence, client)
