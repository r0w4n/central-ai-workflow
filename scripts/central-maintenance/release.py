#!/usr/bin/env python3
"""Known-good release authority for Central recovery (#237).

Recovery must not depend on the candidate release functioning. A ``known-good/*``
tag records a validated Central revision, and the ``CENTRAL_KNOWN_GOOD_SHA``
repository variable pins the exact commit. Repository variables need admin
rights, which the delivery App does not have, so a merged candidate cannot move
the pin by changing code. A tag ruleset (owner configuration) prevents tag
movement; even if a tag moves, it no longer matches the pin.

``verify`` is pure: the caller resolves the tag, the pin and the main tip, and
checks ancestry with git. Any mismatch fails closed.
"""
import argparse
import re
import sys

KNOWN_GOOD_REF = re.compile(r"^known-good/[A-Za-z0-9][A-Za-z0-9._-]*$")
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")


def require(value, message):
    if not value:
        raise ValueError(message)


def sha(value, name):
    require(isinstance(value, str) and FULL_SHA.fullmatch(value),
            f"{name} must be a full lowercase 40-character commit SHA")
    return value


def verify(ref, ref_sha, pinned_sha, main_tip, ancestor_ok):
    require(isinstance(ref, str) and KNOWN_GOOD_REF.fullmatch(ref),
            "known-good ref must match known-good/<name>")
    sha(ref_sha, "resolved tag SHA")
    sha(pinned_sha, "CENTRAL_KNOWN_GOOD_SHA")
    sha(main_tip, "main tip")
    require(ref_sha == pinned_sha,
            "known-good tag does not match the CENTRAL_KNOWN_GOOD_SHA pin")
    require(ancestor_ok is True,
            "known-good SHA is not an ancestor of the current main tip")
    return ref_sha


def main(argv=None):
    parser = argparse.ArgumentParser()
    command = parser.add_subparsers(dest="command", required=True).add_parser("verify")
    command.add_argument("--ref", required=True)
    command.add_argument("--ref-sha", required=True)
    command.add_argument("--pinned-sha", required=True)
    command.add_argument("--main-tip", required=True)
    command.add_argument("--ancestor-ok", required=True,
                         choices=("true", "false"))
    args = parser.parse_args(argv)
    try:
        sha = verify(args.ref, args.ref_sha, args.pinned_sha, args.main_tip,
                     args.ancestor_ok == "true")
    except ValueError as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(f"known_good_sha={sha}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
