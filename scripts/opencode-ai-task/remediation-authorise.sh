#!/usr/bin/env bash
#
# Pure policy gate for automated CI-failure remediation. Network/API lookups
# and episode-state parsing are performed by remediation-gate.sh; this script
# only evaluates the resulting trusted fields so the policy can be
# unit-tested without GitHub access.
#
# Episode model: one remediation episode covers the chain of failing check
# runs that starts on the first failing head commit and continues across the
# commits the remediation itself pushes. Attempts are counted per episode and
# bounded by GATE_MAX_ATTEMPTS (default 3). A head that is not a descendant
# of the episode's last known head starts a fresh episode.
#
# Inputs (all environment):
#   GATE_REMEDIATION_EVENT   checks-failed | checks-passed
#   GATE_FAILED_CHECKS       pipe-separated failing check names (may be empty)
#   GATE_CHECK_TOTAL         completed check runs verified on the current head
#   GATE_PENDING_CHECKS      check runs still pending on the current head
#   GATE_PR_MERGEABLE        "true"|"false"|"" ("" = not verified yet by GitHub)
#   GATE_PR_MERGEABLE_STATE  dirty|blocked|clean|unstable|unknown|draft|""
#   GATE_EPISODE_STATUS      none|in_progress|completed|failed|escalated|ready-for-review
#   GATE_EPISODE_SHA         episode's first failing head commit
#   GATE_EPISODE_KIND        ci|conflict (the lifecycle the selected record belongs to)
#   GATE_EPISODE_IDENTITY    conflict content identity stored on the episode (conflict kind)
#   GATE_CONFLICT_IDENTITY   exact conflict content identity of this handoff
#   GATE_EPISODE_LAST_HEAD   latest head commit known to the episode
#   GATE_EPISODE_ATTEMPT     attempts already started for the episode
#   GATE_EPISODE_MAX         attempt limit recorded on the episode
#   GATE_EPISODE_RUN_ID      workflow run that set the in-progress state
#   GATE_EPISODE_UPDATED_AT  epoch seconds of the last state update
#   GATE_HEAD_SHA            current pull-request head commit
#   GATE_HEAD_RELATION       identical|ahead|behind|diverged|none
#                            current head vs GATE_EPISODE_LAST_HEAD
#   GATE_MAX_ATTEMPTS        configured attempt limit (default 3)
#   GATE_CURRENT_RUN_ID      this workflow run (recheck bookkeeping)
#   GATE_SHARED_SOURCE       another open AI PR actively remediating the same
#                            structured failure signature (empty otherwise)
#   GATE_FAILURE_SIGNATURE   structured failure signature of the current head
#   GATE_REVISION_STATUS     status of the latest revision on the PR
#                            (accepted = a revision run is still in flight)
#   GATE_REVIEW_ACTIVE       true while the latest independent review claim
#                            is in progress and not stale
#   GATE_IMPLEMENTATION_PENDING  true while the early draft PR records an
#                            incomplete implementation (CI is not authoritative)
#   GATE_NOW                 epoch seconds now (test injection)
#   GATE_STALE_SECONDS       in-progress state older than this is abandoned
#
# Output (key=value):
#   proceed, reason, acknowledge (public|silent), action
#   (remediate|close-episode|escalate|skip), attempt, max_attempts

set -euo pipefail

lowercase() { printf '%s' "$1" | tr '[:upper:]' '[:lower:]'; }
is_int() { case "${1:-}" in '' | *[!0-9]*) return 1 ;; *) return 0 ;; esac; }

# The same GitHub App appears as '<slug>[bot]' (REST logins) and 'app/<slug>'
# (GraphQL and some API projections). Both identify the approved automation;
# anything else does not.
normalise_login() { lowercase "$1" | sed -e 's|^app/||' -e 's|\[bot\]$||'; }

MAX_ATTEMPTS="$(printf '%s' "${GATE_MAX_ATTEMPTS:-3}" | tr -d '[:space:]')"
is_int "${MAX_ATTEMPTS}" || MAX_ATTEMPTS=3
EPISODE_ATTEMPT="${GATE_EPISODE_ATTEMPT:-0}"
is_int "${EPISODE_ATTEMPT}" || EPISODE_ATTEMPT=0
[ "${MAX_ATTEMPTS}" -ge 1 ] || { echo "proceed=false reason=remediation_max_attempts must be at least 1 acknowledge=silent action=skip"; exit 0; }
[ "${MAX_ATTEMPTS}" -le 10 ] || { echo "proceed=false reason=remediation_max_attempts must be at most 10 acknowledge=silent action=skip"; exit 0; }

