import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi.errors import RateLimitExceeded

from api.ratelimit import limiter
from api.routes import (
    accounting, admin, analysis, auth, banking, billing, caisse, chat, ocr, predict, recon, reports, upload,
)
from config import config
from database import init_db

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
logger = logging.getLogger("lucidai")
logging.getLogger("fontTools").setLevel(logging.WARNING)


@asynccontextmanager
async def lifespan(app: FastAPI):
    problems = config.validate()
    if problems:
        for p in problems:
            logger.error("CONFIGURATION : %s", p)
        if not config.IS_DEV:
            raise RuntimeError("Configuration de production invalide : démarrage refusé")
    init_db()
    from services.analysis_service import cleanup_expired_uploads
    cleanup_expired_uploads()
    yield


app = FastAPI(
    title="LucidAI API",
    version="2.0",
    lifespan=lifespan,
    docs_url="/docs" if config.ENABLE_API_DOCS else None,
    redoc_url=None,
    openapi_url="/openapi.json" if config.ENABLE_API_DOCS else None,
)
app.state.limiter = limiter


@app.exception_handler(RateLimitExceeded)
async def rate_limit_handler(request: Request, exc: RateLimitExceeded):
    return JSONResponse(status_code=429, content={"detail": "Trop de tentatives. Réessayez plus tard."})


@app.exception_handler(RequestValidationError)
async def validation_handler(request: Request, exc: RequestValidationError):
    # On ne renvoie que les champs en erreur, sans écho des valeurs saisies (mots de passe…)
    fields = sorted({".".join(str(p) for p in e.get("loc", [])[1:]) for e in exc.errors()})
    return JSONResponse(status_code=422, content={"detail": "Données invalides", "fields": fields})


@app.exception_handler(Exception)
async def unhandled_handler(request: Request, exc: Exception):
    logger.exception("Erreur non gérée sur %s %s", request.method, request.url.path)
    return JSONResponse(status_code=500, content={"detail": "Erreur interne. Réessayez plus tard."})


@app.middleware("http")
async def security_headers(request: Request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "no-referrer")
    response.headers.setdefault("Permissions-Policy", "camera=(), microphone=(), geolocation=()")
    response.headers.setdefault("Cross-Origin-Opener-Policy", "same-origin")
    response.headers.setdefault("Content-Security-Policy", "default-src 'none'; frame-ancestors 'none'")
    if not config.IS_DEV:
        response.headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
    return response


app.add_middleware(
    CORSMiddleware,
    allow_origins=config.CORS_ORIGINS,
    allow_credentials=False,  # authentification par jeton Bearer, pas par cookie
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
    max_age=600,
)

for module in (auth, admin, upload, analysis, reports, billing, ocr, recon, chat, banking, predict, accounting,
               caisse):
    app.include_router(module.router, prefix="/api/v1")


@app.get("/health")
def health():
    return {"status": "healthy"}


if __name__ == "__main__":
    import uvicorn

    # reload=False : évite le respawn du worker qui relance init_db() en parallèle
    # et bloque le pooler Supabase sous Windows.
    uvicorn.run("main:app", host="127.0.0.1" if config.IS_DEV else "0.0.0.0", port=8000,  # noqa: S104 - conteneur
                reload=False, proxy_headers=True)
