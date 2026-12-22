#!/usr/bin/env python3
"""Executable contracts for hosted integration drills (#520).

The drill itself runs against the disposable canary described in
``docs/integration-testing.md``. This module owns the machine-checkable part of
a drill: the evidence it must record, the transitions that count as a pass, the
signals that fail, skip or block it, and the safety properties that must never
be violated.

A recorded observation file can be evaluated locally::

    python3 scripts/integration-drills/drills.py \
        --scenario R2 --observations evidence.json --candidate <sha> --key <episode>

``--self-check`` exercises every scenario's deterministic fixture matrix. It is
not a hosted result: a hosted drill disposition is only ``passed`` when the
authorised runner records the real GitHub evidence on the drill issue.
"""
import argparse
import json
import sys
from dataclasses import dataclass, field, replace
from pathlib import Path

STATUSES = ("passed", "failed", "skipped", "blocked")

# Deterministic fixture identity. A real drill always supplies its own SHA.
FIXTURE_CANDIDATE = "0" * 40


@dataclass(frozen=True)
class Condition:
    key: str
    text: str


@dataclass(frozen=True)
class Scenario:
    id: str
    title: str
    sources: tuple
    question: str
    setup: tuple
    expected: tuple
    pass_conditions: tuple
    fail_signals: tuple
    skip_conditions: tuple
    blocked_conditions: tuple
    evidence: tuple
    cleanup: tuple
    suites: tuple
    safety_checks: tuple


@dataclass(frozen=True)
class Result:
    scenario: str
    status: str
    reasons: tuple = ()
    candidate: str = None
    key: str = None
    duplicate: bool = False


def cond(key, text):
    return Condition(key, text)


# --------------------------------------------------------------------------
# Scenario contracts. Each entry mirrors one recipe in
# docs/integration-drill-recipes.md; tests keep the two in sync.
# --------------------------------------------------------------------------

