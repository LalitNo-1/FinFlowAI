"""Azure integration helpers: Key Vault secret loading and Application Insights telemetry.

Both are no-ops unless FINFLOW_PROFILE=azure and the relevant URLs are configured, so local
development never needs Azure credentials. Managed identity (DefaultAzureCredential) is used —
no secrets are stored in code or images.
"""
from __future__ import annotations

import logging
import os
from typing import Any

from app.core.logging import ContextFilter, get_logger

log = get_logger("finflow.azure")

# Env var name -> Key Vault secret name
KEYVAULT_SECRETS = {
    "JWT_SECRET": "finflow-jwt-secret",
    "DATABASE_URL": "finflow-database-url",
    "AZURE_OPENAI_API_KEY": "finflow-azure-openai-key",
    "ENTRA_CLIENT_SECRET": "finflow-entra-client-secret",
}


REQUIRED_SECRETS = frozenset({"JWT_SECRET", "DATABASE_URL"})


def load_keyvault_secrets() -> int:  # pragma: no cover - requires Azure
    url = os.getenv("KEYVAULT_URL")
    if os.getenv("FINFLOW_PROFILE") != "azure" or not url:
        return 0
    from azure.identity import DefaultAzureCredential
    from azure.keyvault.secrets import SecretClient

    client = SecretClient(vault_url=url, credential=DefaultAzureCredential())
    loaded = 0
    missing: list[str] = []
    for env_name, secret_name in KEYVAULT_SECRETS.items():
        if os.getenv(env_name):
            continue
        try:
            os.environ[env_name] = client.get_secret(secret_name).value or ""
            loaded += 1
        except Exception as exc:  # noqa: BLE001
            detail = {"secret": secret_name, "error": type(exc).__name__}
            if env_name in REQUIRED_SECRETS:
                log.error("required key vault secret not loaded", extra=detail)
                missing.append(env_name)
            else:
                log.info("optional key vault secret not present", extra=detail)
    if missing:
        # Fail closed: starting without these would fall back to public local defaults.
        raise RuntimeError(f"required secrets unavailable from Key Vault: {', '.join(missing)}")
    return loaded


def configure_telemetry() -> bool:  # pragma: no cover - requires Azure
    conn = os.getenv("APPLICATIONINSIGHTS_CONNECTION_STRING") or os.getenv("APPINSIGHTS_CONNECTION_STRING")
    if not conn:
        return False
    try:
        from azure.monitor.opentelemetry import configure_azure_monitor

        configure_azure_monitor(connection_string=conn, logger_name="finflow")
        # The exporter's handler sees records before the console handler, so it needs its own redaction.
        for handler in logging.getLogger("finflow").handlers:
            handler.addFilter(ContextFilter())
        return True
    except ImportError:
        log.warning("azure-monitor-opentelemetry not installed; telemetry disabled")
        return False


def instrument_app(app: Any) -> None:
    """Request telemetry. Sign-in URLs carry one-time codes and probes are noise, so both are left out."""
    from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

    FastAPIInstrumentor.instrument_app(app, excluded_urls="auth/sso,/health")