# EPISODE_ATTEMPT is updated by advance_attempt/new_episode before finishing.
finish() { # $1 proceed $2 reason $3 acknowledge $4 action
  echo "proceed=$1 reason=$2 acknowledge=$3 action=$4"
  echo "attempt=${EPISODE_ATTEMPT}"
  echo "max_attempts=${MAX_ATTEMPTS}"
  exit 0
}

deny() { finish false "$1" "${2:-silent}" "${3:-skip}"; }
allow() { finish true "$1" "${2:-silent}" "${3:-remediate}"; }

advance_attempt() {
  if [ "$((EPISODE_ATTEMPT + 1))" -gt "${MAX_ATTEMPTS}" ]; then
    return 1
  fi
  EPISODE_ATTEMPT=$((EPISODE_ATTEMPT + 1))
  return 0
}

new_episode() { EPISODE_ATTEMPT=1; }

case "${GATE_REMEDIATION_EVENT:-}" in
  checks-failed | checks-passed) ;;
  *) deny "remediation_event must be checks-failed or checks-passed" silent ;;
esac

# Incomplete implementation recovery owns this PR. Passing CI on a checkpoint
# is never evidence that the acceptance criteria are met, and failing CI must
# not start a separate remediation agent while implementation is resumable.
if [ "${GATE_IMPLEMENTATION_PENDING:-false}" = true ]; then
  deny "implementation recovery is still in progress; CI remediation does not apply" silent
fi

# --- Pull-request provenance (same trust level as manual revisions) ----------
[ "${GATE_PR_STATE:-}" = open ] || deny "pull request is not open"
[ "${GATE_PR_MERGED:-false}" = false ] || deny "pull request is already merged"
[ "${GATE_PR_BASE:-}" = "${GATE_APPROVED_BASE:-}" ] || deny "pull request base is not approved"
[ "${GATE_PR_HEAD_REPOSITORY:-}" = "${GATE_EXPECTED_REPOSITORY:-}" ] ||
  deny "pull request head is not in the expected repository"
if ! [[ "${GATE_PR_HEAD_BRANCH:-}" =~ ^ai/issue-([0-9]+)$ ]]; then
  deny "pull request head is not an approved AI branch"
fi
[ "${BASH_REMATCH[1]}" = "${GATE_ISSUE_NUMBER:-}" ] ||
  deny "pull request branch does not identify the linked issue"
[ "$(normalise_login "${GATE_PR_AUTHOR:-}")" = "$(normalise_login "${GATE_EXPECTED_PR_AUTHOR:-}")" ] ||
  deny "pull request was not created by the approved automation"
[ "${GATE_PR_AUTOMATION_MARKER:-false}" = true ] || deny "pull request lacks Central AI provenance"

# The trigger may be the authorised human, the approved automation App, or the
# repository's own Actions runtime (event router, bounded retry dispatch).
# Anything else is ignored.
actor="$(lowercase "${GATE_TRIGGER_ACTOR:-}")"
author="$(lowercase "${GATE_EXPECTED_PR_AUTHOR:-}")"
author_stripped="${author%\[bot\]}"
author_stripped="${author_stripped##*app/}"
case "${actor}" in
  "$(lowercase "${GATE_REQUIRED_AUTHOR:-}")" | 'github-actions[bot]' | 'app/'"$author_stripped" | "$author_stripped"'[bot]' | "$author_stripped")
    : ;;
  *) deny "remediation trigger actor is not approved" silent ;;
esac

[ "${GATE_ISSUE_STATE:-}" = open ] || deny "linked issue is not open"
[ "$(lowercase "${GATE_ISSUE_AUTHOR:-}")" = "$(lowercase "${GATE_REQUIRED_AUTHOR:-}")" ] ||
  deny "linked issue author is not authorised"
