# M8 exact one-shot publication gate

**Status:** offline-tested adapters, not an enabled runtime or deployed scheduled publisher.
No real Instagram request, Azure provisioning, account token, live render, owner
permit or publication was used by these tests. The offline rehearsal remains
separate. The initial live pilot must be one-shot, with posting explicitly
authorized only after the exact produced artifact and metadata are independently
reviewed. Separately bounded standing authorization can later activate unattended
publication, but is disabled by default and cannot bypass the exact candidate proof.

## Exact pipeline

1. A trusted runtime checks the current owner-bound live episode and M2/M3 evidence
   and approval, M7 manifest and immutable preferred final video (music-mixed when
   present). Metadata is generated from the approved script and verified evidence;
   an independent semantic review checks each caption/hashtag claim. The metadata
   generator does not itself authorize publishing.
2. make_instagram_derivative validates source pointer SHA/size and creates the
   private M8 content-addressed MP4: FFmpeg copies encoded video packets and
   reencodes audio to AAC 128 kbps, stereo 48 kHz, faststart. No new music or visuals
   are generated. It checks frame geometry/codec/rate, source and derivative
   stream durations within 100ms, exact encoded video-stream hash, audio presence
   and Instagram preflight. Both output and proof are immutable artifacts.
3. verify_instagram_derivative re-reads exact source/derivative bytes and
   recomputes the media evidence; the proof must reproduce.
4. PublishIntent binds owner, policy/day, episode/revision, account ID and
   expected username, source video pointer, exact M7/M3/approval SHA256,
   derivative-proof hash and derivative video pointer, exact caption hash,
   metadata hash, independent semantic-review hash and AI disclosure.
5. A separately authorized owner control path writes PublishPermit to its
   authorization Table: exact intent, UUID, approval timestamp and same-IST-day
   deadline (no more than 24 hours). The publication runtime is a read-only
   consumer of this table; it has no permit issuance method. Do not issue a
   permit before real final review. Do not place tokens, URLs, or permits in
   public GitHub workflow output. Revocation/removal before POST blocks the call.
6. The publisher requires a trusted revalidate(intent) callback reconstructing
   current immutable upstream proof. It compares the returned intent exactly,
   before the ledger reservation and immediately before each POST. Exact owner,
   target account, current permit, video bytes and caption bytes must match.
7. The account-partitioned Azure publication ledger atomically creates
   episode, source/derivative content SHA (shared namespace) and IST-day rows. This blocks duplicate publication
   across workers, same-day subjects, and reused video content. ETag conditional
   updates claim irreversible calls before dispatch.
8. The private staging container has Blob versioning enabled. Only the exact
   version of a create-only staged blob is hashed and signed after upload. The SAS
   is HTTPS-only, read-only, version-scoped, 30 minutes, user-delegation (no
   storage account key). No public access and no signed URL in the ledger/logs.
9. Unified Instagram Login only: verify assigned target account through
   GET /me/assigned_instagram_accounts; Meta receives
   POST /<account>/media with REELS, signed video URL, exact caption,
   is_ai_generated=true, and share-to-feed flag. A committed container ID
   enables up to five durable read-only status polls across restarts. Only
   FINISHED can authorize the single POST /<account>/media_publish after a
   second claim and permit/upstream revalidation. Success with media ID is
   recorded; missing IDs or lost acknowledgements do not authorize repost. After a
   committed media ID, one optional read-only GET of id,permalink verifies the same
   ID and a strict Instagram HTTPS /reel/ or /p/ URL. A missing or invalid permalink
   never erases the confirmed receipt or retries either POST. The link is returned
   without storing URL data in the terminal ledger.
10. The trusted HTTP client pins https://graph.facebook.com/<configured-version>
    and allowed operations, TLS verification, no environment proxies, no
    redirects, no transport retry, no credentials in URLs, sanitized exceptions.

## Standing authority after the real pilot

