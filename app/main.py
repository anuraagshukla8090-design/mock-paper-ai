"""
FastAPI application entry point.
"""
from __future__ import annotations

import logging
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse

from app.api.v1.ingestion.router import router as ingestion_router
from app.api.v1.papers.router    import router as papers_router
from app.api.v1.questions.router  import router as questions_router
from app.api.v1.review.router     import router as review_router
from app.api.v1.search.router     import router as search_router
from app.api.v1.syllabus.router   import router as syllabus_router
from app.core.config import get_settings
from app.core.database import engine

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    settings = get_settings()
    logger.info("Starting %s (debug=%s)", settings.app_name, settings.debug)
    yield
    await engine.dispose()
    logger.info("Engine disposed. Shutdown complete.")


settings = get_settings()

app = FastAPI(
    title=settings.app_name,
    version="1.0.0",
    lifespan=lifespan,
    docs_url="/docs"        if settings.debug else None,
    redoc_url="/redoc"      if settings.debug else None,
    openapi_url="/openapi.json" if settings.debug else None,
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,
    allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
    allow_headers=["Authorization", "Content-Type", "X-Request-ID"],
)

# ── Routers ────────────────────────────────────────────────────────────────
app.include_router(ingestion_router)
app.include_router(papers_router)
app.include_router(questions_router)
app.include_router(review_router)
app.include_router(search_router)
app.include_router(syllabus_router)


# ── Public endpoints ───────────────────────────────────────────────────────
@app.get("/health", tags=["System"], include_in_schema=False)
async def health() -> JSONResponse:
    return JSONResponse({"status": "ok"})
