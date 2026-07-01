"""
Celery application.

Two queues:
    ingestion  — pipeline tasks (CPU + I/O bound, long-running)
    qdrant     — Qdrant write tasks (async, lower priority)

Tasks are discovered automatically via autodiscover_tasks.
"""
from __future__ import annotations

import ssl

from celery import Celery

from pipeline.config import get_pipeline_settings

settings = get_pipeline_settings()

# ── SSL config for rediss:// (Upstash and other TLS Redis providers) ─────────
# Only applied when the URL scheme is rediss:// — plain redis:// is unaffected.
_redis_url = settings.redis_url
_ssl_opts: dict = {}
if _redis_url.startswith("rediss://"):
    _ssl_opts = {
        "broker_use_ssl": {
            "ssl_cert_reqs": ssl.CERT_NONE,
        },
        "redis_backend_use_ssl": {
            "ssl_cert_reqs": ssl.CERT_NONE,
        },
    }

celery_app = Celery(
    "assessment_pipeline",
    broker  = _redis_url,
    backend = _redis_url,
)

celery_app.conf.update(
    # ── Serialisation ──────────────────────────────────────────────────────
    task_serializer   = "json",
    result_serializer = "json",
    accept_content    = ["json"],

    # ── Routing ────────────────────────────────────────────────────────────
    task_routes = {
        "ingestion.process_job":      {"queue": "ingestion"},
        "ingestion.write_to_qdrant":  {"queue": "qdrant"},
    },
    task_default_queue = "ingestion",

    # ── Retry / timeout ────────────────────────────────────────────────────
    task_acks_late                = True,   # ack only after success/permanent failure
    task_reject_on_worker_lost    = True,   # re-queue if worker dies mid-task
    task_soft_time_limit          = 1800,   # 30 min soft limit (raises SoftTimeLimitExceeded)
    task_time_limit               = 2100,   # 35 min hard limit (SIGKILL)

    # ── Results ────────────────────────────────────────────────────────────
    result_expires = 86400,   # 24 hours

    # ── Worker ─────────────────────────────────────────────────────────────
    worker_prefetch_multiplier = 1,   # one task at a time per worker process
    worker_max_tasks_per_child = 50,  # recycle worker after 50 tasks (memory safety)

    # ── Timezone ───────────────────────────────────────────────────────────
    timezone   = "UTC",
    enable_utc = True,

    # ── SSL (populated only for rediss:// URLs) ────────────────────────────
    **_ssl_opts,
)

# Task modules are imported lazily when the worker starts.
celery_app.autodiscover_tasks(["pipeline"])
