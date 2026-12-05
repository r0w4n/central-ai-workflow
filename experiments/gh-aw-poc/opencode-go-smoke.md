---
name: OpenCode Go smoke test (PoC)
on:
  workflow_dispatch:
  roles: [admin]
permissions:
  contents: read
tools:
  github: false
safe-outputs:
  create-issue: false
imports:
  - ./shared/gh-aw-poc-opencode.md
engine:
  id: opencode
  model: openai/glm-5.3-flash
  model-provider: openai
  env:
    OPENAI_BASE_URL: https://opencode.ai/inference/go/openai/v1
    OPENAI_API_KEY: ${{ secrets.OPENCODE_GO_API_KEY }}
    CODEX_API_KEY: ${{ secrets.OPENCODE_GO_API_KEY }}
network:
  allowed: [defaults, opencode.ai]
sandbox:
  agent:
    model-fallback: false
timeout-minutes: 10
max-turns: 10
---

# OpenCode Go inference smoke test

This is a manually initiated compatibility probe. Do not edit repository files, push, create issues or pull requests, or inspect credentials or environment variables. Read this workflow source and use a shell command to compute the SHA-256 of the literal string `gh-aw-opencode-go-smoke` (without a trailing newline). Report the digest and a concise description of the tool used. Do not claim a model identity based on your own output: the operator will verify it from sanitized runtime evidence.
