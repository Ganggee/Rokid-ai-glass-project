"""Drug permit information (MFDS) for registered products. Read-only; no dosing or medicine selection."""
from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from ..deps import require_token
from ..schemas import ErrorResponse
from ..services import drug_info

router = APIRouter(prefix="/api/v1/drugs", tags=["drugs"], dependencies=[Depends(require_token)],
                   responses={401: {"model": ErrorResponse}})


@router.get("")
def list_drugs():
    """Registered drug permit rows with their MFDS source and check date."""
    return {"items": [drug_info.public(r) for r in drug_info.rows()]}


@router.get("/lookup")
def lookup(q: str = Query(..., min_length=1, max_length=200)):
    """Answer for a spoken/typed question that names a registered product ('스티렌정 성분 알려줘')."""
    return drug_info.answer(q)
