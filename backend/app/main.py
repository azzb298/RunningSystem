import logging
from threading import Lock
from uuid import UUID, uuid4

import psycopg
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app import (
    assistant,
    auth,
    campus_publish,
    catalog,
    management,
    organization,
    personal_plans,
    pets,
    runs,
)
from app.config import Settings
from app.errors import ApiError


def core_run_feedback_enabled(config) -> bool:
    """Effective ``run_feedback`` capability (core stage only, no legacy)."""

    from app.capabilities import capabilities

    if config.release_stage != "core":
        return False
    return bool(capabilities(config)["features"].get("run_feedback"))


def create_app(settings: Settings | None = None) -> FastAPI:
    config = settings or Settings()
    app = FastAPI(title="跨校园跑步智能助手", version="0.2.0")
    app.state.settings, app.state.engine = config, None
    app.state.engine_lock = Lock()
    app.add_middleware(
        CORSMiddleware,
        allow_origins=config.allowed_origins,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "Idempotency-Key",
            "X-Request-ID",
        ],
    )

    @app.middleware("http")
    async def request_id(request: Request, call_next):
        try:
            identifier = str(UUID(request.headers.get("X-Request-ID", "")))
        except ValueError:
            identifier = str(uuid4())
        request.state.request_id = identifier
        path = request.url.path.removeprefix("/api/v1")
        if config.release_stage == "free_run" and (
            path.startswith(
                (
                    "/assistant/",
                    "/fortune/",
                    "/me/plans",
                    "/me/personal-plans",
                    "/me/personal-plan-items",
                    "/me/daily-fortune",
                    "/me/assistant-jobs",
                    "/me/plan-adjustments",
                    "/campus-plans",
                    "/admin/campus-plans",
                )
            )
            or (path.startswith("/runs/") and path.endswith(("/analysis", "/feedback")))
            or path == "/me/task-progress"
        ):
            response = JSONResponse(
                {
                    "error": {
                        "code": "MODULE_NOT_ENABLED",
                        "message": "当前版本仅开放自由跑及公共记录",
                        "request_id": identifier,
                        "details": None,
                    }
                },
                409,
            )
            response.headers["X-Request-ID"] = identifier
            return response
        if config.release_stage == "core" and (
            path.startswith(("/assistant/", "/fortune/"))
            or (path.startswith("/runs/") and path.endswith("/analysis"))
            or (
                path.startswith("/runs/")
                and path.endswith("/feedback")
                and not core_run_feedback_enabled(config)
            )
        ):
            return JSONResponse(
                {
                    "error": {
                        "code": "MODULE_NOT_ENABLED",
                        "message": "智能助手尚未接入",
                        "request_id": identifier,
                        "details": None,
                    }
                },
                409,
            )
        response = await call_next(request)
        response.headers["X-Request-ID"] = identifier
        return response

    def failure(request, status, code, message, details=None):
        return JSONResponse(
            {
                "error": {
                    "code": code,
                    "message": message,
                    "request_id": request.state.request_id,
                    "details": details,
                }
            },
            status,
        )

    @app.exception_handler(ApiError)
    async def api_failure(request, error):
        return failure(request, error.status, error.code, error.message, error.details)

    @app.exception_handler(RequestValidationError)
    async def validation_failure(request, error):
        details = [
            {"location": list(e["loc"]), "type": e["type"]} for e in error.errors()
        ]
        return failure(
            request, 422, "VALIDATION_ERROR", "请求字段或单位不符合约定", details
        )

    @app.exception_handler(IntegrityError)
    async def conflict(request, error):
        return failure(
            request, 409, "DATABASE_CONFLICT", "数据冲突，请读取当前状态后重试"
        )

    @app.exception_handler(SQLAlchemyError)
    async def unavailable(request, error):
        return failure(request, 503, "DATABASE_UNAVAILABLE", "数据库暂不可用")

    app.include_router(auth.router)
    app.include_router(catalog.router)
    app.include_router(campus_publish.router)
    from app import campus_drafts, management_queries, marks

    app.include_router(campus_drafts.router)
    app.include_router(marks.router)
    app.include_router(management_queries.router)
    app.include_router(runs.router)
    app.include_router(assistant.router)
    app.include_router(management.router)
    app.include_router(organization.router)
    app.include_router(pets.router)
    app.include_router(personal_plans.router)
    from app import daily_fortune

    app.include_router(daily_fortune.router)
    from app import plan_generation_routes

    plan_generation_routes.register(app)

    @app.get("/api/v1/capabilities")
    def capabilities_endpoint():
        from app.capabilities import capabilities as compute

        return compute(config)

    @app.get("/api/v1/health/live")
    def live() -> dict:
        return {
            "status": "ok",
            "stage": "M2",
            "environment": config.app_env,
            "auth_mode": config.auth_mode,
            "llm_provider": config.llm_provider,
            "background_recording": False,
        }

    @app.get("/api/v1/health/ready")
    def ready() -> JSONResponse:
        if not config.database_url:
            return JSONResponse(
                {"status": "not_ready", "database": "unconfigured"}, 503
            )
        try:
            with psycopg.connect(config.database_url, connect_timeout=3) as conn:
                conn.execute("SELECT 1").fetchone()
        except psycopg.Error:
            # Never log DSN, credentials, or raw exception messages.
            logging.getLogger(__name__).warning("database_readiness_failed")
            return JSONResponse({"status": "not_ready", "database": "unavailable"}, 503)
        return JSONResponse({"status": "ok", "database": "connected"})

    return app


app = create_app()
