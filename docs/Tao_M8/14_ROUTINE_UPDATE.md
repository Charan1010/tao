# Routine Tao update

Use this only after the first owner sign-in and the locked-release activation
procedure in [the deployment runbook](12_DEPLOYMENT_RUNBOOK.md). It is a
manual, main-only workflow using the same `tao-azure-deploy` environment,
Contributor identity, exact-main CI gate, and concurrency group as the other
Azure workflows.

## One routine action

Open **Tao routine update (owner gated)**, choose `main`, enter
`UPDATE TAO STUDIO`, and approve the protected environment once.
The API defaults to one warm replica in this workflow for interactive testing.
Set the non-secret environment variable `TAO_API_MIN_REPLICAS=0` to return to
scale-to-zero; jobs always run on demand.

1. Verify the existing dedicated Tao resources, digest-pinned images, owner-only
   Easy Auth and the two exact job-dispatch assignments. Do not modify any roles.
2. Refuse to update if either worker has active executions. Build only images
   that have no existing content-addressed source tag; reuse verified ACR
   digests for matching source inputs and never overwrite the tags.
3. Preview the Bicep changes without applying, then briefly lock the studio
   and recheck both jobs before applying the validated incremental deployment.
4. Wait for the new revision and Easy Auth to respond; verify the app, jobs,
   and dispatch assignments. Re-enable the owner-only studio and verify again.
5. If any post-lock check fails, leave the app locked. Investigate and rerun
   the routine update only after reviewing the failure. Do not start jobs or
   call any paid providers as part of deployment.

## Image reuse and caching

Each role's source tag is the hash of its tracked Docker inputs. The API
includes frontend assets, Produce includes the renderer, and all three include
shared Python dependencies, backend, scripts and copied documentation.
A frontend-only change therefore rebuilds the API, not the two workers, once
the source-tagged images have been published. Changes to the Dockerfile use
a conservative full-checkout fingerprint until the new layout is reviewed.
The first routine update may need all three builds. Subsequent missing
images use inline Docker cache metadata from the previous digest when
available. No separate paid build service or cache registry is provisioned.

The new image manifest digests, not mutable tags, are passed to Bicep.
Every execution is still bound to a reviewed main commit and uses the
existing owner-only authorization checks. For emergency use, the original
`lock-studio` action remains available. Scheduled or automatic updates are
intentionally not enabled. No provider secret values enter GitHub.
