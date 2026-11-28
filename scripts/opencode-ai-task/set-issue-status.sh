#!/usr/bin/env bash
#
# Set one issue's status by name. Used by the trusted authorise job to reflect
# the task lifecycle: an accepted implementation moves the issue to
# In progress, and GitHub itself moves linked issues to In review when the AI
# pull request is published and to Done when it merges.
#
# Inputs (environment):
#   REPOSITORY    owner/name (defaults to GITHUB_REPOSITORY)
#   ISSUE_NUMBER  issue to update
#   STATUS        status name: Backlog|Todo|In progress|In review|Done|
#                 Not planned|Duplicate
#   GH_TOKEN      token with issues: write (status choice requires it)
#
# The lifecycle status is a UX signal, not a safety control: a failure here is
# reported as a workflow warning and never fails authorisation. Setting a
# status never re-triggers implementation because the central policy only
# accepts Backlog -> planned transitions by the authorised human.

set -euo pipefail

REPOSITORY="${REPOSITORY:-${GITHUB_REPOSITORY:?GITHUB_REPOSITORY is required}}"
ISSUE_NUMBER="${ISSUE_NUMBER:?ISSUE_NUMBER is required}"
STATUS="${STATUS:?STATUS is required}"

case "${ISSUE_NUMBER}" in
  '' | *[!0-9]*) echo "::error::issue_number must be numeric" >&2; exit 1 ;;
esac
case "${STATUS}" in
  Backlog | Todo | 'In progress' | 'In review' | Done | 'Not planned' | Duplicate) ;;
  *) echo "::error::invalid issue status '${STATUS}'" >&2; exit 1 ;;
esac

if ! gh api -X PATCH "repos/${REPOSITORY}/issues/${ISSUE_NUMBER}" -F "status=${STATUS}" >/dev/null; then
  echo "::warning::Could not set issue #${ISSUE_NUMBER} status to '${STATUS}' (PATCH /repos/${REPOSITORY}/issues/${ISSUE_NUMBER}); this job needs issues: write. The task continues; GitHub moves the issue itself when the pull request is published and merged." >&2
  exit 0
fi
echo "issue_status=${STATUS}"