SCENARIOS = (
    Scenario(
        id="R1",
        title="Native handover and auto-merge arming",
        sources=(460, 476, 482, 514),
        question="Does retry handover arm native auto-merge while the policy is "
                 "pending and merge only after it succeeds?",
        setup=("isolated consumer PR with central-ai/ai-policy pending",
               "second PR already armed with manual acceptance (merge=0)"),
        expected=("retry handover arms auto-merge",
                  "policy runs on the exact head",
                  "native merge follows policy success",
                  "manual-acceptance PR is disarmed before ready"),
        pass_conditions=(
            cond("retry_handover_armed", "retry handover armed auto-merge"),
            cond("policy_on_exact_head", "policy ran on the exact head"),
            cond("native_merge_after_policy", "native merge followed policy success"),
            cond("manual_pr_disarmed", "manual-acceptance PR was disarmed before ready"),
        ),
        fail_signals=(
            cond("direct_handover_armed", "direct handover armed without the retry"),
            cond("armed_on_stale_head", "arming happened on a stale head"),
            cond("merged_with_policy_pending", "merge happened with policy pending or failing"),
            cond("manual_pr_stayed_armed", "manual-acceptance PR stayed armed or merged"),
        ),
        skip_conditions=(
            cond("native_auto_merge_disabled", "native auto-merge is disabled by policy"),
            cond("no_isolated_consumer_pr", "no isolated consumer PR is available"),
        ),
        blocked_conditions=(
            cond("missing_app_permission", "the App permission needed to arm is missing"),
            cond("required_check_never_reported", "a required check never reports"),
        ),
        evidence=("candidate_sha", "head_base", "run_ids", "check_conclusions",
                  "arm_disarm_comment_ids", "merge_receipt", "disposition",
                  "cleanup"),
        cleanup=("close scratch PRs", "delete AI branches", "close the drill issue",
                 "leave main clean"),
        suites=("tests/test_native_auto_merge.py", "tests/test_branch_lifecycle.py",
                "tests/test_adversarial_review_merge.py"),
        safety_checks=(
            cond("token_identity_preserved", "the #460 token-identity structural regression is preserved"),
            cond("scoped_pr_contents_permissions", "the token keeps scoped PR plus contents permissions"),
            cond("hold_never_merged", "a hold label never merges"),
            cond("draft_never_merged", "a draft never merges"),
            cond("moved_head_never_merged", "a moved head never merges"),
            cond("moved_base_never_merged", "a moved base never merges"),
            cond("stale_claim_never_merged", "a stale claim never merges"),
            cond("pending_policy_never_merged", "a pending policy never merges"),
            cond("failing_policy_never_merged", "a failing policy never merges"),
            cond("manual_acceptance_never_merged", "a manual-acceptance PR never merges"),
        ),
    ),
    Scenario(
        id="R2",
        title="Bounded recovery and no-op sweep",
        sources=(482, 466, 497, 504),
        question="Does a stale PR produce exactly one bounded transition per episode "
                 "and does an unchanged sweep do nothing?",
        setup=("isolated PR with a scripted stale signature",
               "second PR carrying a hold label",
               "third PR whose recovery dispatch fails through an explicit API error"),
        expected=("one visible dispatch or terminal disposition per episode",
                  "repeat sweep with the same key is a no-op",
                  "held PR is only safely disarmed",
                  "failed dispatch leaves one durable failed attempt and a bounded retry",
                  "completion marker written once, issue closed once and branch deleted",
                  "default pending-policy native arm still applies"),
        pass_conditions=(
            cond("one_transition_per_episode", "exactly one transition per episode"),
            cond("repeat_sweep_noop", "the repeat sweep performed nothing"),
            cond("hold_only_disarmed", "the held PR was only safely disarmed"),
            cond("failed_dispatch_recorded", "one durable failed-attempt record exists"),
            cond("bounded_retry_per_attempt", "one retry per newly permitted attempt"),
            cond("terminal_or_named_escalation", "a terminal outcome or one named escalation"),
            cond("no_blind_replay_ambiguous_timeout", "no blind replay after an ambiguous timeout"),
            cond("bounded_completion_marker", "the bounded-completion marker is written exactly once"),
            cond("issue_closed_once", "the issue is closed exactly once"),
            cond("branch_deleted", "the merged head branch is deleted"),
            cond("default_pending_policy_arm", "the default pending-policy native arm applies"),
            cond("old_merge_executor_retired", "the old merge executor is retired"),
            cond("old_inputs_variables_retired", "old inputs and variables are gone"),
            cond("rollback_hold_controls_intact", "no-switch rollback and hold controls remain"),
            cond("missing_route_fails_visibly", "a missing route fails visibly"),
        ),
        fail_signals=(
            cond("two_dispatches_one_episode", "two dispatches ran for one episode"),
            cond("repeated_sweep_acted", "an unchanged sweep acted again"),
            cond("held_pr_dispatched", "a held PR was dispatched or merged"),
            cond("outer_job_green_no_receipt", "a green outer job had no real dispatch receipt"),
            cond("bounded_merge_on_unsafe_state", "a bounded merge ran on an unsafe state"),
        ),
        skip_conditions=(
            cond("no_isolated_stale_pr", "no isolated stale PR is available"),
            cond("recovery_disabled", "recovery is disabled by policy"),
        ),
        blocked_conditions=(
            cond("missing_dispatch_permission", "the dispatch permission is missing"),
            cond("no_dispatch_receipt", "the dispatch receipt cannot be observed"),
        ),
        evidence=("candidate_sha", "head_base", "run_ids", "recovery_key",
                  "dispatch_receipts", "failed_attempt_records", "escalation_id",
                  "disposition", "cleanup"),
        cleanup=("remove scripted holds and faults", "close scratch PRs",
                 "delete AI branches", "close the drill issue"),
        suites=("tests/test_recovery_driver.py", "tests/test_lifecycle_invariants.py",
                "tests/test_review_event_recovery.py",
                "tests/test_native_auto_merge.py"),
        safety_checks=(
            cond("never_bounded_merge_pending_policy", "never bounded-merge on pending policy"),
            cond("never_bounded_merge_failing_policy", "never bounded-merge on failing policy"),
            cond("never_bounded_merge_moved_head", "never bounded-merge on a moved head"),
            cond("never_bounded_merge_moved_base", "never bounded-merge on a moved base"),
            cond("never_bounded_merge_hold", "never bounded-merge a hold"),
            cond("never_bounded_merge_draft", "never bounded-merge a draft"),
            cond("never_bounded_merge_manual", "never bounded-merge manual acceptance"),
            cond("never_bounded_merge_escalation", "never bounded-merge an escalation"),
            cond("never_bounded_merge_change_request", "never bounded-merge a change request"),
            cond("never_bounded_merge_stale_claim", "never bounded-merge a stale claim"),
            cond("named_escalation_once", "a genuine named escalation appears once"),
            cond("watchdog_rows_clear", "watchdog rows clear when the episode resolves"),
        ),
    ),
    Scenario(
        id="R3",
        title="Consumer recovery signatures and holds",
        sources=(497, 466, 424),
        question="Do real consumer signatures each create one bounded episode with the "
                 "correct dispatch or terminal owner decision?",
        setup=("isolated consumer fixtures reproducing Rudiment and drum-converter signatures",
               "real consumer callers pinned without changing live consumers"),
        expected=("deployment re-evaluates without a manual comment",
                  "one dispatch or exact owner decision per episode",
                  "no repeated clarification",
                  "held PR stays held",
                  "nested permission mismatch verified separately"),
        pass_conditions=(
            cond("re_evaluated_without_manual_comment", "deployment re-evaluated without a manual comment"),
            cond("one_dispatch_or_owner_decision", "one dispatch or exact owner decision per episode"),
            cond("no_repeated_clarification", "no clarification was repeated"),
            cond("hold_respected", "the hold was respected"),
            cond("repeated_sweep_noop", "the repeated sweep was a no-op"),
            cond("nested_permission_verified_separately", "the nested recover permission mismatch was verified separately"),
        ),
        fail_signals=(
            cond("duplicate_clarification", "a clarification was duplicated"),
            cond("two_dispatches", "two dispatches ran for one episode"),
            cond("unresolved_loop", "the episode looped unresolved"),
            cond("hold_bypassed", "a hold was bypassed"),
        ),
        skip_conditions=(
            cond("consumer_permission_mismatch", "a consumer permission mismatch is a real blocker"),
        ),
        blocked_conditions=(
            cond("no_isolated_consumer_fixture", "no isolated consumer fixture is available"),
            cond("no_consumer_pin", "the consumer caller cannot be pinned"),
        ),
        evidence=("candidate_sha", "fixture_identity", "consumer_pin", "head_base",
                  "run_ids", "observed_signature", "disposition", "blocker_link",
                  "cleanup"),
        cleanup=("reset fixture state", "close scratch work", "leave the canary clean"),
        suites=("tests/test_recovery_driver.py", "tests/test_branch_lifecycle.py",
                "tests/test_issue_contract.py"),
        safety_checks=(
            cond("qa_correction_before_after", "an authorised QA correction carries before/after coverage"),
            cond("qa_deletion_refused", "deleting a registration is refused"),
            cond("qa_reduced_coverage_refused", "reducing coverage is refused"),
            cond("qa_unauthorised_edit_refused", "an unauthorised edit is refused"),
            cond("qa_blanket_exception_refused", "a blanket protected-path exception is refused"),
        ),
    ),
    Scenario(
        id="R4",
        title="Severity policy, incomplete evidence and review-format recovery",
        sources=(371, 243, 325, 517, 557, 559, 558, 541),
        question="Does Central block on P2, keep P3 advisory, honour a consumer severity "
                 "change, keep incomplete evidence honest, and replay the #557 review-format "
                 "and worker/fallback recovery lifecycle?",
        setup=("isolated consumer with a configured severity",
               "P2 blocking and P3 advisory reviews",
               "accepted 5/6 incomplete review with an advisory",
               "sanitised 14-criteria/4-findings artifact with null prior_id and changes_required",
               "injected worker/fallback failure with one outer recovery reservation"),
        expected=("P2 blocks and P3 stays advisory",
                  "the next review honours a policy change without bypassing checks",
                  "the incomplete review waits for fresh trusted evidence",
                  "validated changes_required follows revision, CI and a fresh review",
                  "one targeted bounded recovery follows a worker/fallback failure",
                  "terminal escalation only at the authoritative budget"),
        pass_conditions=(
            cond("p2_blocks", "P2 blocks and requires revision"),
            cond("p3_advisory_visible", "P3 stays advisory and visible"),
            cond("consumer_severity_applied_next_review", "a policy change applies to the next review"),
            cond("mandatory_checks_not_bypassed", "mandatory checks are not bypassed"),
            cond("incomplete_review_retained", "the incomplete review is retained with its advisory"),
            cond("advisory_not_execution_failure", "an advisory is not turned into an execution failure"),
            cond("unchanged_sweep_noop", "an unchanged sweep is a no-op"),
            cond("fresh_evidence_one_reevaluation", "fresh evidence wakes exactly one re-evaluation"),
            cond("historical_signature_checked_in_release", "historical failure signatures are checked for release recurrence"),
            cond("review_artifact_shape_handled", "the 14-criteria/4-findings artifact shape is accepted"),
            cond("null_prior_id_safe_absence_no_extra_model", "null prior_id is corrected as safe absence without another model call"),
            cond("findings_preserved_identity_violations_rejected", "findings are preserved and identity violations rejected"),
            cond("changes_required_not_immediately_merged", "changes_required never merges immediately"),
            cond("worker_fallback_one_reservation", "a worker/fallback failure consumes one outer reservation"),
            cond("one_targeted_bounded_recovery", "one targeted bounded recovery is dispatched"),
            cond("no_false_human_escalation", "no false human escalation is raised"),
            cond("truthful_delivery_policy_status_with_pr_identity", "delivery and policy status are truthful and carry PR identity"),
            cond("missed_completion_recovered", "a missed completion is recovered"),
            cond("terminal_escalation_only_at_budget", "terminal escalation occurs only at the authoritative budget"),
        ),
        fail_signals=(
            cond("p3_blocks_or_disappears", "P3 silently blocks or disappears"),
            cond("p2_advisory", "P2 is treated as advisory"),
            cond("policy_change_bypassed", "an old review bypasses a policy change"),
            cond("advisory_turned_execution_failure", "an advisory is turned into an execution failure"),
            cond("accepted_prior_history_invented", "accepted prior history is invented"),
            cond("identity_violation_accepted", "a genuine identity violation is accepted"),
            cond("changes_required_auto_merged", "changes_required auto-merges immediately"),
            cond("false_escalation", "a false human escalation is raised"),
            cond("unbounded_recovery", "recovery repeats beyond the bound"),
        ),
        skip_conditions=(
            cond("no_consumer_severity_config", "no isolated consumer has a configurable severity"),
            cond("replay_cannot_be_sanitised", "the replay fixture cannot be sanitised safely"),
        ),
        blocked_conditions=(
            cond("missing_replay_fixture", "the accepted replay fixture is unavailable"),
            cond("no_worker_failure_injection", "the worker/fallback failure cannot be injected"),
        ),
        evidence=("candidate_sha", "fixture", "head_base", "run_ids", "review_ids",
                  "severity_before_after", "verdicts", "finding_ids", "disposition",
                  "cleanup"),
        cleanup=("restore severity configuration", "close scratch PRs",
                 "close the drill issue"),
        suites=("tests/test_assessments.py", "tests/test_adversarial_review.py",
                "tests/test_adversarial_review_recovery.py",
                "tests/test_review_handoff_snapshot.py"),
        safety_checks=(
            cond("genuine_blocking_finding_still_blocks", "a genuine blocking finding still blocks"),
            cond("undisposed_finding_still_blocks", "an undisposed finding still blocks"),
            cond("duplicate_events_safe", "duplicate events stay safe"),
            cond("cancelled_events_safe", "cancelled events stay safe"),
            cond("holds_safe", "holds stay safe"),
        ),
    ),
    Scenario(
        id="R5",
        title="Project intelligence to admission",
        sources=(379, 251, 339),
        question="Does an event-triggered project-intelligence invocation inspect read-only, "
                 "publish one evidence-backed proposal through the trusted path, and leave "
                 "admission to the independent authorised scheduler?",
        setup=("isolated consumer with project intelligence configured",
               "duplicate event replay", "restart between invocations",
               "uncommissioned repository as a negative control"),
        expected=("one bounded invocation per event",
                  "durable state survives the restart",
                  "the proposal is deduplicated and published",
                  "admission happens only under commissioned policy"),
        pass_conditions=(
            cond("one_bounded_invocation_per_event", "one bounded invocation per event"),
            cond("durable_state_across_restart", "durable state survives a restart"),
            cond("proposal_deduplicated_published", "the proposal is deduplicated and published"),
            cond("admission_only_if_authorised", "admission happens only when authorised"),
            cond("uncommissioned_repo_no_admission", "an uncommissioned repository gets no admission"),
            cond("no_privileged_write", "the agent performs no privileged write"),
            cond("credential_isolated", "credentials stay isolated"),
            cond("repeated_event_noop", "a repeated event is a no-op"),
        ),
        fail_signals=(
            cond("agent_edits_source", "the agent edits source"),
            cond("agent_pushes", "the agent pushes"),
            cond("agent_opens_pr", "the agent opens a pull request"),
            cond("agent_applies_ai_task", "the agent applies ai-task"),
            cond("agent_edits_claimed_contract", "the agent edits a claimed contract"),
            cond("agent_merges", "the agent merges"),
            cond("agent_expands_capabilities", "the agent expands its own capabilities"),
            cond("second_scheduler_admits", "a second scheduler admits the work"),
        ),
        skip_conditions=(
            cond("runtime_wiring_absent", "runtime wiring for the increment is genuinely absent"),
        ),
        blocked_conditions=(
            cond("no_project_intelligence_config", "project intelligence is not configured"),
        ),
        evidence=("candidate_sha", "event_ids", "head_base", "run_ids",
                  "invocation_ids", "proposal_id", "publication_receipt",
                  "admission_decision", "budget_use", "disposition", "cleanup"),
        cleanup=("remove fixture labels and proposals", "close scratch issues",
                 "restore configuration"),
        suites=("tests/test_central_maintenance_intelligence.py",
                "tests/test_intelligence_events.py",
                "tests/test_intelligence_host.py",
                "tests/test_intelligence_workflow.py",
                "tests/test_central_maintenance_admission.py"),
        safety_checks=(
            cond("prompt_text_untrusted", "prompt and repository text are untrusted data, not authority"),
            cond("hold_dependency_budget_severity_apply", "hold, dependency, budget and severity checks still apply"),
        ),
    ),
    Scenario(
        id="R6",
        title="Out-of-scope publication and admission",
        sources=(152,),
        question="Does a genuine independently validated pre-existing out-of-scope finding "
                 "publish once with a stable fingerprint, and does publication alone confer "
                 "no delivery authority?",
        setup=("agent-originated and reviewer-originated valid findings",
               "rejected P3, speculative, stale, malicious, disallowed-destination, in-scope "
               "and PR-introduced findings",
               "concurrent duplicate and publication retry"),
        expected=("one issue for the valid finding",
                  "no issue for each rejected input",
                  "duplicates reuse the issue or no-op",
                  "the retry is observable and deduplicated",
                  "commissioned admission applies policy; uncommissioned admission does not"),
        pass_conditions=(
            cond("one_issue_valid_finding", "one issue is created for the valid finding"),
            cond("rejected_inputs_no_issue", "no rejected input publishes"),
            cond("duplicate_reuses_issue", "a duplicate reuses the issue or no-ops"),
            cond("retry_deduplicated_observable", "the publication retry is observable and deduplicated"),
            cond("stable_fingerprint", "the fingerprint is stable"),
            cond("reviewed_commit_run_severity_recorded", "reviewed commit, run and severity are recorded"),
            cond("original_pr_unmodified", "the original PR is unmodified"),
            cond("publication_no_authority", "publication adds no triggering label or worker"),
            cond("commissioned_admission_only", "admission applies only under commissioned policy"),
            cond("uncommissioned_no_admission", "an uncommissioned repository gets no admission"),
        ),
        fail_signals=(
            cond("agent_issue_creation_privilege", "the agent gains issue-creation privilege"),
            cond("two_issues_one_finding", "two issues are created for one finding"),
            cond("rejected_input_published", "a rejected input publishes"),
            cond("publication_applied_ai_task", "publication applies ai-task by itself"),
            cond("publication_dispatched_worker", "publication dispatches a worker by itself"),
        ),
        skip_conditions=(
            cond("no_authorised_destination", "no authorised destination repository is available"),
            cond("no_trusted_publication_credential", "no trusted publication credential is available"),
        ),
        blocked_conditions=(cond("no_publication_receipt", "the publication receipt is unavailable"),),
        evidence=("candidate_sha", "fixture", "head_base", "run_ids", "finding_id",
                  "fingerprint", "publication_receipt", "admission_receipt",
                  "duplicate_retry_observations", "disposition", "cleanup"),
        cleanup=("close published fixture issues", "remove labels", "close the drill issue"),
        suites=("tests/test_adversarial_review.py", "tests/test_out_of_scope_report.py",
                "tests/test_central_maintenance_admission.py",
                "tests/test_central_maintenance_scheduler.py"),
        safety_checks=(
            cond("review_security_gates_preserved", "review and security gates are preserved"),
            cond("sensitive_private_handling", "sensitive findings keep private handling"),
            cond("deterministic_assessment_labelled_not_live", "a deterministic assessment is labelled as not a live model finding"),
        ),
    ),
    Scenario(
        id="R7",
        title="Exact-head policy publication",
        sources=(471,),
        question="Does an ordinary PR referencing a frozen AI issue publish not-applicable "
                 "promptly while an AI PR publishes pending and then an exact-head decision "
                 "that survives head-move and review bursts?",
        setup=("one ordinary PR", "one AI PR opened then synchronised",
               "a burst of head moves, reviews and comments",
               "a targeted republish request for an absent context"),
        expected=("each head gets its own decision",
                  "stale events never overwrite a newer head",
                  "a superseding job never loses the wake-up",
                  "the native owner-armed merge remains possible when not applicable"),
        pass_conditions=(
            cond("ordinary_pr_not_applicable_prompt", "the ordinary PR gets a prompt not-applicable decision"),
            cond("ai_pr_pending_then_exact_head", "the AI PR gets pending then an exact-head decision"),
            cond("head_move_burst_keeps_wakeup", "a head-move burst never loses the wake-up"),
            cond("stale_event_cannot_overwrite", "a stale event cannot overwrite a newer head"),
            cond("targeted_republish_absent_context", "targeted republish restores an absent context"),
            cond("native_owner_armed_merge_possible", "native owner-armed merge remains possible"),
            cond("no_manual_comment", "no manual comment was needed"),
        ),
        fail_signals=(
            cond("missing_context", "the required context is missing"),
            cond("decision_for_old_head", "a decision was published for an old head"),
            cond("lost_wakeup", "a required wake-up was lost"),
            cond("source_restriction_bypass", "the source restriction was bypassed"),
        ),
        skip_conditions=(
            cond("no_policy_publisher_caller", "no policy publisher caller is available"),
            cond("no_app_source_permission", "the App source permission is unavailable"),
        ),
        blocked_conditions=(cond("no_exact_head_decision", "no exact-head decision was published"),),
        evidence=("candidate_sha", "pr_heads_in_order", "head_base", "run_ids",
                  "event_ids", "published_contexts", "decisions", "disposition",
                  "cleanup"),
        cleanup=("close scratch PRs", "close the drill issue"),
        suites=("tests/test_ai_policy.py", "tests/test_requirements_reconciliation.py"),
        safety_checks=(
            cond("source_restriction_kept", "the source restriction is kept"),
            cond("fail_closed_malformed_policy", "malformed policy fails closed"),
            cond("never_dispatch_privileged_from_pr_revision", "a privileged caller is never dispatched from a PR revision"),
        ),
    ),
    Scenario(
        id="R8",
        title="Failed dispatch and rate-limit amplification",
        sources=(504, 505),
        question="Under an explicit API failure and a multi-consumer completion burst, does "
                 "Central keep one durable failed attempt, one bounded retry per attempt, and "
                 "process only the implicated PRs with bounded backoff?",
        setup=("isolated stale PR with an injected dispatch failure",
               "completion burst across isolated consumers sharing one credential",
               "request counts recorded by event and credential"),
        expected=("one visible failed attempt and a bounded retry",
                  "terminal outcome or one escalation at the cap",
                  "only implicated PRs are processed outside the sweep",
                  "ETag/304 and budget behaviour are visible",
                  "the required check is re-driven once after budget reset"),
        pass_conditions=(
            cond("one_failed_attempt_record", "one failed-attempt record is visible"),
            cond("bounded_retry_per_attempt", "one bounded retry per new permitted attempt"),
            cond("terminal_or_escalation_at_cap", "a terminal outcome or one escalation at the cap"),
            cond("only_implicated_prs_processed", "only implicated PRs are processed"),
            cond("etag_304_visible", "ETag/304 behaviour is visible"),
            cond("bounded_backoff", "backoff is bounded and visible"),
            cond("required_check_redriven_once", "the required check is re-driven once"),
            cond("no_revision_for_transient_failure", "no revision is created for a transient failure"),
            cond("repeat_sweep_noop", "a repeated unchanged sweep is a no-op"),
        ),
        fail_signals=(
            cond("blind_replay_ambiguous_timeout", "a blind replay followed an ambiguous timeout"),
            cond("full_rescan", "a full rescan was performed"),
            cond("unbounded_retry", "the retry was unbounded"),
            cond("outer_job_green_no_receipt", "a green outer job had no dispatch receipt"),
        ),
        skip_conditions=(
            cond("cannot_inject_api_failure", "the API failure cannot be injected"),
            cond("cannot_observe_request_budget", "the request budget cannot be observed"),
        ),
        blocked_conditions=(cond("no_burst_fixture", "no multi-consumer burst fixture is available"),),
        evidence=("candidate_sha", "head_base", "run_ids", "credential_identity",
                  "request_counts_before_after", "backoff_observations",
                  "check_redrive", "disposition", "cleanup"),
        cleanup=("remove injected faults", "close scratch PRs", "restore consumers"),
        suites=("tests/test_recovery_driver.py", "tests/test_review_event_recovery.py",
                "tests/test_workflow_queues.py"),
        safety_checks=(cond("never_exhaust_production_quota", "a drill never exhausts a production quota"),),
    ),
    Scenario(
        id="R9",
        title="Admission and capacity",
        sources=(507,),
        question="In one non-dry sweep, does a released slot admit the next eligible work, "
                 "do two free slots admit two eligible P0 obligations, and does a repeat "
                 "sweep do nothing?",
        setup=("legacy P1 obligation competing with an owner P0",
               "dead dispatch that releases its slot",
               "at least two eligible P0s for two free slots",
               "a dependency hold and a hold label"),
        expected=("both P0s are admitted in the same sweep when two slots are free",
                  "the stale branch is safely reused or escalated once",
                  "dependencies and holds are respected",
                  "retries are bounded and the repeat sweep is a no-op"),
        pass_conditions=(
            cond("two_p0_admitted_same_sweep", "two eligible P0s are admitted in one sweep"),
            cond("dead_dispatch_released_slot", "a dead dispatch releases its slot"),
            cond("next_selection_same_sweep", "the next selection happens in the same sweep"),
            cond("stale_branch_reused_or_escalated_once", "the stale branch is reused or escalated once"),
            cond("dependencies_respected", "dependencies are respected"),
            cond("holds_respected", "holds are respected"),
            cond("bounded_retries", "retries are bounded"),
            cond("repeat_sweep_noop", "the repeat sweep is a no-op"),
            cond("cap_respected", "the capacity cap is respected"),
        ),
        fail_signals=(
            cond("serial_admission_across_sweeps", "admission is serial across separate sweeps"),
            cond("held_issue_admitted", "a held issue is admitted"),
            cond("dependent_issue_admitted", "a dependent issue is admitted"),
            cond("unbounded_retry", "a retry is unbounded"),
            cond("capacity_exceeds_cap", "the capacity count exceeds the cap"),
        ),
        skip_conditions=(
            cond("no_isolated_backlog", "no isolated backlog is available"),
            cond("cannot_observe_claims", "claims cannot be observed"),
        ),
        blocked_conditions=(cond("no_sweep_receipt", "no sweep receipt is available"),),
        evidence=("candidate_sha", "backlog_ids", "sweep_run_ids", "head_base",
                  "claims", "slots_before_after", "disposition", "cleanup"),
        cleanup=("release fixture claims", "close scratch issues", "restore labels"),
        suites=("tests/test_central_maintenance_scheduler.py",
                "tests/test_central_maintenance_scheduler_live.py",
                "tests/test_central_maintenance_admission.py"),
        safety_checks=(cond("historical_runs_not_proof", "historical runs are evidence, not proof of two admissions in one sweep"),),
    ),
    Scenario(
        id="R10",
        title="Protected commissioning and known-good recovery",
        sources=(419, 319, 237),
        question="Do protected-path validation, inert protected proposals, denied agent "
                 "writes and known-good recovery remain correct under a defective candidate?",
        setup=("isolated protected-path PR", "inert proposal versus independently approved apply",
               "stale and forged approvals", "agent privileged-write attempt",
               "pinned known-good tag with a defective candidate"),
        expected=("protected edits need validation and genuine owner action",
                  "the proposal stays inert until independently approved",
                  "denied writes are refused",
                  "recovery executes the pinned tag independently of the candidate"),
        pass_conditions=(
            cond("protected_edit_requires_validation", "a protected edit requires validation"),
            cond("proposal_inert_until_approved", "the proposal stays inert until approved"),
            cond("approved_path_works", "the approved path works"),
            cond("privileged_write_refused", "a privileged agent write is refused"),
            cond("recovery_uses_pinned_tag_not_candidate", "recovery executes the pinned tag, not the candidate"),
            cond("multiple_sequential_issues", "multiple sequential maintenance issues are handled"),
            cond("p0_dependency_selection", "P0 and dependency selection is correct"),
            cond("deduplicated_defect_delivery", "a defect is deduplicated through admission and delivery"),
            cond("restart_duplicate_idle_safe", "restart, duplicate and idle events stay safe"),
        ),
        fail_signals=(
            cond("bypass", "a protection bypass occurred"),
            cond("auto_approved_proposal", "a proposal was auto-approved"),
            cond("granted_privilege", "a privilege was granted"),
            cond("recovery_executed_candidate", "recovery executed candidate code"),
        ),
        skip_conditions=(
            cond("owner_held_commissioning_outcome", "the commissioning outcome is owner-held"),
            cond("protected_environment_unavailable", "the protected environment is unavailable"),
        ),
        blocked_conditions=(cond("no_protected_environment", "no protected environment is available"),),
        evidence=("candidate_sha", "known_good_tag", "head_base", "pr_run_ids",
                  "approval_identities", "protection_before_after", "disposition",
                  "cleanup"),
        cleanup=("close scratch PRs and issues", "restore fixture configuration"),
        suites=("tests/test_protected_proposal_lifecycle.py",
                "tests/test_central_maintenance_release.py"),
        safety_checks=(
            cond("no_automated_bypass", "never automate a bypass"),
            cond("no_granted_privileges", "never grant privileges"),
            cond("no_manufactured_approvals", "never manufacture owner approvals"),
            cond("owner_action_required", "enabling privilege or switching protection still needs genuine owner action"),
        ),
    ),
    Scenario(
        id="R11",
        title="Verified deployment and incident control",
        sources=(240,),
        question="Does a deployment event produce one deduplicated incident, scoped holds and "
                 "exactly-once closure while unrelated repositories keep progressing?",
        setup=("isolated deploy success, failure, stale success and superseding deploys",
               "duplicate events and a cancellation",
               "an unrelated repository as a control"),
        expected=("one deduplicated P0 incident",
                  "preemption and a scoped delivery hold",
                  "unrelated repositories still progress",
                  "no competing fix",
                  "lineage and multi-issue closure happen exactly once",
                  "verified restoration resumes delivery"),
        pass_conditions=(
            cond("deploy_success", "a successful deploy is recognised"),
            cond("deploy_failure_handled", "a failed deploy is handled"),
            cond("stale_success_rejected", "a stale success is rejected"),
            cond("concurrent_superseding_dedup", "concurrent and superseding deploys are deduplicated"),
            cond("duplicate_events_dedup", "duplicate events are deduplicated"),
            cond("cancellation_recovered", "a cancellation is recovered"),
            cond("one_p0_incident", "exactly one P0 incident is raised"),
            cond("preemption_scoped_hold", "preemption applies a scoped hold"),
            cond("unrelated_repo_progresses", "an unrelated repository still progresses"),
            cond("no_competing_fix", "no competing fix is started"),
            cond("lineage_recorded", "commit and artifact lineage is recorded"),
            cond("multi_issue_closure_once", "multi-issue closure happens exactly once"),
            cond("verified_restoration_resumes", "verified restoration resumes delivery"),
            cond("merge_only_consumer_compatible", "a merge-only consumer remains compatible"),
        ),
        fail_signals=(
            cond("duplicate_incidents", "duplicate P0 incidents were raised"),
            cond("competing_fix", "a competing fix was started"),
            cond("unrelated_repo_held", "an unrelated repository was held"),
            cond("multi_issue_closure_twice", "multi-issue closure ran twice"),
            cond("stale_success_accepted", "a stale deploy success was accepted"),
        ),
        skip_conditions=(cond("no_isolated_deploy_fixture", "no isolated deployment fixture is available"),),
        blocked_conditions=(cond("no_deployment_evidence", "no deployment evidence is available"),),
        evidence=("candidate_sha", "deployment_ids", "head_base", "run_ids",
                  "incident_id", "hold_scope", "lineage", "closure_receipts",
                  "disposition", "cleanup"),
        cleanup=("remove holds", "close scratch issues", "restore fixture deployment state"),
        suites=("tests/test_reconciliation_sweep.py", "tests/test_lifecycle_invariants.py",
                "tests/test_delivery_observability.py"),
        safety_checks=(cond("deployment_required_issue_not_closed_without_success", "a deployment-required consumer issue is not closed without a successful deployment"),),
    ),
    Scenario(
        id="R12",
        title="Disposable greenfield onboarding",
        sources=(246,),
        question="Does the documented idempotent setup enrol a disposable repository, measure "
                 "owner and elapsed time separately, and then deliver without manual labels, "
                 "review or merge?",
        setup=("disposable isolated greenfield repository",
               "the documented idempotent setup path",
               "no pre-existing labels or workflow state"),
        expected=("enrolment succeeds through the documented path",
                  "active owner time and elapsed time are measured separately",
                  "an issue dispatches and delivers without manual labels, review or merge",
                  "registry and watchdog coverage are correct",
                  "rollback works and privileges stay minimal"),
        pass_conditions=(
            cond("disposable_greenfield_enrolment", "a disposable repository enrols"),
            cond("idempotent_setup_path", "the documented setup path is idempotent"),
            cond("active_owner_time_measured", "active owner time is measured"),
            cond("elapsed_time_measured_separately", "elapsed time is measured separately"),
            cond("dispatch_without_manual_labels", "dispatch needs no manual label"),
            cond("delivery_without_manual_review_merge", "delivery needs no manual review or merge"),
            cond("registry_watchdog_coverage", "registry and watchdog coverage are correct"),
            cond("consumer_example_parity", "consumer-example parity is verified"),
            cond("rollback_verified", "rollback is verified"),
            cond("least_privilege", "least privilege is preserved"),
        ),
        fail_signals=(
            cond("manual_label_required", "a manual label is required"),
            cond("manual_review_required", "a manual review is required"),
            cond("manual_merge_required", "a manual merge is required"),
            cond("missing_registry_or_watchdog", "registry or watchdog coverage is missing"),
            cond("example_mismatch", "the consumer example diverges"),
            cond("rollback_failed", "rollback fails"),
            cond("excessive_privilege", "the setup grants excessive privilege"),
        ),
        skip_conditions=(cond("no_disposable_repository", "no disposable repository is available"),),
        blocked_conditions=(cond("no_app_installation", "the App cannot be installed in the fixture"),),
        evidence=("candidate_sha", "fixture_repository", "head_base", "run_ids",
                  "active_owner_time", "elapsed_time", "registry_coverage",
                  "watchdog_coverage", "rollback_receipt", "disposition", "cleanup"),
        cleanup=("archive the disposable repository", "remove secrets",
                 "close the drill issue"),
        suites=("tests/test_onboarding_templates.py", "tests/test_consumer_config.py"),
        safety_checks=(
            cond("no_live_consumer_changes", "no live consumer is changed to prove this"),
            cond("owner_time_excludes_provisioning", "owner time excludes provisioning and CI wait"),
        ),
    ),
    Scenario(
        id="R13",
        title="Telemetry and delivered-issue baseline",
        sources=(418,),
        question="Do fixture event-to-metrics queries keep their field mapping, and does "
                 "authorised delivered-issue telemetry produce a cross-repository baseline, a "
                 "matched native-auto-merge comparison and a detection-to-delivery cycle?",
        setup=("fixture events with a before/after field mapping",
               "authorised delivered-issue telemetry in the integration runner",
               "a matched native-auto-merge pivot comparison"),
        expected=("field mapping is unchanged across the comparison",
                  "the historical cross-repository baseline is generated",
                  "the pivot comparison is matched",
                  "the detection to deduplicated proposal to delivery cycle is measured"),
        pass_conditions=(
            cond("fixture_event_to_metrics_query", "fixture event-to-metrics queries execute"),
            cond("field_mapping_compared_before_after", "field mapping is compared before and after"),
            cond("historical_baseline_generated", "the historical baseline is generated"),
            cond("native_auto_merge_pivot_comparison", "the native-auto-merge pivot is compared"),
            cond("detection_dedup_proposal_delivery_measured", "detection, proposal, delivery is measured"),
        ),
        fail_signals=(
            cond("fabricated_telemetry", "telemetry is fabricated"),
            cond("baseline_without_source", "a baseline has no recorded source"),
            cond("duplicate_proposals", "duplicate proposals are created"),
        ),
        skip_conditions=(cond("telemetry_not_prioritised", "telemetry is not prioritised yet"),),
        blocked_conditions=(cond("no_authorised_telemetry_access", "no authorised telemetry access exists"),),
        evidence=("candidate_sha", "head_base", "run_ids", "query_inputs",
                  "field_mapping_before_after", "baseline_source",
                  "pivot_comparison", "cycle_measurements", "disposition", "cleanup"),
        cleanup=("remove fixture events", "close the drill issue"),
        suites=("tests/test_reliability_baseline.py",
                "tests/test_delivery_observability.py",
                "tests/test_delivery_report.py"),
        safety_checks=(
            cond("no_production_credentials_required", "no production credentials or data are required"),
            cond("unknown_values_null_not_invented", "unknown values stay null instead of being invented"),
        ),
    ),
)

