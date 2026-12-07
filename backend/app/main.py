import sentry_sdk
import asyncio
import os
from contextlib import asynccontextmanager
from fastapi import FastAPI, Depends, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sentry_sdk.integrations.fastapi import FastApiIntegration
from sentry_sdk.integrations.sqlalchemy import SqlalchemyIntegration
from slowapi.middleware import SlowAPIMiddleware
from slowapi.errors import RateLimitExceeded
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from app.core.config import settings
from app.core.address_privacy import scrub_address_lookup
from app.core.security import get_current_user
from app.core.limiter import limiter
from app.core.exceptions import AppError, app_error_handler, validation_error_handler, unhandled_error_handler
from app.jobs.shift_completion import mark_shifts_completed
from app.jobs.push_delivery import deliver_worker_pushes
from app.jobs.trial_activation import request_due_trials
from app.jobs.founding_conversion import process_founding_conversions
from app.jobs.billing_finalization import finalize_due_billing_periods
from app.jobs.billing_period_recovery import recover_billing_periods
from app.jobs.billing_settlement import settle_billing_usage
from app.jobs.billing_webhooks import retry_billing_webhooks
from app.jobs.billing_notices import send_billing_trial_reminders

# Import models so SQLAlchemy knows they exist (DO NOT DELETE)
from app.models.organization import Organization             # noqa: F401
from app.models.person import Person                        # noqa: F401
from app.models.employment import Employment                 # noqa: F401
from app.models.leave_record import LeaveRecord             # noqa: F401
from app.models.admin_notification import Notification          # noqa: F401
from app.models.admin_notification import NotificationRead      # noqa: F401
from app.models.placement import Placement                      # noqa: F401
from app.models.placement import PlacementInterest              # noqa: F401

from app.api.api import router as api_router


# ─── Sentry ──────────────────────────────────────────────────────────────────
# Only initialises when a DSN is configured (production).
# before_send scrubs the request body so patient/client data never leaves
# the server — important for PIPEDA compliance.

def _scrub_pii(event, _hint):
    if "request" in event:
        event["request"].pop("data", None)
    return scrub_address_lookup(event)


if settings.backend_sentry_dsn:
    sentry_sdk.init(
        dsn=settings.backend_sentry_dsn,
        environment=settings.app_env,
        integrations=[
            FastApiIntegration(),
            SqlalchemyIntegration(),
        ],
        traces_sample_rate=0.2,
        send_default_pii=False,
        before_send=_scrub_pii,
        before_send_transaction=_scrub_pii,
    )


# ─── App ─────────────────────────────────────────────────────────────────────

scheduler = AsyncIOScheduler()


@asynccontextmanager
async def lifespan(_app: FastAPI):
    configuration_check = None
    if os.getenv("RAILWAY_ENVIRONMENT_NAME"):
        from app.services.billing_configuration import log_billing_configuration
        configuration_check = asyncio.create_task(asyncio.to_thread(log_billing_configuration))
    scheduler.add_job(mark_shifts_completed, "interval", minutes=15)
    scheduler.add_job(request_due_trials, "interval", minutes=15)
    scheduler.add_job(process_founding_conversions, "interval", minutes=15)
    scheduler.add_job(recover_billing_periods, "interval", minutes=15)
    scheduler.add_job(finalize_due_billing_periods, "interval", minutes=15)
    scheduler.add_job(settle_billing_usage, "interval", minutes=15)
    scheduler.add_job(retry_billing_webhooks, "interval", minutes=5)
    scheduler.add_job(send_billing_trial_reminders, "interval", minutes=15)
    scheduler.add_job(deliver_worker_pushes, "interval", seconds=30, max_instances=1, coalesce=True)
    scheduler.start()
    yield
    scheduler.shutdown()
    if configuration_check:
        await configuration_check


async def rate_limit_exceeded_handler(_request: Request, exc: RateLimitExceeded) -> JSONResponse:
    return JSONResponse(
        status_code=429,
        headers={"Retry-After": str(exc.retry_after)},
        content={
            "error": {
                "code": "RATE_LIMIT_EXCEEDED",
                "message": f"Too many requests. Retry after {exc.retry_after} second(s).",
                "details": None,
            }
        },
    )


app = FastAPI(lifespan=lifespan, redirect_slashes=False)

app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:5173",
        "http://127.0.0.1:5173",
        "https://homecare-app-production-admin-frontend.vercel.app",
        "https://www.careharbor.online",
        "https://careharbor.online",
        "https://staging.careharbor.online",
        "https://homecare-app-git-staging-fumezs-projects.vercel.app",
    ],
    allow_origin_regex=r"https://homecare(?:-app)?-[a-z0-9-]+-fumezs-projects\.vercel\.app",
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type", "Accept"],
)

app.add_exception_handler(RateLimitExceeded, rate_limit_exceeded_handler)
app.add_exception_handler(AppError, app_error_handler)
app.add_exception_handler(RequestValidationError, validation_error_handler)
app.add_exception_handler(Exception, unhandled_error_handler)

app.include_router(api_router)


@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/api/me")
def view_my_profile(current_user=Depends(get_current_user)):
    return {
        "message": "Welcome back! The Bouncer let you in.",
        "user_id": current_user.id,
        "email": current_user.email,
    }
