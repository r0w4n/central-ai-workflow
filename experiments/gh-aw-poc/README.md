# GitHub Agentic Workflows / OpenCode Go pilot

Tracking issue: #54. **Uncompiled candidate, not production automation.** Nothing in this directory is an active GitHub Actions workflow.

## Why this route

The upstream OpenCode sample uses an OpenAI-compatible inference family; the OpenCode Go GLM-5.3 Flash API exposes Chat Completions at `https://opencode.ai/inference/go/openai/v1/chat/completions`. The candidate maps the existing repository secret `OPENCODE_GO_API_KEY` to the proxy's OpenAI credential and configures its base URL. This must be verified; custom-engine support for the override is not guaranteed. The upstream v1.4.6 release is an immutable prerelease, not a production recommendation. The upstream engine at this tag used the Responses adapter for OpenAI inference; this pilot vendors that definition and changes the OpenAI transport to Chat Completions. Upstream blob d8f534cb52669cddcc86682984971dc803991e27. Verify the local import and compiler-generated proxy configuration before inference.

## Compile on the PoC branch

```sh
gh extension install github/gh-aw --pin v1.4.6
mkdir -p .github/workflows/shared
cp experiments/gh-aw-poc/opencode-engine.md .github/workflows/shared/gh-aw-poc-opencode.md
cp experiments/gh-aw-poc/opencode-go-smoke.md .github/workflows/gh-aw-opencode-go-smoke.md
gh aw compile gh-aw-opencode-go-smoke --dry-run
```

The branch also contains a credential-free compiler check that uploads the dry-run lock as an artifact. Inspect the generated `.lock.yml` before committing. Check compiler help and use its strict/security validation for this release. If the custom engine rejects `model-provider`, `engine.env`, or the custom endpoint, investigate its supported proxy target configuration rather than disabling isolation. Ensure the actual key remains in the proxy sidecar and fallback is disabled. Verify the secret exists via repository Actions settings; do not expose its value. No additional production credentials should be granted to the agent.

GitHub requires a workflow to be registered on the default branch before it can be manually dispatched, even with a branch ref. Do not merge the candidate or any compiled workflow without owner review. Once a reviewed manual-only lock is registered, run `gh aw run gh-aw-opencode-go-smoke --ref poc/gh-aw-opencode-go`, then inspect the run. No issue label or automatic trigger is needed.

## Pass criteria

- Compiler succeeds; recorded versions and effective sandbox/permissions reviewed.
- Agent executes successfully against GLM-5.3 Flash on the Go account; audit actual model and endpoint from sanitized runtime/provider evidence, not the model's assertion.
- Agent computes the expected output of `printf %s gh-aw-opencode-go-smoke | sha256sum` using a shell tool; no repository writes or actual provider key inside agent environment.
- Missing or rejected credentials, unsupported protocol or unavailable model cause a clear failure, without fallback or additional paid inference.

## Next test (not implemented)

After read-only pass, create a separate manual-only workflow using `safe-outputs.create-pull-request` for exactly one harmless scratch file and require successful agent execution. Validate draft PR, protected paths, fresh CI, and threat-detection credential requirements. Then independently test same-PR revisions, review handoffs and bounded remediation. Free DeepSeek requires separate native-client entitlement validation; it cannot be assumed to work via a generic inference route.

References: [Custom engines](https://github.github.com/gh-aw/reference/third-party-agent/), [OpenCode sample](https://github.com/github/gh-aw/blob/main/.github/workflows/shared/opencode.md), [OpenCode Go endpoints](https://opencode.ai/docs/console/go/), [API proxy](https://github.github.com/gh-aw-firewall/reference/cli-reference/), [Triggers](https://github.github.com/gh-aw/reference/triggers/).
