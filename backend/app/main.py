from asyncio import CancelledError, Event, create_task
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, nullcontext, suppress

from fastapi import FastAPI, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.middleware.trustedhost import TrustedHostMiddleware
from starlette.middleware.base import RequestResponseEndpoint

from app.admin import setup_admin
from app.api.health import router as health_router
from app.api.router import api_router
from app.core.config import Settings, get_settings
from app.core.errors import error_response, register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import (
    AdminOriginMiddleware,
    HomeworkBodyLimitMiddleware,
    SecurityHeadersMiddleware,
)
from app.core.security_events import SecurityEventsMiddleware
from app.db.session import engine
from app.db.worker_lease import production_worker
from app.schemas.error import ErrorResponse
from app.services.security_alerts import SecurityAlerts


@asynccontextmanager
async def lifespan(application: FastAPI) -> AsyncIterator[None]:
    lease = production_worker(engine) if application.state.production else nullcontext()
    try:
        async with lease as available:
            application.state.worker_available = available
            worker = create_task(application.state.security_alerts.deliver())
            try:
                yield
            finally:
                worker.cancel()
                with suppress(CancelledError):
                    await worker
    finally:
        await engine.dispose()


def create_app(settings: Settings | None = None) -> FastAPI:
    resolved_settings = settings or get_settings()
    configure_logging(
        resolved_settings.log_level, production=resolved_settings.app_env == "production"
    )

    expose_api_docs = resolved_settings.app_env != "production"
    application = FastAPI(
        title=resolved_settings.app_name,
        version="0.1.0",
        docs_url="/api/docs" if expose_api_docs else None,
        redoc_url="/api/redoc" if expose_api_docs else None,
        openapi_url="/api/openapi.json" if expose_api_docs else None,
        responses={
            400: {"model": ErrorResponse, "description": "Invalid request semantics"},
            401: {"model": ErrorResponse, "description": "Authentication required"},
            403: {"model": ErrorResponse, "description": "Operation forbidden"},
            404: {"model": ErrorResponse, "description": "Resource not found"},
            422: {"model": ErrorResponse, "description": "Request validation failed"},
            500: {"model": ErrorResponse, "description": "Unexpected server error"},
        },
        lifespan=lifespan,
    )

    application.state.production = not expose_api_docs
    if application.state.production:
        application.state.worker_available = Event()

        @application.middleware("http")
        async def reject_without_worker_lease(
            request: Request, call_next: RequestResponseEndpoint,
        ) -> Response:
            if not request.app.state.worker_available.is_set():
                return error_response(
                    status_code=503, code="service_unavailable",
                    message="Сервис временно недоступен.",
                )
            return await call_next(request)

    application.add_middleware(
        HomeworkBodyLimitMiddleware, api_prefix=resolved_settings.api_v1_prefix
    )
    application.add_middleware(AdminOriginMiddleware)
    application.add_middleware(
        TrustedHostMiddleware,
        allowed_hosts=resolved_settings.trusted_hosts,
    )
    application.add_middleware(
        CORSMiddleware,
        allow_origins=resolved_settings.cors_origin_strings,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=[
            "Authorization", "Content-Type", "Idempotency-Key", resolved_settings.csrf_header_name
        ],
        expose_headers=["Retry-After", "X-Resend-After"],
        allow_private_network=resolved_settings.allow_private_network_cors,
    )
    application.add_middleware(
        SecurityHeadersMiddleware,
        enable_hsts=resolved_settings.enable_hsts,
    )

    alerts = SecurityAlerts(resolved_settings)
    application.state.security_alerts = alerts
    application.add_middleware(
        SecurityEventsMiddleware,
        api_prefix=resolved_settings.api_v1_prefix,
        key=resolved_settings.rate_limit_hmac_key.get_secret_value().encode(),
        alert=alerts.enqueue,
    )
    register_exception_handlers(application)
    application.include_router(health_router)
    application.include_router(api_router, prefix=resolved_settings.api_v1_prefix)
    application.state.admin = setup_admin(application)
    return application


app = create_app()

