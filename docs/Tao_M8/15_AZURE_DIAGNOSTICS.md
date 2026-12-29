# Tao Azure diagnostics

The new **Tao Azure diagnostics (Reader)** workflow is independent of the
deployment workflow. Start it on main with the existing protected
`tao-azure-read` environment. Keep the default six-hour log window and blank
episode ID to inspect the latest saved M2 research. An optional episode UUID
selects its latest evidence file.

It queries the dedicated Log Analytics workspace, reports resource and job
state, fixed runtime-error categories, and research adequacy: the evidence and
verified-quote counts, budget usage, tool names/status/error counts, per-question
assessment, and final package verdict. It does not print raw log messages,
queries, transcripts, evidence prose, credentials, or private episode identifiers
to public Actions output. It never starts a job or accesses a provider.

## One-time Azure access

The existing `tao-jarvis-reader` already has Azure Reader on `tao-rg`.
Azure management-plane Reader does not give Blob data access. The owner must
assign **Storage Blob Data Reader** to this existing principal at the exact
`episodes` container resource ID of the Tao storage account. The workflow
uses Entra login only, not storage keys or SAS. No role assignment is created
by the workflow. If the current Reader cannot query the workspace, the owner
can review the read-only Log Analytics data permission on the dedicated Tao
workspace; do not grant at subscription scope.

Missing permissions are reported independently for runtime and research reads.
No application/container image deployment is needed for this workflow.