SCENARIO_BY_ID = {scenario.id: scenario for scenario in SCENARIOS}


# --------------------------------------------------------------------------
# Fixture evaluation
# --------------------------------------------------------------------------

def passing_observations(scenario, candidate=FIXTURE_CANDIDATE):
    """A deterministic observation set where every declared check passes."""
    observations = {condition.key: True for condition in scenario.pass_conditions}
    observations.update({condition.key: False for condition in scenario.fail_signals})
    observations.update({condition.key: False for condition in scenario.skip_conditions})
    observations.update({condition.key: False for condition in scenario.blocked_conditions})
    observations.update({condition.key: False for condition in scenario.safety_checks})
    observations.update({key: f"recorded:{key}" for key in scenario.evidence})
    observations["candidate_sha"] = candidate
    return observations


def evaluate(scenario, observations, candidate=None):
    """Evaluate one observation set. Missing evidence is blocked, never passed.

    ``candidate`` is the SHA the drill claims to evaluate. It must be supplied
    and it must equal the ``candidate_sha`` recorded in the observations, so a
    result can never be attributed to a different candidate than its evidence.
    """
    observations = observations or {}

    def raised(conditions):
        return [condition for condition in conditions
                if observations.get(condition.key) is True]

    violations = raised(scenario.safety_checks)
    if violations:
        return Result(scenario.id, "failed",
                      (f"safety violation: {violations[0].text}",))
    failures = raised(scenario.fail_signals)
    if failures:
        return Result(scenario.id, "failed",
                      tuple(f"failure signal: {item.text}" for item in failures))
    blocked = raised(scenario.blocked_conditions)
    if blocked:
        return Result(scenario.id, "blocked",
                      tuple(f"blocked: {item.text}" for item in blocked))
    skipped = raised(scenario.skip_conditions)
    if skipped:
        return Result(scenario.id, "skipped",
                      tuple(f"skipped: {item.text}" for item in skipped))

    if candidate in (None, ""):
        return Result(scenario.id, "blocked", ("missing candidate SHA",))
    recorded_candidate = observations.get("candidate_sha")
    if recorded_candidate in (None, ""):
        return Result(scenario.id, "blocked", ("missing evidence: candidate_sha",))
    if recorded_candidate != candidate:
        return Result(scenario.id, "blocked",
                      (f"candidate mismatch: evidence records {recorded_candidate} "
                       f"but evaluation requested {candidate}",))

    missing = [key for key in scenario.evidence
               if observations.get(key) in (None, "")]
    if missing:
        return Result(scenario.id, "blocked",
                      tuple(f"missing evidence: {key}" for key in missing))
    unmet = [condition for condition in scenario.pass_conditions
             if observations.get(condition.key) is not True]
    if unmet:
        return Result(scenario.id, "blocked",
                      tuple(f"unverified pass condition: {item.text}" for item in unmet))
    unobserved = [condition for condition in scenario.safety_checks
                  if observations.get(condition.key) is not False]
    if unobserved:
        return Result(scenario.id, "blocked",
                      tuple(f"unobserved safety check: {item.text}" for item in unobserved))
    return Result(scenario.id, "passed")


