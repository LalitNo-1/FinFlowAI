from __future__ import annotations

import jwt
import pytest

from app.core.logging import redact
from app.core.security import Permission, Role, create_access_token, decode_access_token, has_permission, hash_password, verify_password


def test_password_hashing() -> None:
    h = hash_password("s3cret!")
    assert h != "s3cret!" and verify_password("s3cret!", h) and not verify_password("nope", h)


def test_jwt_roundtrip_and_tamper() -> None:
    tok = create_access_token("abc", "ANALYST")
    assert decode_access_token(tok)["role"] == "ANALYST"
    with pytest.raises(jwt.PyJWTError):
        decode_access_token(tok[:-2] + "xx")


def test_least_privilege_matrix() -> None:
    assert has_permission(Role.ADMIN, Permission.MANAGE_SYSTEM)
    assert not has_permission(Role.ANALYST, Permission.MANAGE_SYSTEM)
    assert not has_permission(Role.ANALYST, Permission.VIEW_AUDIT)
    assert not has_permission(Role.AUDITOR, Permission.DISPOSITION_CASE)
    assert has_permission(Role.AUDITOR, Permission.VIEW_AUDIT)


def test_log_redaction() -> None:
    out = redact({"password": "x", "note": "card 4111 1111 1111 1111", "nested": {"api_key": "k"}})
    assert out["password"] == "***" and "4111" not in out["note"] and out["nested"]["api_key"] == "***"


def test_checkpointer_url_translates_asyncpg_tls_param() -> None:
    from app.core.config import Settings

    s = Settings(database_url="postgresql+asyncpg://u:p@db.postgres.database.azure.com:5432/finflow?ssl=require")
    assert s.psycopg_url == "postgresql://u:p@db.postgres.database.azure.com:5432/finflow?sslmode=require"
    assert Settings(database_url="postgresql+asyncpg://u:p@localhost/finflow").psycopg_url == "postgresql://u:p@localhost/finflow"
