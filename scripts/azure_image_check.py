"""Runs inside the backend image built with INSTALL_AZURE=true: every Azure client must construct without a network.
Catches a missing library before a deployment does."""
import asyncio
import os

os.environ.update(APPLICATIONINSIGHTS_STATSBEAT_DISABLED_ALL="true", FINFLOW_PROFILE="azure", ENVIRONMENT="dev", JWT_SECRET="x" * 40, DATABASE_URL="postgresql+asyncpg://u:p@localhost/x",
                  QUEUE_BACKEND="azure_servicebus", SERVICEBUS_NAMESPACE="example.servicebus.windows.net", BLOB_BACKEND="azure_blob",
                  BLOB_ACCOUNT_URL="https://example.blob.core.windows.net/", LLM_PROVIDER="azure_openai",
                  AZURE_OPENAI_ENDPOINT="https://example.openai.azure.com/", AZURE_OPENAI_DEPLOYMENT="x",
                  APPLICATIONINSIGHTS_CONNECTION_STRING="InstrumentationKey=00000000-0000-0000-0000-000000000000;"
                                                        "IngestionEndpoint=https://localhost:1/")


async def main() -> None:
    import azure.keyvault.secrets  # noqa: F401
    from azure.identity.aio import DefaultAzureCredential
    from azure.storage.blob.aio import BlobServiceClient

    from app import main as api
    from app.adapters.blob import get_blob_store
    from app.adapters.queue import get_queue
    from app.llm.provider import get_llm_provider

    assert api.telemetry, "telemetry is off"
    assert get_queue().__class__.__name__ == "AzureServiceBusQueue"
    assert get_blob_store().name == "azure_blob"
    assert get_llm_provider().name == "azure_openai"
    async with DefaultAzureCredential() as cred, BlobServiceClient(os.environ["BLOB_ACCOUNT_URL"], credential=cred):
        pass
    await get_queue().stop()
    print("all Azure clients construct")


asyncio.run(main())