The separately owner-authenticated standing grant has a different authorization
partition (owner-standing-publication-grants) in the same read-only permits Table.
It pins owner, account/username, exact generation-policy hash, grant UUID,
enabled/approval start/end (maximum 31 days from owner approval), one post per IST day.
The publisher never creates the owner grant. For a current-day exact M8 candidate,
AzureStandingPermitReader deterministically derives the candidate-specific UUID5
permit and grant SHA. The daily window starts at the later of grant start and IST
midnight and ends at the earlier of grant expiry and next IST midnight. It records
source owner_standing, not owner_one_shot: the owner approved the standing policy,
not the exact individual reel. The one-shot reader rejects standing-derived permits.

Before every POST, the read-only authority is fetched again and the derived permit
must still equal the reserved permit, and the exact M2–M8 upstream proof is
reconstructed. Expired, revoked, modified or mismatched authority fails closed.
The same account/day and source/derivative content markers prevent duplicate
publication across manual, standing, or concurrent runs. No owner grant or permit
is inserted by a worker. Optional generation and publication scheduler flags are
OFF by default; only after the real pilot and explicit standing activation can the
bounded schedule run unattended. See the owner runbook for issuance and revocation.

## Azure prerequisites (required before the owner pilot)

Use the configured Storage Account with distinct tables and a dedicated
private Blob container. The names below are illustrative, not provisioned.

- TaoInstagramPermits: runtime identity **Storage Table Data Reader** only;
  trusted owner authorization identity **Storage Table Data Contributor** on
  this table. Ensure the publisher cannot issue or modify its own permits.
- TaoInstagramPublications: runtime identity **Storage Table Data Contributor**
  on this ledger table; do not share its write permissions with unrelated apps.
  Preserve all rows for idempotency; no automatic deletion/retry of uncertainty.
- Dedicated Blob staging container (e.g. instagram-staging): Blob versioning
  must be enabled at account level; create-only staging and temporary read access,
  no anonymous access; configure lifecycle expiry for old versions after the
  operational recovery window. Use a dedicated identity with **Storage Blob Data
  Contributor** scoped to staging and **Storage Blob Delegator** at the account
  scope for the user-delegation key. The uploader needs no storage account key.
  The SAS signs a version, not mutable base blob content.
- Key Vault token read only in the M8 publisher identity. Use an independently
  owner-verified Unified Login account ID, username, required
  instagram_basic and instagram_content_publish scopes, and known token
  expiry or verified non-expiring token. No token acquisition, refresh or secret
  values in tests. Confirm the actual deployed Graph API version and official Meta
  app setup before enabling the owner pilot.
- Production job egress only to needed services. Keep publishing disabled by
  default; do not expose a public POST endpoint or accept caller-generated permit
  or upstream proof as authorization. The permit issuer and actual managed-
  identity runtime assembly must exist and be separately checked.

## Recovery

CREATE_PENDING means Meta might have accepted a create, but the receipt was not
committed. Do not create another container. PUBLISH_PENDING means a publish may
have succeeded; only capped read-only reconciliation is allowed, never another
publish attempt. PUBLISHED_UNKNOWN means Meta reported published without a
committed media ID; operator must verify externally. ERROR, EXPIRED, PUBLISHED
and exhausted polls do not restart automatically. A revoked/expired permit
cannot be reused; review and explicit reconciliation are required. Preserve
day/source/video markers even when no post was proven, rather than risking duplication.
An ambiguous Azure transaction or ETag-update acknowledgment grants no dispatch
permission. A fresh owner permit must not silently override these protections.

## Test command

    python -m pytest -q tests/test_instagram_live.py tests/test_instagram_derivative.py

The transport tests use a local mock (including HTTP redirect rejection); Azure
CAS and versioned staging tests use fake SDK-shaped clients and a fake signing
key for local SAS encoding. The derivative test produces only local synthetic
colour bars with silent audio and requires FFmpeg/FFprobe. These are not a live
Meta certification. Run the exact gated owner one-shot pilot only after all
upstream runtime, budget, IAM, versioning, and credential preconditions pass.
