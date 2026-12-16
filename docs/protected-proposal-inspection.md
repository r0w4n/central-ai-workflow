# Protected workflow proposal inspection (#319)

This is a first, deliberately offline-only increment. The ordinary hosted
implementation, revision, remediation and credentialed publication paths
continue to reject protected paths. No GitHub Actions workflow, permissions,
CODEOWNERS, merge policy or credentials are changed by this increment.

A trusted maintenance operator can inspect an already captured restricted
artifact in a disposable checkout, using the pinned trusted validator and
its existing expected repository/base/branch/issue/automation identity
inputs. Invoke the validator with the additional arguments
`--inspect-protected-proposal .github/workflows/example.yml` (substitute
the exact authorised filename). Do not set VALIDATED_OUT. Only modifications
to existing regular non-executable workflow files named in the explicit
allowlist are permitted, in every candidate commit. A mixed code/workflow
proposal must be split before inspection. The command returns the candidate
tree and base for subsequent review. Do not run the candidate workflow,
push the disposable checkout, or interpret success as approval.

The operator must independently establish the source repository and issue
contract, the pinned checkout and path authorisation; never accept these
from artifact text. This offline command intentionally does not grant hosted
admission, publish credentials or an approval mechanism. A follow-on
must bind scope to trusted repository and issue identities and provide
independently enforced inert proposal transport, exact-head approval and
safe hosted execution before enabling any protected workflow publication.
The existing trusted release/approval path remains mandatory.

## Proposal scope contract

`scripts/central-maintenance/proposal.py` is the pure policy for the next
offline step. It keeps the authority document separate from the candidate
metadata:

- `trusted_scope` is built by a trusted caller from protected state only:
  repository, issue number, frozen issue-contract digest, exact base and head,
  owner login, exact-head owner approval id and the explicit workflow path
  allowlist. `issue_contract_sha256` binds the digest to the repository and the
  issue title, body and sorted labels.
- `parse_scope` and `parse_candidate` read untrusted JSON but keep only known
  structural keys. Fields such as `authorised`, `execute`, `release` or
  `validated` have no effect.
- `authorise` compares a presented scope with the trusted scope and returns the
  trusted value, never the presented one. A different repository, issue,
  contract, base, head, owner, approval or allowlist fails closed.
- `verify_candidate` checks the complete diff against the allowlist: every path
  must be present exactly once, only as a modification of a regular
  non-executable file, with a matching patch digest and a caller-supplied
  ancestry decision. Checkpoints (no changes), renames, deletions, symlinks,
  submodules, executables and partial diffs are rejected.
- `revise` requires a new exact-head owner approval, so a stale approval cannot
  follow a revision.
- `inert_record` is the only presentation form. It is always marked
  non-executable, non-publishable, non-validated and non-releasable, and names
  the existing trusted merge gate as the release authority.

The candidate is still never executed or published. Current output is an inert
record for review; the existing protected PR, independent validation, native
protection and trusted merge gate remain the release path.

### Remaining owner action and residual risk

Enabling a hosted transport still needs an owner-approved change to the
trusted callers and credentials, plus independent hosted proof. The owner must
approve the exact reviewed head of that change. This increment itself enables
no hosted caller, so it needs no new owner action. Residual risks are that
the policy module is not yet wired to a caller, that an allowlisted workflow
may contain unsafe semantics, and that the trust-path merge gate still needs
the owner's exact-head approval for any change to this boundary. Do not declare
the bootstrap complete while that hosted evidence is missing.

## Independent review corrections

The normal validator, its shared helper, exporter, validated-artifact
application and publication scripts are listed in the Central trusted
merge gate and CODEOWNERS. This does not change GitHub repository rulesets;
CODEOWNERS enforcement for native merges remains a separate owner decision.
The offline inspection mode is a structural check, not an authorisation
or semantic security verdict. An allowlisted candidate may contain unsafe
workflow semantics, and must not execute or publish on this basis. Any
future hosted route must independently bind repository, frozen issue
contract, base, candidate tree and scope to trusted authorisation, apply
credential-free policy validation and require exact-revision approval where
appropriate before executable publication. Independent hosted proof remains
mandatory. No hosted caller is enabled here.

## Hosted inert presentation

An owner may dispatch `central-ai-task.yml` with `proposal_paths` (comma-separated
exact workflow filenames) for an open owner-authored `ai-task` issue. The trusted
default-branch pipeline then:

- requires an owner `workflow_dispatch` of trusted default-branch code,
  implementation mode, a real run and no admission claim;
- runs the ordinary coding agent in its ordinary isolated workspace;
- validates the artifact with the inspection mode above instead of the normal
  validator, and never exports a validated publication artifact;
- posts one deduplicated proposal comment with the pinned base, candidate head,
  allowlist, digest and bounded diff, and skips the publication job entirely.
  The early draft pull request stays open as the inert application vehicle: it
  carries no candidate code until an independently authorised application.

No branch is pushed, no workflow is executed, no approval is granted and no
release credential is used. Exact-head owner approval and manual application
remain mandatory. `proposal_paths` is owner-supplied trusted input; model output,
issue text, labels and candidate metadata never grant the scope.

## Approved application

After reviewing a presented proposal, the owner comments exactly
`/ai apply-proposal <digest>` and dispatches the task caller with
`apply_proposal=<that comment id>`. The trusted pipeline then:

- re-reads the approval and requires the owner as author, the exact command
  form and the digest of the latest proposal on the issue;
- requires the proposal's pinned base to equal the current default-branch
  revision (a moved base fails closed: present a fresh proposal);
- downloads the inert proposal artifact from the recorded run, verifies its
  checksums and recomputes the approved digest;
- re-runs the protected-path inspection in apply mode with the recorded exact
  allowlist, re-exports the validated artifact and publishes it to the existing
  placeholder pull request through the ordinary trusted publication path.

The resulting pull request still needs mandatory CI, independent review and
exact-head owner approval before merge. Application never approves, merges or
executes the candidate workflow itself.
