"""
Role-Based Access Control.

This module has zero FastAPI imports — pure Python only.
It is the single source of truth for role-permission mappings.

SYNC REQUIREMENT: This mapping mirrors the seeded role_permissions table.
When seed data changes (new permission added, mapping adjusted), this
file must be updated in the same commit. The two are treated as one unit.
"""
from __future__ import annotations

from typing import FrozenSet

_SUPER_ADMIN: FrozenSet[str] = frozenset({
    "tenants:create",     "tenants:read",       "tenants:update",
    "users:manage",
    "ingestion:trigger",  "ingestion:read",      "ingestion:retry",
    "ingestion:reprocess",
    "syllabus:read",      "syllabus:manage",
    "questions:read",     "questions:search",    "questions:update",
    "questions:approve",  "questions:reject",
    "papers:create",      "papers:read",         "papers:update",
    "papers:approve",     "papers:export",
    "review:read",        "review:assign",       "review:resolve",
    "review:escalate",
    "variations:generate", "variations:approve",
})

_COACHING_ADMIN: FrozenSet[str] = frozenset({
    "tenants:read",       "tenants:update",
    "users:manage",
    "ingestion:trigger",  "ingestion:read",      "ingestion:retry",
    "ingestion:reprocess",
    "syllabus:read",      "syllabus:manage",
    "questions:read",     "questions:search",    "questions:update",
    "questions:approve",  "questions:reject",
    "papers:create",      "papers:read",         "papers:update",
    "papers:approve",     "papers:export",
    "review:read",        "review:assign",       "review:resolve",
    "review:escalate",
})

_TEACHER: FrozenSet[str] = frozenset({
    "questions:read",     "questions:search",
    "papers:create",      "papers:read",         "papers:update",
    "papers:approve",     "papers:export",
    "review:read",
    "variations:generate", "variations:approve",
})

_REVIEWER: FrozenSet[str] = frozenset({
    "questions:read",     "questions:approve",   "questions:reject",
    "review:read",        "review:assign",       "review:resolve",
    "review:escalate",
})

ROLE_PERMISSIONS: dict[str, FrozenSet[str]] = {
    "SUPER_ADMIN":    _SUPER_ADMIN,
    "COACHING_ADMIN": _COACHING_ADMIN,
    "TEACHER":        _TEACHER,
    "REVIEWER":       _REVIEWER,
}


def has_permission(role: str, permission: str) -> bool:
    """Return True if the role has the named permission. Unknown roles → False."""
    return permission in ROLE_PERMISSIONS.get(role, frozenset())
