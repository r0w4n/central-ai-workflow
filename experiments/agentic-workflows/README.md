# Archived Agentic Workflow experiments

Experimental GitHub Agentic Workflow (`gh-aw`) definitions moved here from
`r0w4n/Rudiment` by the architecture programme (#128). They are preserved as
evidence and reproducible sources, not maintained production workflows.

## Inventory

| Source | Original triggers | Purpose | Last observed evidence |
| --- | --- | --- | --- |
| `gh-aw-ai-native-issue.md` | `issues: labeled [ai-native]`, admin role, restricted to issue #258; generated lock also fired on issue events | Bounded native-agent pilot: confirm handler-scoped App publication and a successful conclusion, writing only `docs/native-agentic-conclusion.md` | Pilot runs on Rudiment completed **skipped** (trigger restrictions); related issues #252, #255, #258 and documentation PRs #254, #257, #262 remain open in Rudiment |
| `gh-aw-codex-go-smoke.md` | `workflow_dispatch`, admin role | Probe whether the Codex engine can use the existing OpenCode Go subscription with GLM-5.3 Flash over the Responses API | Successful manual run 47707262277 (4m10s, 2026-12-06) |

Both declare `engine.id: codex`, `engine.model: glm-5.3-flash`, read-only
repository permissions and no issue reporting. The generated `.lock.yml` files
(~283 KB together) were compiled from these sources and are reproducible with
the matching `gh aw` CLI release; they remain in Rudiment's Git history and on
the Central branch `poc/gh-aw-opencode-go`.

## Dependencies

- The `gh-aw` compiler/CLI and its generated workflow runtime.
- The Rudiment automation GitHub App secrets (`APP_ID`, `APP_PRIVATE_KEY`) for
  the publication experiment.
- The OpenCode Go subscription for the Codex/Responses probe.
- Issue #258's `ai-native` label for the pilot trigger.

No production Rudiment delivery, required check, recovery mechanism or
application test depends on either experiment. Rudiment's required checks are
application checks only.

## Decision

**Retire from Rudiment; archive the sources here.**

Rationale:

- They are application-independent compatibility experiments, not Rudiment
  requirements, and they occupied Rudiment's permanent delivery surface.
- The pilot's conclusion was never demonstrated end to end, and the remaining
  open documentation PRs/issues keep the evidence alive without the workflows.
- Production delivery must not migrate to GitHub Agentic Workflows as part of
  this programme; no new automated experimental trigger is enabled here.
- The sources stay available for a future owner-authorised experiment in an
  isolated repository.

## What was deliberately not done

- No production workflow was migrated to Agentic Workflows.
- No provider, model or credential policy changed.
- No experiment PR or issue, and no evidence branch (`poc/gh-aw-opencode-go`),
  was closed or deleted.
- No new trigger was enabled.

## Rollback

The removed files are recoverable from Rudiment commit
`355a405b3f94e86c7a02113c7997f4e8a864321b` (the last commit that contained all
four files; the retirement commit follows it). Both generated lock headers
record `gh-aw` **v1.4.6**, which is the compiler version to reinstall.

1. In Rudiment, restore `.github/workflows/gh-aw-ai-native-issue.md`,
   `gh-aw-ai-native-issue.lock.yml`, `gh-aw-codex-go-smoke.md` and
   `gh-aw-codex-go-smoke.lock.yml` from that commit.
2. Reinstall `gh-aw` v1.4.6 and run `gh aw compile` to regenerate the locks; do
   not hand-edit generated files.
3. Re-verify the App secrets, the issue #258 trigger restriction, the provider
   evidence and the admin-only trigger policy before enabling it.

The archived sources here are identical to the removed Rudiment sources at the
paired PR base.