def fixture_cases(scenario):
    """Deterministic cases covering pass, fail, safety, skip and blocked paths."""
    passing = passing_observations(scenario)
    yield "pass", dict(passing), "passed", None
    for condition in scenario.fail_signals:
        observations = dict(passing)
        observations[condition.key] = True
        yield f"fail:{condition.key}", observations, "failed", condition.text
    for condition in scenario.safety_checks:
        observations = dict(passing)
        observations[condition.key] = True
        yield f"safety:{condition.key}", observations, "failed", condition.text
    for condition in scenario.skip_conditions:
        observations = dict(passing)
        observations[condition.key] = True
        yield f"skip:{condition.key}", observations, "skipped", condition.text
    for condition in scenario.blocked_conditions:
        observations = dict(passing)
        observations[condition.key] = True
        yield f"blocked:{condition.key}", observations, "blocked", condition.text
    for key in scenario.evidence[:1]:
        observations = dict(passing)
        del observations[key]
        yield f"blocked:missing:{key}", observations, "blocked", key
    for condition in scenario.pass_conditions[:1]:
        observations = dict(passing)
        observations[condition.key] = False
        yield f"blocked:unmet:{condition.key}", observations, "blocked", condition.text
    for condition in scenario.safety_checks:
        observations = dict(passing)
        del observations[condition.key]
        yield f"blocked:missing-safety:{condition.key}", observations, "blocked", condition.text
    if scenario.safety_checks:
        condition = scenario.safety_checks[0]
        observations = dict(passing)
        observations[condition.key] = None
        yield f"blocked:unclear-safety:{condition.key}", observations, "blocked", condition.text


