# Tao Azure operations

These workflows supplement the owner-gated CD workflow, using the same existing
two Azure identities. They are manually dispatched from main only, after
required GitHub environment approval. Neither runs on push, pull request,
schedule, or another workflow. Do not grant subscription-wide permissions.

## Read-only inventory

Actions → **Tao Azure inventory (Reader)** → Run workflow on main → approve.
Uses the existing `tao-azure-read` environment and its three identifier-only
secrets; no new secret or role is needed.

Output is an intentionally sanitized operational summary: resource counts by
type, separate Container Apps environment provisioning and Consumption profile
status, API compute and scale limits, revision names and state, live replica
counts and ready containers, draft/produce profiles and execution counts by
state. Missing workloads are explicitly reported before deployment.

Tao is a public repository. Do not add raw logs, environment variables, Key
Vault values, full ARM responses, URLs, episode artifacts, or access tokens
to workflow outputs. Inspect sensitive log details privately in Azure Portal.

## Scoped operational changes

Actions → **Tao Azure operations (owner gated)**. Uses the existing
`tao-azure-deploy` environment and Contributor identity scoped only to
`tao-rg`. The studio web client ID and owner object ID variables from the
CD configuration are also needed for API operations, so the current
owner-only Easy Auth policy is verified before any update.

| Operation | Effect |
|---|---|
| profile-plan | Inspect current and proposed CPU, memory and API replica limits |
| profile-apply | Make the reviewed live compute/scale adjustment |
| restart-plan | Identify the single active, current ready API revision |
| restart-apply | Restart that exact revision (may briefly interrupt the API) |

Run the plan, record its `plan_digest`, review the before/after settings
and any likely cost or availability change. For apply, choose the same target,
profile and replica inputs; supply the full digest and exact confirmation
such as `APPLY TAO PROFILE API` or `APPLY TAO RESTART API`. Approve separately.
The runner recalculates the plan from current state and reviewed main commit;
a stale digest is refused. Apply reports observed settings, while restart
reports submission only. Run inventory afterward to verify health.

Profiles: small 0.5 vCPU / 1 GiB; medium 1 / 2 GiB; large 2 / 4 GiB.
Draft is at least medium, and produce remains at least large because it
renders video. API min replicas 0–1, max 1–3; defaults remain 0–1; increasing
limits or minimum replicas can incur charges. Changing a job profile requires no
active or nonterminal executions. No job is started by these workflows.

Operational profile changes are tactical. Persist desired production settings
in reviewed Bicep before the next release, otherwise Bicep will restore its
declared values. For new Container Apps, environment, storage, registry,
networking, image, identity, or other lasting infrastructure changes, use a
separate reviewed Bicep/code PR and the existing plan/approved CD path. Azure
Contributor cannot alter RBAC: an owner handles explicitly reviewed access
changes, provider registration and initial role setup. The routine release
template skips job RBAC writes; the unlock action verifies the two owner-granted
dispatch role assignments. Do not turn job assignment creation on in normal CD.

These are reviewed management actions, not a free-form shell or unrestricted
Azure control endpoint. Do not run arbitrary CLI arguments, execute commands
inside containers, delete resources, read secret values, switch older
revisions with different authentication, or start paid jobs via this workflow.
