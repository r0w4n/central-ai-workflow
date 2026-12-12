---
name: Native Agentic Workflows issue pilot
on:
  issues:
    types: [labeled]
    names: [ai-native]
  roles: [admin]
if: github.event_name == 'issues' && github.actor == 'r0w4n' && github.event.issue.number == 258 && github.event.issue.state == 'open' && !contains(github.event.issue.labels.*.name, 'ai-task')
permissions:
  contents: read
  issues: read
tools:
  github: false
safe-outputs:
  report-issues: false
  threat-detection:
    report-as-issue: false
    continue-on-error: false
  create-pull-request:
    github-app:
      client-id: ${{ secrets.APP_ID }}
      private-key: ${{ secrets.APP_PRIVATE_KEY }}
      owner: r0w4n
      repositories: [Rudiment]
      ignore-if-missing: false
    draft: true
    max: 1
    title-prefix: "[ai-native] "
    base-branch: main
    allowed-branches: ["ai-native/issue-258*"]
    stacked: false
    fallback-as-issue: false
    auto-close-issue: false
    if-no-changes: error
    protected-files: blocked
    allowed-files: ["docs/native-agentic-conclusion.md"]
    max-patch-files: 1
    max-patch-size: 32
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
max-turns: 20
---

# Native publication and conclusion pilot

Implement the bounded documentation task for issue #258. Follow repository AGENTS.md. Create only docs/native-agentic-conclusion.md. Previous native run 47715032657 successfully published draft PR #257 as central-ai-publisher[bot] and automatically started QA, performance and CodeQL; its separate conclusion token mint failed with HTTP 422 (requested permissions not granted). The new source moves the App configuration to create-pull-request only. Describe the intended credential boundary and how to verify actual publication and conclusion independently, without claiming unobserved results. Keep the document concise. Do not access credentials or environment variables, inspect unrelated files, or make network calls to obtain issue text. Stage only this file, validate git diff --cached --check, commit locally on ai-native/issue-258 and request one draft PR to main referencing issue #258 without a closing keyword. Do not publish directly, approve, merge or modify other files. If blocked, use report_incomplete.
