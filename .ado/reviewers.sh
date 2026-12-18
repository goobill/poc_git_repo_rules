#!/usr/bin/env bash
# Read NUL-separated paths from the test merge. Only the pipeline can supply the token.
set -euo pipefail
pr_id=$SYSTEM_PULLREQUEST_PULLREQUESTID

ado() {
  az "$@" --org "$ADO_ORG" --detect false --only-show-errors --output json </dev/null
}

read_pr() {
  ado repos pr show --id "$pr_id" | jq -e \
    --arg base "$BASE_SHA" --arg head "$SYSTEM_PULLREQUEST_SOURCECOMMITID" \
    --arg repo "$BUILD_REPOSITORY_ID" '
    if .status == "active" and .targetRefName == "refs/heads/main"
        and .repository.id == $repo and .lastMergeTargetCommit.commitId == $base
        and .lastMergeSourceCommit.commitId == $head and .createdBy.id
    then . else error("PR changed or does not match this validation build") end'
}

is_required() {
  jq -e --arg id "$1" 'any(.reviewers[]?; .id == $id and .isRequired)' <<< "$pr" >/dev/null
}

required="$AGENT_TEMPDIRECTORY/required"
: > "$required"

# The pipeline token belongs to the organization that hosts this repository.
[[ "${ADO_ORG%/}" == "${SYSTEM_COLLECTIONURI%/}" ]] || { echo "Unexpected organization URL" >&2; exit 1; }

team_a=false
team_b=false
while IFS= read -rd '' path; do
  case "$path" in
    src/sql/team_a/*|resources/team_a.yml) team_a=true ;;
    src/sql/team_b/*|resources/team_b.yml) team_b=true ;;
    .ado/*|azure-pipelines.yml|databricks.yml) team_a=true; team_b=true ;;
  esac
done
if ! "$team_a" && ! "$team_b"; then exit 0; fi

require_team() {
  local id
  id=$(ado devops team show --team "$1" --project "$SYSTEM_TEAMPROJECTID" | jq -er '.id')
  echo "Required team: $1"
  echo "$id" >> "$required"
}

pr=$(read_pr)
if "$team_a"; then require_team "$TEAM_A"; fi
if "$team_b"; then require_team "$TEAM_B"; fi
if [[ "$team_a" == true && "$team_b" == true && $(sort -u "$required" | wc -l) -ne 2 ]]; then
  echo "Team A and Team B must be distinct" >&2
  exit 1
fi

# Azure Repos enforces required reviewers at completion, including votes
# cast after the build. Leave existing required reviewers and votes intact.
sort -u -o "$required" "$required"
missing=()
while read -r id; do
  if ! is_required "$id"; then missing+=("$id"); fi
done < "$required"
if (( ${#missing[@]} )); then
  ado repos pr reviewer add --id "$pr_id" --required true --reviewers "${missing[@]}" >/dev/null
  pr=$(read_pr)
fi

while read -r id; do
  if ! is_required "$id"; then
    echo "Azure Repos did not confirm required reviewer $id" >&2
    exit 1
  fi
done < "$required"
