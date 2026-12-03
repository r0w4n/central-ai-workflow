#!/usr/bin/env bash
# Pure, fail-closed policy for explicitly requested Dependabot revisions.
# Accepts a JSON object on stdin containing API-derived pr/comment objects
# and trusted caller fields repository, approved_base, required_author,
# trigger_actor and api_url. This gate does not grant publication permission.
set -euo pipefail
input=$(cat)
deny() { printf 'proceed=false reason=%s\n' "$1"; exit 0; }
if ! jq -e '
  . as $i |
  ([.repository,.approved_base,.required_author,.trigger_actor,.api_url] | all(type == "string" and length > 0)) and
  (.pr.number | type == "number" and . > 0 and . == floor) and
  (.comment.id | type == "number" and . > 0 and . == floor) and
  (.pr.state == "open" and .pr.merged == false) and
  (.pr.user.login == "dependabot[bot]" and .pr.user.type == "Bot") and
  (.pr.base.ref == $i.approved_base and .pr.base.repo.full_name == $i.repository) and
  (.pr.head.repo.full_name == $i.repository) and
  (.pr.head.ref | type == "string" and startswith("dependabot/") and length > 11) and
  (.pr.head.sha | type == "string" and test("^[0-9a-f]{40}$")) and
  (.comment.issue_url == ($i.api_url + "/repos/" + $i.repository + "/issues/" + ($i.pr.number | tostring))) and
  (.comment.user.type == "User" and (.comment.user.login | ascii_downcase) == ($i.required_author | ascii_downcase)) and
  ((.trigger_actor | ascii_downcase) == (.required_author | ascii_downcase)) and
  (.comment.body | type == "string" and test("^\\s*/ai revise\\s+\\S"))
' >/dev/null 2>&1 <<<"$input"; then
  deny "Dependabot provenance or explicit owner authorisation not verified"
fi
branch=$(jq -r '.pr.head.ref' <<<"$input")
git check-ref-format "refs/heads/$branch" >/dev/null 2>&1 || deny "invalid Dependabot branch"
printf 'proceed=true reason=explicit owner request and Dependabot provenance verified\n'
