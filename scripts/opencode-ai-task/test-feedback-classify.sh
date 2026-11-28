#!/usr/bin/env bash
#
# Behavioural tests for feedback-classify.sh: ordinary actionable comments,
# explicit commands, malformed commands and noise. The classifier emits one
# JSON object; tests parse it with jq so multiline feedback is verified
# end-to-end rather than line-by-line.

set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
pass=0
fail=0
ok() { pass=$((pass + 1)); echo "PASS: $1"; }
ko() { fail=$((fail + 1)); echo "FAIL: $1"; }
check() { if eval "$2"; then ok "$1"; else ko "$1"; fi; }

classify() { GATE_COMMENT_BODY="$1" bash "${here}/feedback-classify.sh"; }
classify_stdin() { printf '%s' "$1" | bash "${here}/feedback-classify.sh" | jq -r '.feedback // ""'; }
class_of() { classify "$1" | jq -r '.class // ""'; }
feedback_of() { classify "$1" | jq -r '.feedback // ""'; }

check "explicit revise command is detected" \
  "[ \"\$(class_of '/ai revise please fix the drag handler')\" = revise ]"
check "revise extracts feedback text" \
  "[ \"\$(feedback_of '/ai revise  tighten the assertion ')\" = 'tighten the assertion' ]"
check "bare /ai revise is malformed" \
  "[ \"\$(class_of '/ai revise')\" = revise-empty ]"
check "whitespace-only revise is malformed" \
  "[ \"\$(class_of '/ai revise   ')\" = revise-empty ]"
check "revisex is malformed" \
  "[ \"\$(class_of '/ai revisex do it')\" = revise-empty ]"
check "unknown /ai command is acknowledged" \
  "[ \"\$(class_of '/ai assist')\" = unknown-command ]"
check "bare /ai is acknowledged" \
  "[ \"\$(class_of '/ai')\" = unknown-command ]"
check "/airport is not a command" \
  "[ \"\$(class_of '/airport reviews are nice')\" = feedback ]"
check "ordinary feedback is accepted" \
  "[ \"\$(class_of 'The clamp loop drops the final note, please fix it.')\" = feedback ]"
check "multi-line feedback is accepted" \
  "[ \"\$(class_of 'Two problems:\n1. The drag offset\n2. The metronome style')\" = feedback ]"
check "thanks is non-actionable" \
  "[ \"\$(class_of 'thanks')\" = non-actionable ]"
check "thank you is non-actionable" \
  "[ \"\$(class_of 'Thank you!')\" = non-actionable ]"
check "lgtm is non-actionable" \
  "[ \"\$(class_of 'LGTM')\" = non-actionable ]"
check "plus one is non-actionable" \
  "[ \"\$(class_of '+1')\" = non-actionable ]"
check "emoji reaction is non-actionable" \
  "[ \"\$(class_of '👍')\" = non-actionable ]"
check "automation marker only is non-actionable" \
  "[ \"\$(class_of '<!-- rudiment-ai-pr-preview -->')\" = non-actionable ]"
check "a marker line does not hide feedback after it" \
  "[ \"\$(class_of '<!-- preview rebuilt -->\n\nPlease fix the clamp loop.')\" = feedback ]"
check "empty comment is non-actionable" \
  "[ \"\$(class_of '   ')\" = non-actionable ]"
check "bare question asks for clarification" \
  "[ \"\$(class_of 'Why is the metronome retriggering?')\" = clarify ]"
check "two-word comment asks for clarification" \
  "[ \"\$(class_of 'Fix this')\" = clarify ]"
check "question with a directive is feedback" \
  "[ \"\$(class_of 'Why is the metronome retriggering: clamp the index to the bar length.')\" = feedback ]"

# --- Regression: Rudiment PR #44 comment 7241527578 ----------------------------
# The historical line-based protocol lost everything after the first line and
# rejected this valid multiline command with "revision feedback is empty".
PR44_COMMENT='/ai revise

