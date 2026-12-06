#!/usr/bin/env python3
"""The single trusted handover after bounded review and exact-head CI."""
import json
import os
import subprocess
import review


def handover():
    p = review.pr()
    review.check_pr(p)
    review.require(review.head(p) == os.environ["EXPECTED_HEAD"] and
                   p["base"]["sha"] == os.environ["EXPECTED_BASE"],
                   "PR changed after final review")
    review.require(review.required_checks_green(review.head(p), json.loads(os.environ["REQUIRED_CHECKS"])),
                   "Required checks changed after final review")
    if not p.get("draft"):
        print("PR is already ready for human review")
        return
    subprocess.check_call(["gh", "pr", "ready", os.environ["PR_NUMBER"],
                           "--repo", os.environ["GITHUB_REPOSITORY"]], timeout=40)
    updated = review.pr()
    review.require(review.same_snapshot(updated, os.environ["EXPECTED_HEAD"], os.environ["EXPECTED_BASE"])
                   and updated.get("draft") is False, "Handover result is uncertain")
    print("PR marked ready for human review")


if __name__ == "__main__":
    handover()
