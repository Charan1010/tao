# Tao owner daily generation / one-shot Instagram pilot

**Status: local offline implementation and compiled infrastructure only.** No deployment,
paid call, real Meta request, token provisioning, owner grant, publication permit, or
schedule activation has occurred. The existing manual public/private studio remains
unmodified. An independent judge and deterministic evidence/quality checks gate live
scheduled generation, but real provider prices, outputs, cloud permissions and Instagram
delivery are not proven by mocks.

## Controls and topology

Two additive private Container Apps Jobs use the exact immutable produce image, because
the produce target contains all Python M0–M8 code plus FFmpeg, Chromium and Remotion.
They have separate user-assigned identities and **no ingress**. The generation job
executes M0–M8 in-process rather than invoking existing ARM draft/produce jobs.

| Boundary | Generation job identity | Publication job identity |
|---|---|---|
| Existing Episodes Table | contributor | reader |
| Existing episodes Blob container | contributor | reader |
| TaoDailyState (execution/budget) | contributor | reader |
| TaoGenerationGrants | reader | reader |
| TaoPublicationPermits | no access | reader |
| TaoPublicationLedger | no access | contributor |
| Private tao-instagram-staging Blob | no access | scoped contributor |
| Account-level Blob delegation action | no access | Blob Delegator only |
| Azure model/Speech/FLUX Key Vault secrets | secret-scoped, explicit opt-in | none |
| Instagram token Key Vault secret | none | secret-scoped, explicit opt-in |
| ACR image pull | AcrPull | AcrPull |

The exact verified human owner receives Table Data Contributor only on the grant and
permit tables when separately requested. Neither job can self-authorize. Do not award
job start/control-plane permission to the public API, general CI identity, or anyone
untrusted: Azure's job start can override a command/image/environment and therefore can
execute code with that managed identity. Restrict it to the verified owner or a dedicated
owner-controlled equivalent. Parallelism and completion count are 1, replica retries
0, generation timeout 90 minutes and publication timeout 15 minutes. Distributed
owner/day and budget reservations, not ACA replica count alone, prevent duplicate work.
The optional generation schedule is OFF by default; publisher is always Manual.

## 1. Offline verification and additive what-if

First use a reviewed merged main commit whose exact CI passed. Run the existing
offline test and Bicep check. Do not start a job.

    uv run --locked pytest -q
    bash scripts/build_infra.sh /tmp/tao-daily-compiled

Copy infra/daily.parameters.example.json to a **private, untracked** operator file.
Replace resource, owner, model endpoint/deployment and exact produce image digest
placeholders from already approved existing infrastructure. Do not use a floating tag.
Do not put any secret value in parameters, environment variable JSON, a repo or logs.
The reviewed config file is a plain nonsecret object, not an API token.

Before any ARM apply, verify current account and environment identity, existing
storage settings (shared-key access disabled, TLS 1.2+, public Blob access disabled,
versioning enabled), private data scopes, ACR image digest from exact main and no job
runs. The existing bootstrap enables Blob versioning; this additive module deliberately
does not rewrite the account or Blob-service properties. If the actual account has
versioning disabled, stop and review a separate account-setting change before M8.
Review the existing lifecycle policy: account managementPolicies/default is a singleton.
Only opt into manageStagingLifecycle after obtaining and preserving the complete existing
rules in existingLifecycleRules. The additive rule is limited to
tao-instagram-staging/m8/ and expires old blobs/versions after seven days; no Episodes
cleanup. Default false does not accidentally replace other policy rules.

Example owner-operated commands after signing into the correct Azure subscription:

    az storage account show -g "$TAO_RG" -n "$STORAGE"       --query '{name:name,sharedKey:allowSharedKeyAccess,publicBlob:allowBlobPublicAccess,tls:minimumTlsVersion}'
    az storage account blob-service-properties show -g "$TAO_RG" --account-name "$STORAGE"       --query isVersioningEnabled
    az deployment group what-if -g "$TAO_RG" -f infra/daily.bicep       -p @/private/daily.parameters.json

