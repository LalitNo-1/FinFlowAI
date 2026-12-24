"""Password hashing, JWT handling and role-based permissions (enforced server-side)."""
from __future__ import annotations

import enum
from datetime import UTC, datetime, timedelta
from typing import Any

import bcrypt
import jwt

from app.core.config import JWT_AUDIENCE, JWT_ISSUER, get_settings


class Role(str, enum.Enum):
    ADMIN = "ADMIN"
    SUPERVISOR = "SUPERVISOR"
    ANALYST = "ANALYST"
    AUDITOR = "AUDITOR"


class Permission(str, enum.Enum):
    VIEW_DASHBOARD = "view_dashboard"
    VIEW_ALERTS = "view_alerts"
    INGEST_ALERTS = "ingest_alerts"
    REPLAY_ALERTS = "replay_alerts"
    VIEW_CASES = "view_cases"
    CREATE_CASE = "create_case"
    INVESTIGATE = "investigate"
    ASSIGN_CASE = "assign_case"
    DISPOSITION_CASE = "disposition_case"
    VIEW_AGENTS = "view_agents"
    VIEW_AUDIT = "view_audit"
    VIEW_CONNECTORS = "view_connectors"
    MANAGE_SYSTEM = "manage_system"  # kill switch, queue pause, connector fault injection
    RECONCILE = "reconcile"
    EXPORT_EVIDENCE = "export_evidence"  # writes a packet to evidence storage
    APPROVE_DISPOSITION = "approve_disposition"  # second person on a dual-control decision
    VIEW_POLICY = "view_policy"
    MANAGE_POLICY = "manage_policy"  # draft and publish risk policy versions (never both on one version)
    MANAGE_USERS = "manage_users"  # approve or decline sign-ups and choose the role
    MANAGE_INTEGRATIONS = "manage_integrations"  # issue and revoke transaction-feed credentials


_READ = {Permission.VIEW_DASHBOARD, Permission.VIEW_ALERTS, Permission.VIEW_CASES, Permission.VIEW_AGENTS, Permission.VIEW_CONNECTORS,
         Permission.VIEW_POLICY}

ROLE_PERMISSIONS: dict[Role, frozenset[Permission]] = {
    Role.ADMIN: frozenset(Permission),
    Role.SUPERVISOR: frozenset(
        _READ
        | {
            Permission.INGEST_ALERTS, Permission.REPLAY_ALERTS, Permission.CREATE_CASE, Permission.INVESTIGATE,
            Permission.ASSIGN_CASE, Permission.DISPOSITION_CASE, Permission.VIEW_AUDIT, Permission.MANAGE_SYSTEM,
            Permission.RECONCILE, Permission.EXPORT_EVIDENCE, Permission.APPROVE_DISPOSITION, Permission.MANAGE_POLICY,
        }
    ),
    Role.ANALYST: frozenset(
        _READ | {Permission.INGEST_ALERTS, Permission.REPLAY_ALERTS, Permission.INVESTIGATE, Permission.DISPOSITION_CASE, Permission.CREATE_CASE}
    ),
    Role.AUDITOR: frozenset(_READ | {Permission.VIEW_AUDIT}),
}


def has_permission(role: Role | str, permission: Permission) -> bool:
    return permission in ROLE_PERMISSIONS.get(Role(role), frozenset())


def password_problem(password: str) -> str | None:
    """Why a new password is not acceptable, or None."""
    if len(password) < 12:
        return "The password must have at least 12 characters"
    if len(password.encode()) > 72:  # bcrypt ignores everything after 72 bytes
        return "The password is too long (at most 72 bytes)"
    return None


def hash_password(password: str) -> str:
    return bcrypt.hashpw(password.encode(), bcrypt.gensalt(rounds=10)).decode()


def verify_password(password: str, hashed: str) -> bool:
    try:
        return bcrypt.checkpw(password.encode(), hashed.encode())
    except ValueError:
        return False


def create_access_token(subject: str, role: str, extra: dict[str, Any] | None = None) -> str:
    s = get_settings()
    now = datetime.now(UTC)
    payload = {**(extra or {}), "sub": subject, "role": role, "iat": now, "nbf": now,
               "exp": now + timedelta(minutes=s.jwt_expires_minutes), "iss": JWT_ISSUER, "aud": JWT_AUDIENCE}
    return jwt.encode(payload, s.jwt_secret, algorithm=s.jwt_algorithm)


def decode_access_token(token: str) -> dict[str, Any]:
    s = get_settings()
    # Every claim we rely on is mandatory: a token without an expiry (or minted for another audience) is rejected.
    return jwt.decode(token, s.jwt_secret, algorithms=[s.jwt_algorithm], issuer=JWT_ISSUER, audience=JWT_AUDIENCE,
                      options={"require": ["exp", "iat", "sub", "iss", "aud"]}, leeway=30)
