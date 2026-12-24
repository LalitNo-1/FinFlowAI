"""Evidence/audit export storage: local filesystem or Azure Blob Storage (managed identity)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Protocol

from app.core.config import get_settings


class BlobStore(Protocol):
    name: str

    async def put_json(self, key: str, data: dict[str, Any]) -> str: ...


class LocalBlobStore:
    name = "local"

    def __init__(self, root: str) -> None:
        self.root = Path(root)

    async def put_json(self, key: str, data: dict[str, Any]) -> str:
        path = self.root / key
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(data, indent=2, default=str))
        return f"file://{path.resolve()}"


class AzureBlobStore:  # pragma: no cover - requires Azure
    name = "azure_blob"

    def __init__(self, account_url: str, container: str) -> None:
        self._account_url = account_url
        self._container = container

    async def put_json(self, key: str, data: dict[str, Any]) -> str:
        from azure.identity.aio import DefaultAzureCredential
        from azure.storage.blob import ContentSettings
        from azure.storage.blob.aio import BlobServiceClient

        async with DefaultAzureCredential() as cred, BlobServiceClient(account_url=self._account_url, credential=cred) as svc:
            blob = svc.get_blob_client(self._container, key)
            await blob.upload_blob(json.dumps(data, default=str), overwrite=True,
                                   content_settings=ContentSettings(content_type="application/json"))
            return blob.url


def get_blob_store() -> BlobStore:
    s = get_settings()
    if s.blob_backend == "azure_blob" and s.blob_account_url:
        return AzureBlobStore(s.blob_account_url, s.blob_container)
    return LocalBlobStore(s.local_blob_dir)
