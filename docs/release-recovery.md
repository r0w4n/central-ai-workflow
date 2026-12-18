# Central release recovery

This is the known-good recovery path for Central AI Workflow (#237). It exists
so a defective merged candidate cannot leave the automation unable to recover
itself. It complements, and does not replace, the delivery callers and the
scheduler. The maintenance policy is in
[central-maintenance.md](central-maintenance.md); per-criterion evidence is in
[central-maintenance-evidence.md](central-maintenance-evidence.md).

## Authority model

| Artefact | Owner | Why a candidate cannot move it |
| --- | --- | --- |
| `known-good/<name>` tag | Authorised maintainer | A tag ruleset restricts creation, update and deletion to the authorised maintainer; tags are created only after hosted validation |
| `CENTRAL_KNOWN_GOOD_SHA` repository variable | Authorised maintainer | Repository variables need admin rights; the delivery App is not an administrator |
| `central-ai-recovery.yml` | Protected `main` | It can itself be dispatched at the known-good tag, so a broken candidate on `main` is not the only executable copy |

Recovery executes a *validated past revision*, not the candidate. The tag is a
human-readable anchor; the variable is the pin. A moved tag no longer matches
the pin and fails closed.

## Flow

1. The owner dispatches **Central AI recovery** from `main` (or directly at a
   `known-good/*` tag if `main` is unusable) with the tag name.
2. The workflow resolves the tag through the GitHub API, peels annotated tags to
   a commit, reads the current `main` tip and proves the tag commit is an
   ancestor of `main` (compare status `ahead` or `identical`).
3. `scripts/central-maintenance/release.py` requires a `known-good/<name>` ref,
   full lowercase 40-character SHAs, exact equality with the pin and verified
   ancestry. Any mismatch fails closed.
4. The maintenance entry point must exist at the resolved revision, and is
   dispatched at that ref with a real (non-dry) run: the reconciliation sweep
   when the tag carries it, otherwise the legacy scheduler caller still present
   on tags created before the #420 consolidation. The scheduler job then
   dispatches the task workflow at the same ref, so the whole recovery path
   uses the validated revision.

## Owner setup

```sh
# After a hosted validation of the release:
gh api "repos/$REPO/git/refs" -f ref=refs/tags/known-good/2026-12-14 \
  -f sha=<validated-main-sha>
gh variable set CENTRAL_KNOWN_GOOD_SHA --repo "$REPO" --body <validated-main-sha>
```

Add a tag ruleset for `known-good/*` that blocks updates and deletions except
for the authorised maintainer. Do not give the publication App admin rights.

## Rollback

Reverting a candidate through a reviewed PR remains the ordinary rollback.
Recovery is for the case where the merged automation itself is broken: it runs
the last validated revision without editing `main`. To retire a bad known-good
record, move the pin only to an older validated commit and delete the tag in
the same owner operation.

## What this proves, and what it does not

Proven locally: the pin/tag/ancestry policy is unit tested and the workflow is
statically linted.

Hosted on 2026-12-15: `known-good/2026-12-15` was created at `75b6007`, the
`CENTRAL_KNOWN_GOOD_SHA` pin set to the same commit, a tag ruleset created, and
recovery run 49502632395 verified the authority and dispatched the scheduler at
the tag. That scheduler run (49502676619) skipped because it only ran from the
default branch. After #267, `known-good/2026-12-15b` was created at `b72d058`,
the pin updated, and recovery run 49506073401 dispatched the scheduler again:
run 49506101470 **executed** at the pinned tag with the pin verified and
selected nothing (no eligible work).

Still not proven: recovery from an actually defective release and a recovered
delivery completing end to end. Do not claim that without an isolated
environment demonstration.
