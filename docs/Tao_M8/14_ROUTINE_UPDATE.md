# Routine Tao update

Use this only after the first owner sign-in and the locked-release activation
procedure in [the deployment runbook](12_DEPLOYMENT_RUNBOOK.md). It is a
main-only workflow using the existing `tao-azure-deploy` environment,
Contributor identity, exact-main CI gate, and concurrency group.

## Automatic routine releases

A read-only GitHub change detector first compares main to the last successful actual deployment. Documentation, tests and GitHub CI-only changes skip Azure login, image work, and app updates. Runtime prompt documents under Tao_M3–M7 remain deployment inputs. A failed or skipped deployment does not hide pending code changes, because the baseline is the last successful deployment job. Manual dispatch remains an explicit deploy/repair option.

After a merge to main, successful push CI automatically triggers **Tao routine
update**. The workflow checks the CI run's repository, event, branch and exact
commit SHA; before Azure login it verifies that the commit is still the main
head and that all five required CI jobs succeeded. Feature branches, pull
requests, failed CI and stale runs cannot deploy.

For unattended routine releases, the owner can remove required reviewers from
the GitHub `tao-azure-deploy` environment once while retaining its main-only
deployment branch policy and existing scoped OIDC identity. This shared
environment also serves the original deployment workflows, so removing reviewers
there affects those workflows too; their manual confirmation phrases remain
required. Do not change the Azure role grants or the Studio owner-only sign-in.

For an exceptional manual retry, open **Tao routine update**, choose `main`,
and enter `UPDATE TAO STUDIO`.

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
`lock-studio` action remains available. A successful main CI run triggers routine updates; no schedule or paid model
call is added. No provider secret values enter GitHub.