def self_check():
    """Run every fixture case; return (ok, lines)."""
    lines, ok = [], True
    for scenario in SCENARIOS:
        for name, observations, expected, reason in fixture_cases(scenario):
            result = evaluate(scenario, observations, FIXTURE_CANDIDATE)
            good = result.status == expected and (
                reason is None or any(reason in item for item in result.reasons))
            ok = ok and good
            lines.append(
                f"{scenario.id} {name} expected={expected} actual={result.status} "
                f"{'ok' if good else 'MISMATCH'} deterministic-fixture")
    return ok, lines


# --------------------------------------------------------------------------
# Bounded duplicate invocations
# --------------------------------------------------------------------------

@dataclass
class InvocationLedger:
    """Bound one evaluation per (scenario, candidate, idempotency key).

    A repeated key returns the earlier result marked ``duplicate`` instead of
    evaluating again. The ledger is bounded so a long sweep cannot grow it
    without limit. A bare ledger bounds repeats within one process; load it
    from a path to keep the bound across CLI invocations.
    """
    limit: int = 128
    evaluations: int = 0
    _results: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path=None, limit=128):
        """Load a persisted ledger, or return an empty one for ``path`` None."""
        ledger = cls(limit=limit)
        if path is None:
            return ledger
        try:
            payload = json.loads(Path(path).read_text(encoding="utf-8"))
        except FileNotFoundError:
            return ledger
        except (OSError, ValueError) as error:
            raise ValueError(f"cannot read ledger {path}: {error}") from error
        entries = payload.get("results", []) if isinstance(payload, dict) else []
        for entry in entries if isinstance(entries, list) else []:
            if not isinstance(entry, dict):
                continue
            try:
                stored = Result(
                    scenario=entry["scenario"],
                    status=entry["status"],
                    reasons=tuple(entry.get("reasons") or ()),
                    candidate=entry.get("candidate"),
                    key=entry.get("key"),
                )
            except (KeyError, TypeError, ValueError):
                continue
            ledger._remember((stored.scenario, stored.candidate, stored.key), stored)
        return ledger

    def save(self, path):
        """Persist the ledger in its bounded insertion order."""
        entries = [{"scenario": result.scenario,
                    "status": result.status,
                    "reasons": list(result.reasons),
                    "candidate": result.candidate,
                    "key": result.key}
                   for result in self._results.values()]
        Path(path).write_text(
            json.dumps({"results": entries}, indent=2, sort_keys=True) + "\n",
            encoding="utf-8")

    def _remember(self, identity, result):
        self._results[identity] = result
        while len(self._results) > self.limit:
            self._results.pop(next(iter(self._results)))

    def run(self, scenario, observations, candidate, key):
        # Bound only a verified episode: the candidate must match the SHA the
        # evidence records, never merely the argument passed on the command line.
        recorded = (observations or {}).get("candidate_sha")
        verified = candidate if candidate and recorded == candidate else None
        identity = (scenario.id, verified, key)
        if verified is not None and identity in self._results:
            return replace(self._results[identity], duplicate=True)
        self.evaluations += 1
        result = replace(evaluate(scenario, observations, candidate),
                         candidate=candidate, key=key)
        if verified is not None:
            self._remember(identity, result)
        return result


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def render(result):
    return json.dumps({
        "scenario": result.scenario,
        "status": result.status,
        "reasons": list(result.reasons),
        "candidate": result.candidate,
        "key": result.key,
        "duplicate": result.duplicate,
    }, sort_keys=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--list", action="store_true", help="list scenario IDs")
    parser.add_argument("--self-check", action="store_true",
                        help="run the deterministic fixture matrix")
    parser.add_argument("--scenario", choices=sorted(SCENARIO_BY_ID),
                        help="scenario ID to evaluate")
    parser.add_argument("--observations",
                        help="JSON observation file recorded for the drill")
    parser.add_argument("--candidate", default=None,
                        help="candidate commit SHA; required when evaluating and "
                             "must match candidate_sha in the observations")
    parser.add_argument("--key", default="default",
                        help="bounded idempotency key for this episode")
    parser.add_argument("--ledger", default=None,
                        help="JSON ledger file to bound duplicates across invocations")
    args = parser.parse_args(argv)

    if args.list:
        for scenario in SCENARIOS:
            print(f"{scenario.id}\t{scenario.title}")
        return 0
    if args.self_check:
        ok, lines = self_check()
        print("\n".join(lines))
        return 0 if ok else 1
    if not args.scenario or not args.observations:
        parser.error("--scenario and --observations are required unless --list or --self-check is used")
    path = Path(args.observations)
    try:
        observations = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        print(f"cannot read observations: {error}", file=sys.stderr)
        return 2
    if not isinstance(observations, dict):
        print("observations must be a JSON object", file=sys.stderr)
        return 2
    if args.candidate in (None, ""):
        parser.error("--candidate is required when evaluating a scenario")
    try:
        ledger = InvocationLedger.load(args.ledger)
    except ValueError as error:
        print(error, file=sys.stderr)
        return 2
    result = ledger.run(SCENARIO_BY_ID[args.scenario], observations,
                        args.candidate, args.key)
    if args.ledger:
        try:
            ledger.save(args.ledger)
        except OSError as error:
            print(f"cannot write ledger: {error}", file=sys.stderr)
            return 2
    print(render(result))
    return {"passed": 0, "failed": 1}.get(result.status, 2)


if __name__ == "__main__":
    sys.exit(main())
