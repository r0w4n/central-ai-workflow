"""Consecutive unattended deliveries (#624): deterministic ledger evaluation."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "unattended", ROOT / "scripts/central-maintenance/unattended.py")
unattended = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(unattended)

REPO = "r0w4n/Rudiment"


def eligible(issue, at, admission="2026-11-30T09:00:00Z", exclusion=None):
    return {"repository": REPO, "issue": issue,
            "eligible_at": at if isinstance(at, str) else f"2026-12-{at:02d}T09:00:00Z",
            "admitted_at": (admission if isinstance(admission, str) or admission is None
                            else f"2026-12-{admission:02d}T09:05:00Z"),
            "exclusion": exclusion}


def delivery(issue, pr=None, merged="2026-12-20T10:00:00Z", **extra):
    row = {"repository": REPO, "issue": issue, "pr": pr or 700 + issue, "run": 1,
           "sha": "a" * 40, "merged_at": merged,
           "merged_by": "central-ai-publisher[bot]", "native_merge": True,
           "verified_outcome": True, "evidence_current": True, "actor_known": True,
           "release_required": False, "release_evidence": None, "interventions": []}
    row.update(extra)
    return row


unattended_delivery = delivery


def cohort(count, start=1):
    return ([eligible(n, n) for n in range(start, start + count)],
            [delivery(n) for n in range(start, start + count)])


class UnattendedEvaluator(unittest.TestCase):
    def test_ten_clean_deliveries_certify(self):
        result = unattended.evaluate(*cohort(10))
        self.assertTrue(result["certified"])
        self.assertEqual((result["consecutive"], result["first_disqualifier"]), (10, None))

    def test_nine_then_one_rescue_breaks_the_streak(self):
        rows, deliveries = cohort(10)
        deliveries[9]["interventions"] = [{"kind": "manual-rerun", "at": "2026-12-20T10:01:00Z"}]
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["runs"], [9])
        self.assertIn("manual-rerun", result["first_disqualifier"]["reason"])

    def test_older_stranded_item_blocks_a_later_ten(self):
        rows = [eligible(1, 1), eligible(2, 2), eligible(3, 3)]
        rows += [eligible(n, n) for n in range(4, 14)]
        deliveries = [delivery(n) for n in range(4, 14)]  # issue 1 has no delivery
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["first_disqualifier"]["issue"], 1)
        self.assertTrue(result["first_disqualifier"]["unresolved"])

    def test_parallel_completion_is_counted_in_eligibility_order(self):
        rows = [eligible(n, n) for n in range(1, 11)]
        deliveries = [delivery(n, merged=f"2026-12-20T{20 - n:02d}:00:00Z")
                      for n in range(1, 11)]
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])
        self.assertEqual(result["consecutive"], 10)

    def test_failed_deployment_is_not_a_verified_outcome(self):
        rows, deliveries = cohort(10)
        deliveries[4].update(release_required=True, release_evidence=None)
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertIn("release evidence", result["first_disqualifier"]["reason"])

    def test_bot_merge_after_owner_action_is_not_autonomy(self):
        rows, deliveries = cohort(10)
        deliveries[0]["merged_by"] = "r0w4n"
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["first_disqualifier"]["reason"], "owner merge")

    def test_a_fresh_ten_after_a_resolved_failure_can_qualify(self):
        rows, deliveries = cohort(11)
        deliveries[0]["merged_by"] = "r0w4n"          # resolved owner action
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])
        self.assertEqual(result["runs"], [10])

    def test_unresolved_gap_blocks_a_fresh_ten(self):
        rows, deliveries = cohort(11)
        rows[0]["admitted_at"] = None                  # unresolved, not resolved
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["runs"], [10])

    def test_duplicate_retries_deduplicate_and_conflicts_refuse(self):
        rows, deliveries = cohort(10)
        deliveries.append(dict(deliveries[0], run=2))
        self.assertTrue(unattended.evaluate(rows, deliveries)["certified"])
        deliveries.append(dict(deliveries[0], verified_outcome=False, run=3))
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertIn("conflicting duplicate", result["first_disqualifier"]["reason"])

    def test_tied_timestamps_are_ordered_deterministically(self):
        rows = [eligible(n, "2026-12-20T09:00:00Z") for n in range(1, 11)]
        deliveries = [delivery(n) for n in range(1, 11)]
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])

    def test_missing_admission_and_unknown_actor_are_unresolved(self):
        rows, deliveries = cohort(10)
        rows[2]["admitted_at"] = None
        self.assertFalse(unattended.evaluate(rows, deliveries)["certified"])
        rows[2]["admitted_at"] = "2026-12-05T09:05:00Z"
        deliveries[3]["actor_known"] = False
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertTrue(result["first_disqualifier"]["unresolved"])

    def test_stale_evidence_cannot_certify(self):
        rows, deliveries = cohort(10)
        deliveries[5]["evidence_current"] = False
        self.assertFalse(unattended.evaluate(rows, deliveries)["certified"])

    def test_exclusions_need_a_predeclared_reason(self):
        rows, deliveries = cohort(10)
        rows.append(eligible(99, 20, exclusion={"reason": "drill", "declared": True}))
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])
        self.assertEqual(result["excluded"], [{"repository": REPO, "issue": 99,
                                               "reason": "drill"}])
        rows[-1]["exclusion"] = {"reason": "because", "declared": True}
        self.assertFalse(unattended.evaluate(rows, deliveries)["certified"])

    def test_incomplete_eligibility_history_refuses(self):
        rows, deliveries = cohort(10)
        rows[4]["eligible_at"] = None
        result = unattended.evaluate(rows, deliveries)
        self.assertEqual(result["state"], "incomplete-eligibility-history")
        self.assertFalse(result["certified"])

    def test_second_delivery_identity_cannot_be_discarded(self):
        rows, deliveries = cohort(10)
        deliveries.append(dict(delivery(1, pr=999), merged_by="r0w4n"))
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertIn("multiple delivery identities", result["first_disqualifier"]["reason"])

    def test_duplicate_eligibility_rows_do_not_inflate_the_count(self):
        rows = [eligible(n, n) for n in range(1, 6)] * 2
        deliveries = [delivery(n) for n in range(1, 6)]
        result = unattended.evaluate(rows, deliveries)
        self.assertEqual(result["consecutive"], 5)
        self.assertFalse(result["certified"])

    def test_conflicting_eligibility_rows_refuse(self):
        rows, deliveries = cohort(10)
        rows.append(dict(eligible(1, 1), admitted_at="2026-12-05T09:05:00Z"))
        self.assertEqual(unattended.evaluate(rows, deliveries)["state"],
                         "conflicting-eligibility-rows")

    def test_completed_release_evidence_certifies(self):
        for evidence in ({"status": "success"}, "deployed", "released"):
            with self.subTest(evidence=evidence):
                rows, deliveries = cohort(10)
                deliveries[4].update(release_required=True, release_evidence=evidence)
                self.assertTrue(unattended.evaluate(rows, deliveries)["certified"])

    def test_pending_release_evidence_cannot_certify(self):
        for evidence in ({"status": "pending"}, "queued", "in_progress", "unknown"):
            with self.subTest(evidence=evidence):
                rows, deliveries = cohort(10)
                deliveries[4].update(release_required=True,
                                     release_evidence=evidence)
                result = unattended.evaluate(rows, deliveries)
                self.assertFalse(result["certified"])
                self.assertIn("release evidence", result["first_disqualifier"]["reason"])

    def test_timestamps_are_parsed_not_compared_as_strings(self):
        rows, deliveries = cohort(10)
        deliveries[0]["merged_at"] = "not-a-timestamp"
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertTrue(result["first_disqualifier"]["unresolved"])
        rows, deliveries = cohort(10)
        rows[0]["admitted_at"] = "2026-12-20T10:00:00Z"
        deliveries[0]["merged_at"] = "2026-12-20T11:00:00+01:00"  # same instant
        result = unattended.evaluate(rows, deliveries)
        self.assertNotEqual(result["first_disqualifier"]["reason"]
                            if result["first_disqualifier"] else None,
                            "delivered before admission")

    def test_excluded_delivery_does_not_poison_the_cohort(self):
        rows, deliveries = cohort(10)
        rows.append(eligible(99, 20, exclusion={"reason": "drill", "declared": True}))
        deliveries.append(delivery(99))
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])
        self.assertEqual(result["excluded"][0]["issue"], 99)

    def test_retry_from_unmerged_to_merged_is_one_delivery(self):
        rows, deliveries = cohort(10)
        failed = dict(delivery(1, run=1), merged_at=None, verified_outcome=False)
        deliveries.append(failed)
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])

    def test_streak_members_bind_issue_pr_run_sha_and_release(self):
        rows, deliveries = cohort(10)
        result = unattended.evaluate(rows, deliveries)
        first = result["streak"][0]
        self.assertEqual((first["issue"], first["pr"], first["run"]), (1, 701, 1))
        self.assertEqual(first["sha"], "a" * 40)
        # Full per-run details are retained for audit, not only the last run.
        self.assertEqual(result["run_details"][0]["members"][0]["issue"], 1)

    def test_cohort_order_is_eligibility_not_merge_order(self):
        rows = [eligible(n, n) for n in range(1, 12)]
        # Issue 2 is eligible second but merges last, and is owner-merged.
        # Merge-order sorting would see ten clean deliveries first and certify;
        # eligibility order sees 1 clean, the break, then 9 clean.
        deliveries = [delivery(n, merged=f"2026-12-20T{10 + n:02d}:00:00Z")
                      for n in (1, 3, 4, 5, 6, 7, 8, 9, 10, 11)]
        deliveries.append(delivery(2, merged="2026-12-22T00:00:00Z", merged_by="r0w4n"))
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["runs"], [1, 9])

    def test_tied_eligibility_uses_repository_and_issue_order(self):
        def row(repo, issue):
            return {"repository": repo, "issue": issue,
                    "eligible_at": "2026-12-01T00:00:00Z",
                    "admitted_at": "2026-11-01T00:00:00Z", "exclusion": None}

        def delivery(repo, issue, owner=False):
            return dict(unattended_delivery(issue), repository=repo,
                        merged_by="r0w4n" if owner else "central-ai-publisher[bot]")

        # Issue tie-break: 5 breaks, 7 and 9 are clean. Issue order gives a
        # single run of 2; input order would give runs [1, 1].
        # Input order puts the failing issue in the middle: no tie-break gives
        # runs [1, 1] while issue order gives one run of 2.
        rows = [row("r0w4n/Alpha", 9), row("r0w4n/Alpha", 5), row("r0w4n/Alpha", 7)]
        deliveries = [delivery("r0w4n/Alpha", 9), delivery("r0w4n/Alpha", 5, owner=True),
                      delivery("r0w4n/Alpha", 7)]
        self.assertEqual(unattended.evaluate(rows, deliveries)["runs"], [2])
        # Repository tie-break: Alpha sorts before Zed. Alpha 2 breaks and
        # Alpha 3 is clean, so repository order gives [2]; input order [1, 1].
        rows = [row("r0w4n/Zed", 1), row("r0w4n/Alpha", 3), row("r0w4n/Alpha", 2)]
        deliveries = [delivery("r0w4n/Zed", 1), delivery("r0w4n/Alpha", 3),
                      delivery("r0w4n/Alpha", 2, owner=True)]
        self.assertEqual(unattended.evaluate(rows, deliveries)["runs"], [2])

    def test_owner_intervention_before_a_bot_merge_breaks_the_run(self):
        rows, deliveries = cohort(10)
        deliveries[3]["interventions"] = [{"kind": "owner-comment", "at": "2026-12-20T09:59:00Z"}]
        self.assertFalse(unattended.evaluate(rows, deliveries)["certified"])

    def test_a_later_unresolved_gap_does_not_erase_a_completed_ten(self):
        rows, deliveries = cohort(11)
        rows[10]["admitted_at"] = None
        result = unattended.evaluate(rows, deliveries)
        self.assertTrue(result["certified"])
        self.assertEqual(result["consecutive"], 10)

    def test_delivered_before_admission_is_unresolved(self):
        rows, deliveries = cohort(10)
        rows[0]["admitted_at"] = "2026-12-20T12:00:00Z"
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["first_disqualifier"]["reason"], "delivered before admission")

    def test_undeclared_exclusion_refuses(self):
        rows, deliveries = cohort(10)
        rows.append(eligible(99, 20, exclusion={"reason": "because", "declared": True}))
        self.assertEqual(unattended.evaluate(rows, deliveries)["state"],
                         "undeclared-exclusion")

    def test_520_drill_record_reuses_the_evidence_without_inventing_a_merge(self):
        # A #520 drill record with a passing disposition and a bound head still
        # cannot certify an unattended delivery: it proves no native merge.
        record = {"candidate_sha": "f" * 40, "head_bound": True,
                  "status": "passed", "run": 77}
        rows = [eligible(1, 1)]
        mapped = unattended.from_drill(record, REPO, 1)
        result = unattended.evaluate(rows, [mapped])
        self.assertFalse(result["certified"])
        self.assertEqual(result["first_disqualifier"]["reason"], "delivery not merged or invalid timestamp")

    def test_second_unmerged_identity_still_refuses(self):
        rows, deliveries = cohort(10)
        deliveries.append(dict(delivery(1, pr=999), merged_at=None,
                               interventions=[{"kind": "manual-rerun", "at": "2026-12-20T09:00:00Z"}]))
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertIn("multiple delivery identities", result["first_disqualifier"]["reason"])

    def test_one_pr_cannot_count_for_two_issues(self):
        rows = [eligible(n, n) for n in range(1, 11)]
        deliveries = [delivery(n, pr=(n + 1) // 2) for n in range(1, 11)]  # only 5 unique PRs
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["state"], "delivery-identity-reused")

    def test_malformed_exclusion_refuses_instead_of_crashing(self):
        rows, deliveries = cohort(10)
        rows.append(dict(eligible(99, 20), exclusion="drill"))
        self.assertEqual(unattended.evaluate(rows, deliveries)["state"],
                         "undeclared-exclusion")

    def test_owner_argument_is_whitespace_normalised(self):
        rows, deliveries = cohort(10)
        deliveries[0]["merged_by"] = "r0w4n"
        result = unattended.evaluate(rows, deliveries, owner=" r0w4n ")
        self.assertFalse(result["certified"])

    def test_owner_attribution_is_whitespace_normalised(self):
        rows, deliveries = cohort(10)
        deliveries[0]["merged_by"] = " r0w4n "
        result = unattended.evaluate(rows, deliveries)
        self.assertFalse(result["certified"])
        self.assertEqual(result["first_disqualifier"]["reason"], "owner merge")


if __name__ == "__main__":
    unittest.main()
