"""Structured failure signatures are stable, conservative and bounded."""
import importlib.util
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "failure_signature", ROOT / "scripts/opencode-ai-task/failure-signature.py")
signature = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(signature)

HEADER = ("## Failed check: Quality assurance / Browser (failure)\n\n"
          "Log excerpt (untrusted CI output):\n\n")


def context(*lines, check="Quality assurance / Browser"):
    body = "\n".join("    " + line for line in lines)
    return f"## Failed check: {check} (failure)\n\nLog excerpt:\n\n{body}\n"


class FailureSignature(unittest.TestCase):
    def test_measured_values_do_not_change_the_signature(self):
        first = context(
            "  ✘  1 [chromium] › tests/e2e/performance-correctness.spec.ts:12:3 › cold-start scoring origin is reconciled with the usable output clock (5.2s)",
            "    Error: expect(received).toBeLessThan(expected)",
            "    Expected: < 5",
            "    Received: 5.19")
        second = context(
            "  ✘  1 [chromium] › tests/e2e/performance-correctness.spec.ts:12:3 › cold-start scoring origin is reconciled with the usable output clock (9.5s)",
            "    Error: expect(received).toBeLessThan(expected)",
            "    Expected: < 5",
            "    Received: 9.54")
        a, b = signature.extract(first), signature.extract(second)
        self.assertEqual(a["signature"], b["signature"])
        self.assertEqual(a["tests"], 1)
        self.assertEqual(a["coverage"], "complete")

    def test_different_tests_or_modes_do_not_collide(self):
        base = signature.extract(context(
            "  ✘  1 [chromium] › tests/e2e/a.spec.ts:1:1 › first test (1s)"))["signature"]
        other = signature.extract(context(
            "  ✘  1 [chromium] › tests/e2e/b.spec.ts:1:1 › first test (1s)"))["signature"]
        mode = signature.extract(context(
            "  ✘  1 [chromium] › tests/e2e/a.spec.ts:1:1 › first test (1s)",
            "    Error: expect(received).toBe(expected)",
            "    Expected: 2",
            "    Received: 1"))["signature"]
        self.assertNotEqual(base, other)
        self.assertNotEqual(base, mode)

    def test_check_name_alone_is_not_a_fingerprint(self):
        result = signature.extract(context("    some failure without a test identity"))
        self.assertEqual(result["signature"], "")
        self.assertEqual(result["tests"], 0)
        self.assertIn(result["coverage"], ("partial", "none"))

    def test_pytest_and_unittest_identities(self):
        pytest = signature.extract(context(
            "FAILED tests/test_math.py::test_add - AssertionError: 3 != 4"))
        unittest = signature.extract(context(
            "FAIL: test_add (tests.test_math.MathTests)"))
        self.assertTrue(pytest["signature"])
        self.assertTrue(unittest["signature"])
        self.assertNotEqual(pytest["signature"], unittest["signature"])

    def test_missing_excerpts_are_not_reported_complete(self):
        empty = ("## Failed check: Quality assurance / Browser (failure)\n\n"
                 "Log excerpt (untrusted CI output):\n\n"
                 "    (job log excerpts could not be downloaded for this check run)\n")
        result = signature.extract(empty)
        self.assertEqual(result["coverage"], "partial")

    def test_identity_set_is_bounded(self):
        rows = [f"  ✘  {i} [chromium] › tests/e2e/t{i}.spec.ts:1:1 › case {i} (1s)"
                for i in range(80)]
        result = signature.extract(context(*rows))
        self.assertEqual(result["tests"], signature.MAX_TESTS)
        self.assertEqual(result["coverage"], "partial")

    def test_changed_test_file_is_excluded_from_correlation(self):
        ctx = context(
            "  ✘  1 [chromium] › tests/e2e/performance-correctness.spec.ts:12:3 › clock (5s)",
            "  ✘  2 [chromium] › tests/e2e/other.spec.ts:1:1 › other (1s)")
        full = signature.extract(ctx)
        excluded = signature.extract(ctx, ["tests/e2e/performance-correctness.spec.ts"])
        self.assertEqual((full["tests"], excluded["tests"], excluded["excluded"]), (2, 1, 1))
        self.assertNotEqual(full["signatures"], excluded["signatures"])
        prefixed = signature.extract(ctx, ["tests/e2e"])
        self.assertEqual(prefixed["tests"], 0)
        self.assertEqual(prefixed["signatures"], "")

    def test_ansi_and_raw_text_are_not_returned(self):
        result = signature.extract(context("\x1b[31m✘\x1b[0m 1 [chromium] › tests/e2e/a.spec.ts:1:1 › secret-ish name (1s)"))
        self.assertRegex(result["signature"], r"^[0-9a-f]{64}$")
        self.assertNotIn("secret-ish", str(result))


if __name__ == "__main__":
    unittest.main()
