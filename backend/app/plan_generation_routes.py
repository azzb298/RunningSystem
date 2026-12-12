"""HTTP surface for persistent plan generation/adjustment (DEV-E02).

Every E02 endpoint is gated by the ``plan_generation`` capability (plus
``run_feedback`` for adjustments), which is disabled by default and always off
in ``free_run``. POSTs only persist job rows; no external model or embedding
call ever happens in the request path. The worker
(``python -m app.plan_generation_worker``) performs all network work, so the
app can restart with pending jobs intact.
"""

from uuid import UUID

from fastapi import APIRouter, Request
from sqlalchemy import select

from app import plan_generation
from app.auth import DB, Student
from app.catalog import Limit, Offset, page
from app.errors import ApiError
from app.plan_generation import (
    AdjustAcceptInput,
    CleanConfirmInput,
    PlanAdjustInput,
    PlanGenerateInput,
    RejectInput,
)

router = APIRouter(prefix="/api/v1")


def enabled_gate(request: Request, *, adjust: bool = False):
    """409 when the capability is off; returns the effective settings."""

    from app.capabilities import capabilities

    settings = request.app.state.settings
    features = capabilities(settings)["features"]
    if not features.get("plan_generation"):
        raise ApiError(409, "MODULE_NOT_ENABLED", "计划生成尚未开放")
    if adjust and not features.get("run_feedback"):
        raise ApiError(409, "MODULE_NOT_ENABLED", "跑步反馈尚未开放")
    return settings


def e02_router() -> APIRouter:
    router = APIRouter(prefix="/api/v1")

    @router.post("/me/personal-plans:generate", status_code=202)
    def generate(
        payload: PlanGenerateInput, request: Request, db: DB, user: Student
    ):
        settings = enabled_gate(request)
        return plan_generation.generate(db, user, settings, payload)

    @router.post("/me/personal-plans/{plan_id}/adjustments", status_code=202)
    def adjustments(
        plan_id: UUID,
        payload: PlanAdjustInput,
        request: Request,
        db: DB,
        user: Student,
    ):
        settings = enabled_gate(request, adjust=True)
        return plan_generation.adjust(db, user, settings, plan_id, payload)

    @router.post("/me/personal-plans/{plan_id}/confirm")
    def confirm(
        plan_id: UUID, payload: CleanConfirmInput, request: Request, db: DB,
        user: Student,
    ):
        enabled_gate(request)
        return plan_generation.confirm_initial(db, user, plan_id, payload)

    @router.post("/me/plan-adjustments/{job_id}/accept")
    def accept(
        job_id: UUID, payload: AdjustAcceptInput, request: Request, db: DB,
        user: Student,
    ):
        enabled_gate(request, adjust=True)
        return plan_generation.accept_adjustment(db, user, job_id, payload)

    @router.post("/me/plan-adjustments/{job_id}/reject")
    def reject(
        job_id: UUID, payload: RejectInput, request: Request, db: DB,
        user: Student,
    ):
        enabled_gate(request, adjust=True)
        return plan_generation.reject_adjustment(db, user, job_id, payload)

    @router.get("/me/assistant-jobs/{job_id}")
    def job(job_id: UUID, request: Request, db: DB, user: Student):
        enabled_gate(request)
        return plan_generation.job_view(db, user, job_id)

    @router.get("/me/assistant-jobs")
    def jobs(
        request: Request,
        db: DB,
        user: Student,
        limit: Limit = 50,
        offset: Offset = 0,
    ):
        """Owned job list for later UI; paginated, private, gated."""
        from app.models import PlanGenerationJob

        enabled_gate(request)
        query = (
            select(PlanGenerationJob)
            .where(PlanGenerationJob.user_id == user.id)
            .order_by(PlanGenerationJob.created_at.desc(), PlanGenerationJob.id)
        )
        return page(
            db,
            query,
            lambda row: plan_generation.job_json(
                row, include_result=row.state in ("ready", "rejected", "accepted")
            ),
            limit,
            offset,
        )

    return router


def register(app) -> None:
    """Attach the E02 router and expose gated plan detail/list overrides."""

    app.include_router(e02_router())


__all__ = ["router", "register", "enabled_gate"]
