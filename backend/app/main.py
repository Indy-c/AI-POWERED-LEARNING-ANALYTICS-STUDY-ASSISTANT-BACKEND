import json
import logging

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from google.genai.errors import APIError
from app.core.config import settings
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIMiddleware
from slowapi import _rate_limit_exceeded_handler

from app.domains.users.router import router as users_router
from app.domains.auth.router import router as auth_router
from app.domains.documents.router import router as documents_router
from app.domains.ai_generation.router import router as ai_generation_router
from app.domains.quizzes.router import router as quizzes_router
from app.domains.flashcards.router import router as flashcards_router
from app.domains.analytics.router import router as analytics_router
from app.domains.roadmap.router import router as roadmap_router
from app.domains.study.router import router as study_router
from app.domains.study.planning import router as planning_router
from app.domains.tutor.router import router as tutor_router
from app.domains.admin.router import router as admin_router
from app.core.rate_limit import limiter
from app.core.access_logging import RedactGoogleCallbackQuery
from app.shared.account_reset import approved_maintenance_target

app = FastAPI(title = settings.app_name, description = "API for AI Learning Assistant", version = "1.0.0")
logger = logging.getLogger(__name__)
logging.getLogger("uvicorn.access").addFilter(RedactGoogleCallbackQuery())


def _gemini_bad_request_hint(message: object) -> str:
    # Provider messages can contain request data; log only a known diagnostic label.
    message = message.casefold() if isinstance(message, str) else ""
    hints = (
        ("response_schema", ("response schema", "response_schema", "response_json_schema", "schema in generationconfig")),
        ("api_key", ("api key", "api_key")),
        ("location", ("user location", "location is not supported", "not available in your country")),
        ("billing", ("billing", "free tier")),
        ("input_size", ("input token", "context length", "payload size")),
        ("generation_config", ("generation_config", "generationconfig")),
    )
    return next((label for label, markers in hints if any(marker in message for marker in markers)), "unclassified")


@app.exception_handler(APIError)
async def handle_generation_error(request: Request, exc: APIError) -> JSONResponse:
    if exc.code == 400:
        status = exc.status if exc.status in ("INVALID_ARGUMENT", "FAILED_PRECONDITION", "OUT_OF_RANGE") else "unknown"
        logger.warning(
            "Gemini request failed with status 400: operation=%s model=%r provider_status=%s reason=%s",
            getattr(request.scope.get("route"), "name", "unknown"),
            settings.gemini_model,
            status,
            _gemini_bad_request_hint(exc.message),
        )
    else:
        logger.warning("Gemini request failed with status %s", exc.code)
    if exc.code == 429:
        return JSONResponse(status_code=429, content={"detail": "You've reached the generation limit. Try again later."})
    return JSONResponse(status_code=502, content={"detail": "Generation is temporarily unavailable. Please try again."})

@app.exception_handler(RequestValidationError)
async def handle_request_validation_error(
    request: Request, exc: RequestValidationError
):
    route_path = getattr(request.scope.get("route"), "path", None)

    if route_path in {
        "/users/register",
        "/auth/login",
        "/auth/register/start",
        "/auth/password/reset/start",
        "/auth/password/reset/finish",
        "/users/me/password",
        "/users/me/google/start",
        "/users/me/google/finish",
        "/auth/google/finish",
    }:
        return JSONResponse(
            status_code=422,
            content={
                "detail": {
                    "code": "invalid_request",
                    "message": "Check the required fields and try again.",
                }
            },
        )

    return await request_validation_exception_handler(request, exc)

@app.exception_handler(RateLimitExceeded)
def handle_rate_limit(request: Request, exc: RateLimitExceeded) -> JSONResponse:
    response = _rate_limit_exceeded_handler(request, exc)
    content = json.loads(response.body)
    content["detail"] = "Too many requests. Please try again later."
    headers = {key: value for key, value in response.headers.items() if key != "content-length"}
    return JSONResponse(content=content, status_code=response.status_code, headers=headers)


@app.middleware("http")
async def account_reset_gate(request: Request, call_next):
    if (settings.account_reset_maintenance and request.method != "OPTIONS"
            and request.url.path not in {"/healthz", "/"}):
        return JSONResponse(status_code=503, content={"detail": "StudyPilot is undergoing maintenance."})
    return await call_next(request)


# Allow frontend apps to call this API from a browser
app.add_middleware(
    CORSMiddleware,
    allow_origins=[origin for origin in settings.frontend_cors_origins if origin != "*"],
    allow_credentials = True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Register rate limiting support
app.state.limiter = limiter
app.add_middleware(SlowAPIMiddleware)

@app.get("/")
@limiter.limit("10/minute")  # Example: limit to 10 requests per minute per IP
def health_check(request: Request):
    return {"message": f"{settings.app_name} is running!", "status": "healthy"}

@app.get("/healthz")
def render_health_check():
    target = approved_maintenance_target()
    return {"status": "healthy", **({"account_reset_target": target} if target else {})}

# Register domain routers
app.include_router(users_router)
# Register authentication routes
app.include_router(auth_router)
# Register document routes
app.include_router(documents_router)
# Register AI generation routes
app.include_router(ai_generation_router)
# Register Quizzes routes
app.include_router(quizzes_router)
# Register flashcard routes
app.include_router(flashcards_router)
# Register analytics routes
app.include_router(analytics_router)
# Register roadmap routes
app.include_router(roadmap_router)
app.include_router(study_router)
app.include_router(planning_router)
app.include_router(tutor_router)
app.include_router(admin_router)