please can you fix the merge conflict'
check "PR #44 regression: multiline revise command is classified as revise" \
  "[ \"\$(class_of \"\$PR44_COMMENT\")\" = revise ]"
check "PR #44 regression: the complete feedback is preserved" \
  "[ \"\$(feedback_of \"\$PR44_COMMENT\")\" = 'please can you fix the merge conflict' ]"
check "PR #44 regression: the same comment piped on stdin classifies identically" \
  "[ \"\$(classify_stdin \"\$PR44_COMMENT\")\" = 'please can you fix the merge conflict' ]"

# --- Structured JSON protocol ---------------------------------------------------
check "output is exactly one JSON object" \
  "[ \"\$(classify \"\$PR44_COMMENT\" | jq -s 'length')\" = 1 ]"
check "output has no class= key=value remnants" \
  "! classify \"\$PR44_COMMENT\" | grep -q '^class='"
check "JSON escapes quotes and backslashes in feedback" \
  "[ \"\$(feedback_of '/ai revise replace \"a\" with \"b\" in src\\\\handler.ts')\" = 'replace \"a\" with \"b\" in src\\\\handler.ts' ]"
check "non-actionable classes carry no feedback key" \
  "[ \"\$(classify 'thanks' | jq 'has(\"feedback\")')\" = false ]"

# --- Multiline explicit commands -------------------------------------------------
MULTILINE_COMMAND='/ai revise

- fix the merge conflict in src/state.ts
- keep the preview workflow untouched

```text
git rebase main
```'
check "multiline explicit command is classified as revise" \
  "[ \"\$(class_of \"\$MULTILINE_COMMAND\")\" = revise ]"
check "multiline explicit command keeps bullets and code blocks" \
  "[ \"\$(feedback_of \"\$MULTILINE_COMMAND\" | wc -l)\" -eq 6 ]"
check "multiline explicit command preserves the bullet text" \
  "[ \"\$(feedback_of \"\$MULTILINE_COMMAND\" | sed -n '2p')\" = '- keep the preview workflow untouched' ]"
check "multiline explicit command preserves the code block" \
  "[ \"\$(feedback_of \"\$MULTILINE_COMMAND\" | sed -n '5p')\" = 'git rebase main' ]"

# --- Leading and trailing whitespace and blank lines -----------------------------
LEADING_BLANKS=$'\n\n/ai revise fix the clamp loop'
PADDED_FEEDBACK=$'\n\n  The drag handler drops the final note.  \n\n'
TRAILING_BLANKS=$'Please fix the clamp loop.\n\n\n'
check "leading blank lines do not hide an explicit command" \
  "[ \"\$(class_of \"\$LEADING_BLANKS\")\" = revise ]"
check "leading and trailing whitespace is trimmed from feedback" \
  "[ \"\$(feedback_of \"\$PADDED_FEEDBACK\")\" = 'The drag handler drops the final note.' ]"
check "trailing blank lines do not turn feedback into a reaction" \
  "[ \"\$(class_of \"\$TRAILING_BLANKS\")\" = feedback ]"

# --- Polite requests phrased as questions ----------------------------------------
check "polite question with please is actionable feedback" \
  "[ \"\$(class_of 'Could you please fix the merge conflict?')\" = feedback ]"
check "polite can-you question with a change verb is actionable" \
  "[ \"\$(class_of 'Can you fix the failing checks?')\" = feedback ]"
check "polite would-you question is actionable" \
  "[ \"\$(class_of 'Would you update the assertion to cover the last note?')\" = feedback ]"
check "discussion question still asks for clarification" \
  "[ \"\$(class_of 'Could you explain how the metronome offset works?')\" = clarify ]"
check "bare why-question still asks for clarification" \
  "[ \"\$(class_of 'Why does the metronome retrigger at the loop boundary?')\" = clarify ]"

echo
echo "Results: $pass passed, $fail failed"
[ "$fail" -eq 0 ]
