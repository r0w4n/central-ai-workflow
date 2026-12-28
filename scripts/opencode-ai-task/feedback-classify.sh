#!/usr/bin/env bash
#
# Classify an untrusted pull-request comment so authorised humans do not need
# to remember a specific command. The classifier is pure: it only sees the
# comment body and never talks to GitHub.
#
# Input:  GATE_COMMENT_BODY (or stdin when piped)
# Output: one JSON object on a single line:
#           {"class":"<class>","feedback":"<text>"}
#         The "feedback" key is present only for actionable classes and
#         preserves the complete feedback content, including newlines,
#         Markdown and code blocks. Multiline feedback can never be carried by
#         the historical key=value lines, so consumers must parse this JSON
#         with jq instead of line-based tools.
#
# Classes:
#   revise          explicit "/ai revise <feedback>" command
#   redrive         explicit "/ai redrive" command (same task, fresh bounded attempt)
#   revise-empty    "/ai revise" without feedback (malformed, needs a reply)
#   unknown-command "/ai <anything-else>" (e.g. "/ai assist"; needs a reply)
#   feedback        ordinary actionable feedback; treated as a revision request
#   clarify         actionable-looking but too vague or a bare question
#   non-actionable  pleasantries, emoji reactions and automation markers
#
# Only "revise", "redrive" and "feedback" start an agent run. "revise-empty",
# "unknown-command" and "clarify" get an acknowledgement reply. An authorised
# user must never be answered with silence for a recognised command.

set -euo pipefail

body="${GATE_COMMENT_BODY:-}"
if [ $# -ge 1 ]; then body="$1"; elif [ "${body}" = "" ] && ! [ -t 0 ]; then
  body="$(cat)"
fi

# Trim surrounding whitespace of the whole comment (including leading and
# trailing blank lines), not just each line, so a command after a blank line is
# still recognised.
body="$(printf '%s' "${body}" | jq -rRs 'sub("^[\\s]+";"") | sub("[\\s]+$";"")')"

emit() { # $1 = class, $2 = feedback (optional); one JSON line, then exit 0
  jq -cn --arg class "$1" --arg feedback "${2:-}" \
    '{class: $class} + (if ($feedback | length) > 0 then {feedback: $feedback} else {} end)'
  exit 0
}

is_blank() { [ -z "$(printf '%s' "$1" | tr -d '[:space:]')" ]; }

is_blank "${body}" && emit non-actionable

# A comment consisting only of an HTML marker (automation status output) is
# never feedback; a marker line inside a real comment does not hide the
# feedback after it.
if [[ "${body}" == '<!--'*'-->' && "${body}" != *$'\n'* ]]; then
  emit non-actionable
fi

# Explicit commands: "/ai ..." is always acknowledged, never silently ignored.
case "${body}" in
  '/ai review'|'/ai review '*) emit non-actionable ;;
  '/ai redrive') emit redrive ;;
  '/ai revise') emit revise-empty ;;
  '/ai revise'*)
    if [[ "${body}" =~ ^/ai[[:space:]]revise[[:space:]] ]]; then
      # Everything after the command token is the feedback, newlines included;
      # trim only its surrounding whitespace.
      feedback="$(printf '%s' "${body#'/ai revise'}" |
        jq -rRs 'sub("^[\\s]+";"") | sub("[\\s]+$";"")')"
      if is_blank "${feedback}"; then emit revise-empty; fi
      emit revise "${feedback}"
    else
      # e.g. "/ai revisex ..." — a recognised prefix, malformed command.
      emit revise-empty
    fi
    ;;
  '/ai'|'/ai '[[:space:]]*|'/ai '*|'/ai'$'\t'*)
    # Any other "/ai <token>" (e.g. "/ai assist"): acknowledged as unknown.
    emit unknown-command
    ;;
esac
# "/airport ..." does not start with the /ai command token; fall through.

lower="$(printf '%s' "${body}" | tr '[:upper:]' '[:lower:]')"

# Emoji-only, symbol-only or punctuation-only reactions are never feedback.
# Anything without ASCII alphanumerics (including other scripts) is treated as
# a reaction rather than a directive.
stripped="$(printf '%s' "${lower}" | tr -cd 'a-z0-9')"
if is_blank "${stripped}"; then emit non-actionable; fi

words() { printf '%s' "$1" | wc -w | tr -d ' '; }

# Whole-comment pleasantries and acknowledgements carry no actionable change.
case "${lower}" in
  thanks|thank|'thank you'|'thank you!'|'thanks!'|thx|ty|'thanks a lot'|'many thanks'|'cheers')
    emit non-actionable ;;
  lgtm|'looks good'|'looks good to me'|'looks great'|'seems good'|'seems fine'|sgtm|'sounds good'|'works for me')
    emit non-actionable ;;
  nice|'nice work'|'nice one'|great|'great work'|'great job'|awesome|perfect|excellent|cool|okay)
    emit non-actionable ;;
  approved|approve|'ship it'|'ship it!'|':+1:'|'+1'|'-1')
    emit non-actionable ;;
  merged|merging|ping|bump|'any update'|'any update?'|done|'well done'|congrats|congratulations)
    emit non-actionable ;;
esac
case "${lower}" in ok) emit non-actionable ;; esac

# A polite request may be phrased as a question ("could you please fix the
# merge conflict?"): it describes a concrete change and is actionable. A bare
# question without a request ("why does it retrigger?") is discussion.
request_signal() { # $1 = lowercased comment; request verb must be present
  # Note: *add* already matches "address", so no separate address pattern.
  case "$1" in
    *fix*|*resolve*|*update*|*change*|*remove*|*delete*|*add*|*adjust*|*handle*|*correct*|*rebase*|*merge*|*refactor*|*revert*|*improve*|*revise*|*rework*|*implement*|*support*|*prevent*|*restore*)
      return 0 ;;
    *) return 1 ;;
  esac
}
polite_request() { # $1 = lowercased comment; polite phrasing plus a request
  # Note: *please* already matches "please fix".
  case "$1" in
    *please*|*'can you'*|*'could you'*|*'would you'*|*'will you'*|*'kindly'*)
      request_signal "$1" ;;
    *) return 1 ;;
  esac
}

# A bare question is discussion: acknowledge it and ask for a directive rather
# than spending an agent run on an answer. A question that politely requests a
# change is treated as ordinary feedback.
case "${lower}" in
  what*|why*|how*|when*|where*|who*|which*|is*|are*|does*|do*|can*|could*|would*|should*|did*|was*|were*|will*|has*|have*)
    case "${body}" in
      *\?)
        if polite_request "${lower}"; then
          : # actionable request phrased as a question; classify as feedback
        else
          emit clarify
        fi
        ;;
    esac
    ;;
esac

if [ "$(words "${body}")" -lt 3 ]; then
  emit clarify
fi

emit feedback "${body}"
