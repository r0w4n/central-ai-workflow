"""End-to-end data flow of the inert protected-proposal lifecycle (#319).

These assertions follow values across the real workflow jobs instead of
checking that strings merely exist: a proposal authorisation must reach the
implementation prompt, the validator must receive one flag with every exact
path, an approved application must not be treated as a checkpoint and
publication must re-verify the owner's authority on its fresh runner.
"""
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = ROOT / ".github/workflows/opencode-ai-task.yml"
CALLER = ROOT / ".github/workflows/central-ai-task.yml"


def job(text, name):
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line == f"  {name}:")
    end = next((j for j in range(start + 1, len(lines))
                if lines[j] and not lines[j].startswith(" ")), len(lines))
    return "\n".join(lines[start:end])


class ProtectedProposalLifecycle(unittest.TestCase):
    def setUp(self):
        self.text = WORKFLOW.read_text()
        self.authorise = job(self.text, "authorise")
        self.implement = job(self.text, "implement")
        self.validate = job(self.text, "validate")
        self.publish = job(self.text, "publish")
        self.present = job(self.text, "present")

    def test_authorisation_reaches_the_implementation_prompt(self):
        for name in ("proposal", "proposal_paths", "apply_proposal",
                     "apply_digest", "apply_paths", "apply_comment_id"):
            self.assertIn(f"echo \"{name}=", self.authorise)
            self.assertIn(f"      {name}: ${{{{ steps.decision.outputs.{name} }}}}",
                          self.authorise)
        self.assertIn("      PROPOSAL: ${{ needs.authorise.outputs.proposal }}", self.implement)
        self.assertIn("      PROPOSAL_PATHS: ${{ needs.authorise.outputs.proposal_paths }}",
                      self.implement)

    def test_proposal_prompt_is_conditional_and_fails_closed(self):
        self.assertIn('if [ "${PROPOSAL:-false}" = true ]', self.implement)
        self.assertIn('[ -n "${PROPOSAL_PATHS:-}" ]', self.implement)
        self.assertIn("MAY modify ONLY these existing workflow files", self.implement)
        self.assertIn("${protected_instruction}", self.implement)
        self.assertIn("Do not execute them", self.implement)

    def test_application_skips_implementation(self):
        self.assertIn("needs.authorise.outputs.apply_proposal != 'true'", self.implement)

    def test_validator_receives_one_flag_with_all_paths(self):
        self.assertNotIn('args+=(--inspect-protected-proposal "$path")', self.text)
        self.assertNotIn('args+=(--apply-protected-proposal "$path")', self.text)
        self.assertIn('--inspect-protected-proposal "${path_args[@]}"', self.validate)
        self.assertIn('--apply-protected-proposal "${path_args[@]}"', self.validate)

    def test_approved_application_is_not_a_checkpoint(self):
        self.assertIn(
            "PR_CHECKPOINT: ${{ needs.authorise.outputs.apply_proposal != 'true' && "
            "needs.implement.result != 'success' && 'true' || 'false' }}", self.publish)

    def test_publication_reverifies_owner_authority_before_credentials(self):
        self.assertIn("Re-verify approved proposal authority", self.publish)
        self.assertLess(self.publish.index("Re-verify approved proposal authority"),
                        self.publish.index("Apply and revalidate"))
        self.assertIn("APPROVED_PROPOSAL_DIGEST", self.publish)
        apply_script = (ROOT / "scripts/opencode-ai-task/apply-validated.sh").read_text()
        self.assertIn("APPROVED_PROPOSAL_DIGEST", apply_script)
        self.assertIn("proposal-digest.sh", apply_script)
        self.assertLess(apply_script.index("--apply-protected-proposal"),
                        apply_script.index("proposal-digest.sh"))

    def test_presentation_binds_run_and_allowlist(self):
        self.assertIn("run=${GITHUB_RUN_ID} paths=${paths_marker}", self.present)
        self.assertIn("proposal-digest.sh", self.present)
        self.assertIn("central-ai-protected-proposal", self.present)

    def test_caller_declares_the_owner_dispatch_inputs(self):
        caller = CALLER.read_text()
        for name in ("proposal_paths", "apply_proposal"):
            self.assertIn(f"      {name}:", caller)
            self.assertIn(f"{name}: ${{{{ inputs.{name} || '' }}}}", caller)


if __name__ == "__main__":
    unittest.main()
