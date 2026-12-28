"""Managed-identity client lifetime for app and independent workers.

No account key, developer credential chain, SAS, or resource-creation fallback.
Azure resources must already exist. SDKs use async transports; the API event loop
never runs the media pipeline.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import AsyncExitStack, asynccontextmanager
from dataclasses import dataclass

from azure.data.tables.aio import TableClient
from azure.identity.aio import ManagedIdentityCredential
from azure.storage.blob.aio import ContainerClient

from backend.core.config import Settings
from backend.storage.azure import AzureBlobArtifactStore, AzureTableStateStore
from backend.workflows.coordinator import WorkflowCoordinator


@dataclass(frozen=True)
class AzureStorageRuntime:
    coordinator: WorkflowCoordinator
    credential: ManagedIdentityCredential
    artifacts: AzureBlobArtifactStore


@asynccontextmanager
async def azure_storage_runtime(settings: Settings) -> AsyncIterator[AzureStorageRuntime]:
    if not settings.azure_storage_account:
        raise ValueError("Azure storage account is required")
    async with AsyncExitStack() as stack:
        # Explicit Managed Identity: never fall back to an Azure CLI developer login.
        credential = await stack.enter_async_context(
            ManagedIdentityCredential(
                client_id=str(settings.azure_managed_identity_client_id)
                if settings.azure_managed_identity_client_id
                else None
            )
        )
        account = settings.azure_storage_account
        container = await stack.enter_async_context(
            ContainerClient(
                f"https://{account}.blob.core.windows.net",
                settings.azure_blob_container,
                credential=credential,
                retry_total=2,
                connection_timeout=10,
                read_timeout=30,
            )
        )
        table = await stack.enter_async_context(
            TableClient(
                f"https://{account}.table.core.windows.net",
                settings.azure_table_name,
                credential=credential,
                retry_total=2,
                connection_timeout=10,
                read_timeout=30,
            )
        )
        # Read-only preflight: fail closed on missing resources or denied RBAC.
        await container.get_container_properties()
        async for _ in table.query_entities(
            "PartitionKey eq @pk", parameters={"pk": "__tao_health_probe__"}, results_per_page=1
        ):
            break
        artifacts = AzureBlobArtifactStore(container)
        coordinator = WorkflowCoordinator(AzureTableStateStore(table), artifacts)
        yield AzureStorageRuntime(coordinator, credential, artifacts)