Review what-if for **additive** job/identity/table/container changes only, expected exact
role assignments, no changes to existing studio, no new model deployments, no public
ingress, no infrastructure deletion. Default deployJobs, enableLiveGeneration,
enablePublication, enableDailyGenerationSchedule, manageStagingLifecycle and role
assignment flags false. First owner bootstrap: explicitly set assignDailyRoles=true and
assignOwnerAuthorizerRoles=true, keep deployJobs=false and paid/publish flags false;
only after reviewed what-if, owner may apply. Allow RBAC propagation and verify exact
table/blob scopes. Routine updates need not rewrite RBAC.

Importantly, an incremental ARM deploy with conditional resource disabled does NOT
delete pre-existing resources or revoke an existing role assignment. To lock running
configuration, revoke/disable the owner grant/permit immediately, redeploy with
deployJobs=true and both live/publish flags false and schedule false, verify Manual,
and explicitly remove unnecessary pre-existing role assignments when appropriate.
Never delete the durable budget or publication ledger to clear an error.

## 2. Explicit offline rehearsal in Azure

After separate owner authorization for the small ACA compute charge, create both
Manual jobs using deployJobs=true, both paid/publish flags false and schedule false.
No paid provider secrets are configured in this state. Verify generation has the
produce digest, and publisher's default command prints help without sending anything.

The default generation command is live-capable but fail-closed while disabled. For a
safe offline test, run the **existing separate dry-run CLI**, not the live CLI.
Local test uses local artifacts and synthetic providers. Cloud rehearsal uses the
existing managed identity and synthetic/replayed provider responses; it may consume
bounded cloud compute/storage but does not prove real model outputs.

    python -m backend.daily_job --dry-run --policy-id dry-owner-pilot       --instagram-account-id 123

For cloud rehearsal, prepare an ARM start override from the reviewed job template,
preserving its pinned image, identity's configured registry, worker env and resources.
Use private temporary files (template may contain secret references, never secret
values). Override **only** command/args for the one execution:

    az containerapp job show -g "$TAO_RG" -n tao-daily-generate       --query properties.template -o json > /private/job-template.json
    jq '.containers[0].command=["python","-m","backend.daily_job"] |
        .containers[0].args=["--dry-run","--policy-id","dry-owner-pilot",
        "--instagram-account-id","123"]' /private/job-template.json > /private/dry-start.json
    JOB_ID=$(az containerapp job show -g "$TAO_RG" -n tao-daily-generate --query id -o tsv)
    az rest --method post --uri "https://management.azure.com$JOB_ID/start?api-version=2025-07-01"       --body @/private/dry-start.json

This is an explicit one-shot start only; inspect resulting execution ID/status and
private output. A synthetic fixture judge does not establish creative or philosophical
quality. If start or worker result is uncertain, inspect the durable state and execution
list before any new start. Never treat an accepted ARM start as a succeeded job.

## 3. Prepare a real owner generation grant; no posting

Start with docs/Tao_M8/daily-configuration.example.json. It is **intentionally invalid**
until real rates, context limits, provider deployments, voices and verified account
identity are filled in. Null/REVIEW placeholders must not be replaced with guesses.
One million micro-USD equals USD 1. Validate daily/monthly ceilings, conservative
per-request speech/image/render ceilings, approved exact text context/output and
distinct independent judge deployment with its own verified rates. Obtain actual
Azure rate/context information and approve the whole bounded pilot. Set policy.enabled
and policy.allow_generation true only after that review; all names match the fixed
least-privileged Bicep-created resources. Keep publication flag disabled.

Canonicalize the config locally using the helper (does not access Azure):

    python -m scripts.prepare_daily_owner_records config       --config /private/daily-config-draft.json --output /private/daily-config.json

The helper validates the shape and computes the exact provider digest in LivePolicy,
then outputs its policy SHA. Insert the normalized config as the dailyConfiguration
object in the deployment parameter file and leave no credentials in it. Example:

    jq --slurpfile cfg /private/daily-config.json       '.parameters.dailyConfiguration.value=$cfg[0]'       /private/daily.parameters.json > /private/daily-reviewed.parameters.json

With owner-approved generation rights, provision the exact generation grant for one
bounded same-IST-day interval; choose actual timezone-aware timestamps. The following
helper writes a private local JSON entity, not a live grant:

    python -m scripts.prepare_daily_owner_records generation-grant       --config /private/daily-config.json --output /private/grant.json       --starts-at "$REVIEWED_START_ISO" --expires-at "$REVIEWED_EXPIRY_ISO"       --confirm "AUTHORIZE ONE TAO GENERATION PILOT"