case "${GATE_ISSUE_STATUS_CATEGORY:-}" in
  planned | started) ;;
  *) deny "linked issue is not an active AI task (status category '${GATE_ISSUE_STATUS_CATEGORY:-none}')" ;;
esac
[ "${GATE_ISSUE_BODY_NONEMPTY:-false}" = true ] || deny "linked issue description is empty"

# --- Episode bookkeeping -------------------------------------------------------
STATUS="${GATE_EPISODE_STATUS:-none}"
case "${STATUS}" in none | in_progress | completed | failed | escalated | ready-for-review | ci-retry) ;;
  *) deny "stored remediation state is invalid (status=${STATUS})" ;;
esac
EPISODE_ATTEMPT="${GATE_EPISODE_ATTEMPT:-0}"
is_int "${EPISODE_ATTEMPT}" || EPISODE_ATTEMPT=0
HEAD_SHA="${GATE_HEAD_SHA:-}"
[ -n "${HEAD_SHA}" ] || deny "current head commit is unknown"
RELATION="${GATE_HEAD_RELATION:-none}"
NOW="${GATE_NOW:-$(date +%s)}"
is_int "${NOW}" || NOW="$(date +%s)"
STALE_SECONDS="${GATE_STALE_SECONDS:-7200}"
is_int "${STALE_SECONDS}" || STALE_SECONDS=7200
UPDATED_AT="${GATE_EPISODE_UPDATED_AT:-0}"
is_int "${UPDATED_AT}" || UPDATED_AT=0
CURRENT_RUN="${GATE_CURRENT_RUN_ID:-}"
EPISODE_RUN="${GATE_EPISODE_RUN_ID:-}"

# Independent verification of the check-run state on the current head. A
# close decision may only rely on a verified API result: pending checks and
# an empty result (permission error upstream is refused by the gate) can
# never produce a false ready-for-review status.
CHECK_TOTAL="${GATE_CHECK_TOTAL:-0}"
is_int "${CHECK_TOTAL}" || CHECK_TOTAL=0
PENDING_CHECKS="${GATE_PENDING_CHECKS:-0}"
is_int "${PENDING_CHECKS}" || PENDING_CHECKS=0

SAME_HEAD=false
if [ "${RELATION}" = identical ]; then
  SAME_HEAD=true
elif [ "${GATE_EPISODE_LAST_HEAD:-}" = "${HEAD_SHA}" ]; then
  SAME_HEAD=true
elif [ "${RELATION}" = none ] && [ "${GATE_EPISODE_SHA:-}" = "${HEAD_SHA}" ]; then
  SAME_HEAD=true
fi

EPISODE_KIND="${GATE_EPISODE_KIND:-ci}"
EPISODE_IDENTITY="${GATE_EPISODE_IDENTITY:-}"
CONFLICT_IDENTITY="${GATE_CONFLICT_IDENTITY:-}"

# --- Conflict recovery is its own bounded lifecycle ---------------------------
# A conflict episode is identified by the content identity of the exact
# conflicted snapshot, not by the CI failure chain. The gate selects only
# conflict records here, so a CI escalation can neither suppress nor reset it.
# An escalation or failed attempt for the same conflict keeps its stop; a
# materially changed conflict starts a new bounded episode.
if [ "${EPISODE_KIND}" = conflict ] && [ -n "${CONFLICT_IDENTITY}" ] &&
   [ "${GATE_REMEDIATION_EVENT}" = checks-failed ]; then
  case "${STATUS}" in
    none)
      new_episode
      allow "first remediation attempt for this conflict" silent
      ;;
    escalated)
      if [ "${EPISODE_IDENTITY}" = "${CONFLICT_IDENTITY}" ]; then
        deny "conflict remediation was escalated for this exact conflict; human intervention is required" public
      fi
      new_episode
      allow "materially changed conflict starts a new bounded episode" silent
      ;;
    in_progress)
      if [ -n "${CURRENT_RUN}" ] && [ "${CURRENT_RUN}" = "${EPISODE_RUN}" ]; then
        allow "remediation run recheck for the same run" silent
      fi
      if [ "$((NOW - UPDATED_AT))" -lt "${STALE_SECONDS}" ]; then
        deny "conflict remediation is already in progress" silent
      fi
      if ! advance_attempt; then
        deny "conflict remediation in-progress state is stale and the attempt limit is reached" public escalate
      fi
      allow "taking over a stale conflict remediation state" silent
      ;;
    ready-for-review)
      if [ "${EPISODE_IDENTITY}" = "${CONFLICT_IDENTITY}" ]; then
        deny "conflict remediation episode is already closed; waiting for CI" silent
      fi
      new_episode
      allow "new conflict identity after a closed episode" silent
      ;;
    completed | failed | ci-retry)
      if [ "${EPISODE_IDENTITY}" = "${CONFLICT_IDENTITY}" ]; then
        if ! advance_attempt; then
          deny "conflict remediation attempts exhausted for this conflict" public escalate
        fi
        allow "repeated conflict: remediation attempt ${EPISODE_ATTEMPT} of ${MAX_ATTEMPTS}" silent
      fi
      new_episode
      allow "new conflict identity starts a fresh episode" silent
      ;;
    *)
      deny "stored conflict remediation state is invalid (status=${STATUS})"
      ;;
  esac
