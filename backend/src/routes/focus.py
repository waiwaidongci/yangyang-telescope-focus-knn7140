from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Header

from src.cache import write_allowed
from src.enums import Role
from src.errors import Problem
from src.principal import current_user, require
from src.schemas import focus
from src.services import focus as service


router = APIRouter(prefix="/runs/{run_id}/focus-plan", tags=["Focus plan"])


@router.get("")
def read_plan(run_id: UUID, _user=Depends(current_user)):
    """Read the announcement-order plan and its read-back scale and error basis."""
    return service.plan(run_id)


@router.post("/confirmations", status_code=201)
def confirm(
    run_id: UUID,
    data: focus.ConfirmationInput,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"focus:{user['id']}", 40):
        raise Problem(429, "focus_limited", "Focus-plan update quota reached.")
    return service.record_confirmation(run_id, data, user["id"])


@router.post("/late-reports", status_code=201)
def late_report(
    run_id: UUID,
    data: focus.LateReportInput,
    user=Depends(require(Role.ANALYST)),
):
    if not write_allowed(f"focus:{user['id']}", 40):
        raise Problem(429, "focus_limited", "Focus-plan update quota reached.")
    return service.record_late_report(run_id, data, user["id"])


@router.post("/scan-receipts", status_code=201)
def scan_receipt(
    run_id: UUID,
    data: focus.ScanReceiptInput,
    receipt_id: Annotated[str, Header(alias="Idempotency-Key", min_length=1, max_length=96)],
    user=Depends(require(Role.ANALYST)),
):
    """Record a completed focus scan. Retried keys do not advance the plan."""
    if not write_allowed(f"focus:{user['id']}", 40):
        raise Problem(429, "focus_limited", "Focus-plan update quota reached.")
    return service.record_scan_receipt(run_id, data, user["id"], receipt_id)
