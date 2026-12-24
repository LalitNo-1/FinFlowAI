"""Application configuration loaded from environment variables.

All secrets come from the environment (or Azure Key Vault when FINFLOW_PROFILE=azure).
Nothing sensitive is hardcoded here; defaults are safe local-development values only.
"""
from __future__ import annotations

from functools import lru_cache
from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

KNOWN_DEFAULT_SECRETS = frozenset({"local-dev-only-change-me", "local-dev-only-change-me-please",
                                   "ci-only-secret-ci-only-secret-0123456789"})
JWT_ISSUER = "finflow-ai"
JWT_AUDIENCE = "finflow-ai-console"


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_name: str = "FinFlow AI"
    environment: Literal["local", "dev", "test", "staging", "prod"] = "local"
    profile: Literal["local", "azure"] = Field(default="local", alias="FINFLOW_PROFILE")
    log_level: str = "INFO"

    # Database
    database_url: str = "postgresql+asyncpg://finflow:finflow@localhost:5432/finflow"
    db_echo: bool = False

    # LangGraph checkpointing: "postgres" for durable checkpoints, "memory" for tests.
    checkpointer: Literal["postgres", "memory"] = "postgres"

    # Auth (demo JWT). JWT_SECRET must be supplied via env outside local dev.
    jwt_secret: str = Field(default="local-dev-only-change-me", min_length=16)
    jwt_algorithm: str = "HS256"
    jwt_expires_minutes: int = 480

    # Demo mode: load the synthetic dataset and demo accounts on start, and allow scenario replay. Off by default.
    seed_on_start: bool = False

    # Sign-in: "local" = email + password accounts; "entra" = Microsoft Entra ID only (passwords are refused).
    auth_mode: Literal["local", "entra"] = "local"
    entra_tenant_id: str | None = None
    entra_client_id: str | None = None
    entra_client_secret: str | None = None
    entra_redirect_uri: str | None = None  # https://<console host>/api/v1/auth/sso/callback

    # Dispositions that take effect only after a second person approves them (comma-separated; empty = none).
    dual_control_dispositions: Annotated[list[str], NoDecode] = ["CONFIRMED_SUSPICIOUS"]
    approval_expiry_hours: int = Field(default=24, ge=1, le=168)

    # Raw transaction feed: refuse new batches while this many alerts wait for investigation.
    feed_max_backlog: int = Field(default=5000, ge=1)

    # LLM provider
    llm_provider: Literal["mock", "azure_openai"] = "mock"
    azure_openai_endpoint: str | None = None
    azure_openai_api_key: str | None = None
    azure_openai_deployment: str | None = None
    azure_openai_api_version: str = "2024-10-21"
    llm_timeout_seconds: float = 20.0

    # Queue / storage adapters
    queue_backend: Literal["local", "azure_servicebus"] = "local"
    stale_alert_minutes: int = 15  # QUEUED/IN_PROGRESS older than this is re-dispatched by the sweeper
    stale_sweep_interval_seconds: int = 300
    servicebus_namespace: str | None = None
    servicebus_queue: str = "finflow-alerts"
    blob_backend: Literal["local", "azure_blob"] = "local"
    blob_account_url: str | None = None
    blob_container: str = "finflow-evidence"
    local_blob_dir: str = "./.blobstore"
    keyvault_url: str | None = None
    appinsights_connection_string: str | None = None

    # Correlation / workflow behaviour
    correlation_window_minutes: int = 10
    max_write_retries: int = 3
    retry_backoff_seconds: float = 0.5  # base for exponential backoff with jitter (capped at 10s)
    policy_version: str = "policy-2026.12-v1"
    process_inline: bool = False  # True => alerts processed synchronously (tests / CLI)

    cors_origins: Annotated[list[str], NoDecode] = ["http://localhost:5173", "http://localhost:3000", "http://localhost:8080"]

    @field_validator("cors_origins", "dual_control_dispositions", mode="before")
    @classmethod
    def _split_origins(cls, v: object) -> object:
        if isinstance(v, str) and not v.startswith("["):
            return [o.strip() for o in v.split(",") if o.strip()]
        return v

    @model_validator(mode="after")
    def _no_insecure_defaults_outside_local(self) -> Settings:
        # The local defaults are public (they are in this repository). Anywhere other than a developer machine
        # a missing or default JWT secret would let anyone mint an ADMIN token, so refuse to start.
        if self.environment != "local" or self.profile == "azure":
            if self.jwt_secret in KNOWN_DEFAULT_SECRETS or len(self.jwt_secret) < 32:
                raise ValueError("JWT_SECRET must be set to a unique value of at least 32 characters outside local development")
        return self

    @model_validator(mode="after")
    def _dual_control_names(self) -> Settings:
        known = {"CONFIRMED_SUSPICIOUS", "FALSE_POSITIVE", "NEEDS_FURTHER_INVESTIGATION", "ESCALATED"}
        unknown = set(self.dual_control_dispositions) - known
        if unknown:  # a typo must not silently switch the control off
            raise ValueError(f"DUAL_CONTROL_DISPOSITIONS contains unknown values: {sorted(unknown)}")
        return self

    @model_validator(mode="after")
    def _entra_complete(self) -> Settings:
        if self.auth_mode != "entra":
            return self
        import uuid
        from urllib.parse import urlsplit

        try:
            self.entra_tenant_id = str(uuid.UUID(self.entra_tenant_id or ""))
            self.entra_client_id = str(uuid.UUID(self.entra_client_id or ""))
        except ValueError:
            raise ValueError("AUTH_MODE=entra needs ENTRA_TENANT_ID and ENTRA_CLIENT_ID as GUIDs (not 'common')") from None
        if not self.entra_client_secret:
            raise ValueError("AUTH_MODE=entra needs ENTRA_CLIENT_SECRET")
        u = urlsplit(self.entra_redirect_uri or "")
        local = self.environment in ("local", "test") and u.scheme == "http" and u.hostname in ("localhost", "127.0.0.1")
        if (not (u.scheme == "https" or local) or not u.hostname or u.username or u.query or u.fragment
                or u.path != "/api/v1/auth/sso/callback"):
            raise ValueError("ENTRA_REDIRECT_URI must be https://<console host>/api/v1/auth/sso/callback")
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def psycopg_url(self) -> str:
        """Plain libpq URL for the LangGraph Postgres checkpointer.

        asyncpg spells TLS as ``?ssl=require`` while libpq expects ``?sslmode=require`` (Azure Database for
        PostgreSQL enforces TLS), so the query parameter is translated as well as the scheme.
        """
        from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

        parts = urlsplit(self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1))
        query = [("sslmode", v) if k == "ssl" else (k, v) for k, v in parse_qsl(parts.query)]
        return urlunsplit(parts._replace(query=urlencode(query)))


@lru_cache
def get_settings() -> Settings:
    return Settings()