Inspect the record and policy hash. **Only the verified owner** can insert it using Entra
login on TaoGenerationGrants; explicitly use login mode, no account keys/SAS. Never
replace an active grant or reset a budget ledger to rerun a failed attempt.

    az storage entity insert --auth-mode login --account-name "$STORAGE"       --table-name TaoGenerationGrants --if-exists fail       --entity "PartitionKey=$(jq -r .PartitionKey /private/grant.json)"       "RowKey=$(jq -r .RowKey /private/grant.json)"       "Payload=$(jq -r .Payload /private/grant.json)" --output none

Then explicitly review/apply enableLiveGeneration=true and assignDailyRoles=true for
generation-secret scoped grants and managed identity Key Vault refs. Allow propagation.
Set deployJobs=true after rights preflight; leave enablePublication=false and
enableDailyGenerationSchedule=false. No user-secrets in ARM parameters. One pilot runs:

    az containerapp job start -g "$TAO_RG" -n tao-daily-generate

The configured command is python -m backend.daily_live_job --generate. It must not
publish. Inspect the actual M0–M7, independent script approval, M8 title/caption/tags,
independent semantic review and private derivative, budget ledger, account/date,
prepared_key and prepared_sha256 in the safe result. Actual spend vs declared conservative
ceilings must be checked. Re-run only if the persisted execution state clearly permits it
(one bounded confirmed-rejected generation retry; unresolved submissions are locked).
Do not blindly run a new day's job because previous call outcome is uncertain.

## 4. Explicit owner one-shot publication, only after real review

This is **not** automatic daily publication. The current Meta access token remains
pending until the owner obtains and verifies it through the official Unified Login setup.
The owner must independently review the actual private final derivative video, title,
caption, hashtags and all sources. The M8 LLM judge is not proof that the video was
watched. Use owner-authenticated read-only artifact access; download the exact
prepared_key from the private episodes container and verify prepared_sha256 against the
generation job's immutable output before opening/approval.

    az storage blob download --auth-mode login --account-name "$STORAGE"       --container-name episodes --name "$PREPARED_KEY"       --file /private/prepared.json --no-progress --output none
    sha256sum /private/prepared.json

Inspect the actual referenced video, metadata, derivative proof and review report. If
owner lacks Blob Data Reader, separately grant narrow read-only access on episodes;
do not fall back to account keys or open the container. If layout, pacing or factual
claims are not acceptable, do not issue a permit. Prepare an exact one-shot local record:

    python -m scripts.prepare_daily_owner_records publication-permit       --config /private/daily-config.json --prepared /private/prepared.json       --prepared-sha256 "$VERIFIED_PREPARED_SHA" --output /private/permit.json       --expires-at "$REVIEWED_SAME_DAY_EXPIRY_ISO"       --confirm "AUTHORIZE EXACT TAO INSTAGRAM POST"

This helper refuses an invented intent/mismatched digest and binds the selected exact
artifact to the owner, but is not itself the human media review or an Azure write.
Insert only after approval using the same owner-only Entra account:

    az storage entity insert --auth-mode login --account-name "$STORAGE"       --table-name TaoPublicationPermits --if-exists fail       --entity "PartitionKey=$(jq -r .PartitionKey /private/permit.json)"       "RowKey=$(jq -r .RowKey /private/permit.json)"       "Payload=$(jq -r .Payload /private/permit.json)" --output none