fi

# A reserved retry is tied to a single original CI run and head. Do not
# react to stale failure events while it is queued, running or not dispatched.
if [ "$STATUS" = ci-retry ] && [ "$SAME_HEAD" = true ]; then
  [ "${GATE_CI_RETRY_COMPLETE:-false}" = true ] || deny "bounded CI retry is not complete" silent
  if [ "${GATE_REMEDIATION_EVENT}" = checks-failed ]; then
    deny "bounded CI retry did not resolve the failure; human intervention required" public escalate
  fi
fi

case "${GATE_REMEDIATION_EVENT}" in
  checks-passed)
    # Close only on a verified green head: no failing checks, no pending
    # checks, and at least one completed check run.
    if [ -n "${GATE_FAILED_CHECKS:-}" ]; then
      deny "failing checks are recorded on the head; the episode stays open" silent
    fi
    if [ "${PENDING_CHECKS}" -gt 0 ]; then
      deny "${PENDING_CHECKS} checks are still pending; readiness cannot be verified yet" silent
    fi
    if [ "${CHECK_TOTAL}" -lt 1 ]; then
      deny "no completed check runs were verified on the head; readiness cannot be verified" silent
    fi
    # Readiness verification beyond the check runs: a green head alone never
    # closes an episode. Mergeability must be verified by GitHub, an unknown
    # state is pending verification (never success), and no revision or
    # remediation run may still be in flight.
    MERGEABLE="${GATE_PR_MERGEABLE:-}"
    if [ "${GATE_PR_MERGEABLE_STATE:-}" = unknown ]; then
      MERGEABLE=""
    fi
    case "${MERGEABLE}" in
      true)
        if [ "${GATE_PR_MERGEABLE_STATE:-}" = dirty ]; then
          deny "the pull request has merge conflicts that must be resolved; readiness cannot be declared" silent
        fi
        ;;
      false)
        deny "the pull request has merge conflicts that must be resolved; readiness cannot be declared" silent
        ;;
      *)
        deny "pull-request mergeability is not verified yet; readiness cannot be declared" silent
        ;;
    esac
    if [ "${GATE_REVISION_STATUS:-}" = accepted ]; then
      deny "a revision run is still in progress; readiness cannot be declared yet" silent
    fi
    if [ "${GATE_REVIEW_ACTIVE:-false}" = true ]; then
      deny "an independent review is still in progress; readiness cannot be declared yet" silent
    fi
    if [ "${STATUS}" = in_progress ] && [ "${CURRENT_RUN:-}" != "${EPISODE_RUN:-}" ] &&
      [ "$((NOW - UPDATED_AT))" -lt "${STALE_SECONDS}" ]; then
      deny "a remediation run is still in progress; readiness cannot be declared yet" silent
    fi
    # A green recovered draft still needs completion review against its issue.
    # Use the existing bounded episode state, not a new unbounded retry loop.
    if [ "${GATE_RECOVERY_CHECKPOINT:-false}" = true ] &&
       [ "${GATE_REVISION_STATUS:-}" != completed ]; then
      case "${STATUS}" in
        none) new_episode; allow "recovered draft requires completion review" silent ;;
        in_progress)
          if [ -n "${CURRENT_RUN}" ] && [ "${CURRENT_RUN}" = "${EPISODE_RUN}" ]; then
            allow "recovery completion review recheck for the same run" silent
          fi
          if ! advance_attempt; then
            deny "recovery completion review attempt limit reached" public escalate
          fi
          allow "taking over a stale recovery completion review" silent ;;
        failed)
          if ! advance_attempt; then
            deny "recovery completion review attempt limit reached" public escalate
          fi
          allow "retrying recovery completion review" silent ;;
      esac
    fi
    case "${STATUS}" in
      none) deny "no open remediation episode to close" silent ;;
      escalated)
        # A verified green exact head makes the escalation obsolete. Close the
        # episode without an agent run; bounded review and merge policy remain
        # the only routes to delivery.
        allow "exact-head checks pass; closing the escalated episode without an agent run" public close-episode ;;
      ready-for-review) deny "remediation episode is already closed as ready for review" silent ;;
      *) allow "all ${CHECK_TOTAL} completed checks pass and the pull request merges cleanly; remediation episode closed" public close-episode ;;
    esac
    ;;
  checks-failed)
    # A confirmed merge conflict prevents PR CI from running at all.
    # Treat it as actionable only when the live API independently verifies dirty.
    if [ -z "${GATE_FAILED_CHECKS:-}" ] &&
       ! { [ "${GATE_PR_MERGEABLE:-}" = false ] && [ "${GATE_PR_MERGEABLE_STATE:-}" = dirty ]; } &&
       [ "${GATE_SYNC_CONFLICT_CONFIRMED:-false}" != true ]; then
      deny "no failed checks could be verified for the current head" silent
    fi
    # A verified identical signature is actively owned by another AI PR. Defer
    # only states that would otherwise start a new coding attempt; an
    # in-progress recheck, a reserved retry and an existing escalation keep
    # their own bounded handling.
    shared_wait=false
    case "${STATUS}" in
      none | completed | failed | ready-for-review)
        [ -n "${GATE_SHARED_SOURCE:-}" ] && shared_wait=true ;;
    esac
    if [ "${shared_wait}" = true ]; then
      deny "an identical failure signature is already being remediated on PR #${GATE_SHARED_SOURCE}; waiting for that correction" public
    fi
    if [ "${GATE_REVISION_STATUS:-}" = accepted ]; then
      deny "a revision run is in progress; remediation waits for its result" silent
    fi
    if [ "${GATE_REVIEW_ACTIVE:-false}" = true ]; then
      deny "an independent review is in progress; remediation waits for its verdict" silent
    fi
    case "${STATUS}" in
      none)
        new_episode
        allow "first remediation attempt for failing checks" silent
        ;;
      in_progress)
        if [ -n "${CURRENT_RUN}" ] && [ "${CURRENT_RUN}" = "${EPISODE_RUN}" ]; then
          allow "remediation run recheck for the same run" silent
        fi
        if [ "${SAME_HEAD}" = true ] && [ "$((NOW - UPDATED_AT))" -lt "${STALE_SECONDS}" ]; then
          deny "remediation for this head is already in progress" silent
        fi
        # Abandoned state (runner died, stale takeover) consumes an attempt
        # rather than looping forever.
        if ! advance_attempt; then
          deny "in-progress remediation state is stale and the attempt limit is reached" public escalate
        fi
        allow "taking over a stale in-progress remediation state" silent
        ;;
      completed | failed | ready-for-review | ci-retry)
        if [ "${SAME_HEAD}" = true ] || [ "${RELATION}" = ahead ]; then
          # Same failure chain: the previous push did not fix the checks, or
          # the previous attempt failed without pushing.
          if ! advance_attempt; then
            deny "remediation attempts exhausted for the repeated failure" public escalate
          fi
          allow "repeated failure: remediation attempt ${EPISODE_ATTEMPT} of ${MAX_ATTEMPTS}" silent
        fi
        # The head is unrelated to the recorded episode: start a fresh episode.
        new_episode
        allow "new failure episode on a new head commit" silent
        ;;
      escalated)
        deny "remediation was escalated; human intervention is required" public skip
        ;;
    esac
    ;;
esac

# finish() always exits; this fallback keeps the contract explicit.
deny "unreachable remediation decision"
