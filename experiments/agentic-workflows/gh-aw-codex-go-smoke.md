---
name: Native Codex harness with OpenCode Go (PoC)
on:
  workflow_dispatch:
  roles: [admin]
permissions:
  contents: read
tools:
  github: false
safe-outputs:
  report-issues: false
  threat-detection:
    report-as-issue: false
    continue-on-error: false
  create-issue: false
  noop:
    report-as-issue: false
  report-missing-tool:
    create-issue: false
  report-missing-data:
    create-issue: false
  report-incomplete:
    create-issue: false
  report-failure-as-issue: false
  report-failed-jobs: false
observability:
  otlp: false
engine:
  id: codex
  model: glm-5.3-flash
  model-provider: openai
  env:
    OPENAI_BASE_URL: https://opencode.ai/inference/go/openai/v1
    OPENAI_API_KEY: ${{ secrets.OPENCODE_GO_API_KEY }}
    CODEX_API_KEY: ${{ secrets.OPENCODE_GO_API_KEY }}
model-routing: false
network:
  allowed: [defaults, opencode.ai]
sandbox:
  agent:
    model-fallback: false
    token-steering: false
timeout-minutes: 10
max-turns: 10
---

# Native Codex harness / OpenCode Go inference probe

This is an isolated, read-only, manually initiated compatibility probe. The purpose is to determine whether the supported gh-aw Codex engine can use the existing OpenCode Go subscription with GLM-5.3 Flash over the Responses API, not to use OpenAI inference or ChatGPT subscription credits. Do not edit repository files, push, create issues or pull requests, or inspect credentials or environment variables. Use a shell command to compute the SHA-256 of the literal string `gh-aw-opencode-go-smoke` without a trailing newline. Report the digest and the tool used. The operator must independently verify the actual provider, model and stable session header through sanitized proxy evidence. No fallback or alternate inference route is authorized.