The exact generation grant must remain current for the selected episode during
publication revalidation. The token must be stored as the existing named Key Vault
secret (no token in chat, CLI arguments, GitHub, config JSON or logs). Verify account ID,
username tao_sutradhara, granted instagram_basic and instagram_content_publish scopes,
actual expiry/verified non-expiring status, and current supported Graph API version.
Update only the nonsecret verified scope/expiry fields in the reviewed config; no policy
or provider hash change. With explicit owner permission, apply enablePublication=true
and publisher-secret scoped role assignment. Generation remains separately gated,
publisher has no paid provider secrets, no automatic trigger and no default publish.
Prepare an exact one-shot start override from its reviewed template:

    PERMIT_ID=$(jq -r .RowKey /private/permit.json)
    az containerapp job show -g "$TAO_RG" -n tao-daily-publish       --query properties.template -o json > /private/pub-template.json
    jq --arg permit "$PERMIT_ID"       '.containers[0].args=["--publish","--permit-id",$permit]'       /private/pub-template.json > /private/pub-start.json
    JOB_ID=$(az containerapp job show -g "$TAO_RG" -n tao-daily-publish --query id -o tsv)
    az rest --method post --uri "https://management.azure.com$JOB_ID/start?api-version=2025-07-01"       --body @/private/pub-start.json

A successful Meta media ID is required before reporting published. An uncertain create
or publish is not a failure to blindly retry; see 21_INSTAGRAM_PUBLICATION_GATE.md.
Status polling is capped and persisted. A verified same-permit restart can poll a
known container within the bound; an unresolved post is not posted again. Record the
actual media ID and any verified optional Instagram permalink (same ID, strict HTTPS
reel/post link). A failed permalink lookup does not invalidate a committed publication
receipt and never retries POST. Independently verify the post on the intended account, then revoke
or allow the one-shot permit and grant to expire, and redeploy disabled publication.

## 5. Later scheduled generation, not activated

The generation Bicep branch supports enableDailyGenerationSchedule=true only together
with deployJobs=true and enableLiveGeneration=true. Cron defaults to "30 11 * * *"
(5 PM IST); "30 12 * * *" is the explicitly permitted 6 PM IST alternative. Default
is Manual, no schedule. Do **not** flip the flag until after a real bounded pilot, stable
cost/quality results, explicit owner schedule activation and a separately approved
standing generation grant policy. Schedule skips/blocks when current authorization or
budget is unavailable. The user must decide the exact cadence and ceiling. A schedule
is not a grant; it does not authorize publishing or a new owner permit. The separate
publisher remains owner-manual, exact-output one-shot. Fully autonomous daily posting
would require a reviewed standing publication authority, not automatic creation of
one-shot human approval records; it is intentionally not active here.

## References

- Azure Container Apps Jobs and manual start: https://learn.microsoft.com/en-us/azure/container-apps/jobs
- Azure ARM Jobs Start: https://learn.microsoft.com/en-us/rest/api/resource-manager/containerapps/jobs/start?view=rest-resource-manager-containerapps-2025-07-01
- Azure Table Entra identity CLI: https://learn.microsoft.com/en-us/cli/azure/storage/entity
- Storage built-in roles: https://learn.microsoft.com/en-us/azure/role-based-access-control/built-in-roles/storage
- Lifecycle policy Bicep properties: https://learn.microsoft.com/en-us/azure/templates/microsoft.storage/storageaccounts/managementpolicies?pivots=deployment-language-bicep
- User-delegation SAS: https://learn.microsoft.com/en-us/azure/storage/blobs/storage-blob-user-delegation-sas-create-python

### Owner-global budget and source policy notes

The live daily state and budget partition are keyed to the stable owner identity, not the mutable policy ID. Changing the policy ID or price digest cannot evade same-day dedupe, prior topic reservations, pending charges, or an overrun lock. A future explicit owner-controlled reconciliation/rotation procedure is required to amend a live budget; do not delete or recreate ledger rows. Exact topic fingerprint reservation is permanent for the owner (the LLM also receives thirty days of topic history for semantic diversity).

The independently reviewed configuration pins the canonical Viśvarūpa MCP endpoint and research round/call/timeout/retry limits, the two distinct model deployment aliases and rate cards, FLUX and Speech deployments, request limits, resolution and visual style. The example defaults to full-resolution 1.0 only after the owner approves its compute ceiling. If deployment environment settings do not exactly match the approved source/limit policy, the generation job refuses to start.

Derivative FFmpeg and FFprobe commands share one monotonic deadline, clipped to the approved render limit in addition to the outer await boundary. A failed/cancelled operation retains its reservation conservatively; fixed size limits bound local file I/O and ACA timeout bounds the overall worker. No deadline or model budget implies a guaranteed whole Azure invoice ceiling.
