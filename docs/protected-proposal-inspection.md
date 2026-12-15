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
