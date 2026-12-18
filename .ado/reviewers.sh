#!/usr/bin/env bash
# Read NUL-separated paths from the test merge. Only the pipeline can supply the token.
set -euo pipefail
pr_id=$SYSTEM_PULLREQUEST_PULLREQUESTID

ado() {
  az "$@" --org "$SYSTEM_COLLECTIONURI" --detect false --only-show-errors --output json </dev/null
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

creation_commit() {
  local path=$1 revision=${2:-$BASE_SHA} sha old new
  sha=$(git --literal-pathspecs log --no-renames --diff-filter=A -1 --format=%H "$revision" -- "$path") || return 1
  [[ -n "$sha" ]] || { echo "No creation commit for $path" >&2; return 1; }

  # Git log --follow can mistake a copy for a rename. Check the full commit.
  git diff-tree --root --no-commit-id -r -M --diff-filter=R --name-status -z "$sha" \
    > "$AGENT_TEMPDIRECTORY/$sha.renames" || return 1
  while IFS= read -rd '' _ && IFS= read -rd '' old && IFS= read -rd '' new; do
    [[ "$new" == "$path" ]] || continue
    creation_commit "$old" "$sha^"
    return
  done < "$AGENT_TEMPDIRECTORY/$sha.renames"
  echo "$sha"
}

creator_id() {
  # A Git display name is not a unique identity. Require an exact email match.
  ado devops user show --user="$1" | jq -er --arg email "$1" '
    if .user.subjectKind == "user" and
       any((.user.mailAddress, .user.principalName); . != null and (ascii_downcase == ($email | ascii_downcase)))
    then .id else error("No matching Azure DevOps user for " + $email) end'
}

pr=$(read_pr)
author=$(jq -er '.createdBy.id' <<< "$pr")
while IFS= read -rd '' path; do
  sha=$(creation_commit "$path")
  email=$(git show -s --format=%ae "$sha")
  [[ "$email" == ?*@?* ]] || { echo "No creator email on $sha" >&2; exit 1; }
  owner="$AGENT_TEMPDIRECTORY/$sha.owner"
  if [[ ! -s "$owner" ]]; then creator_id "$email" > "$owner"; fi
  read -r id < "$owner"
  if [[ "$id" == "$author" ]]; then
    printf 'The PR author created %q. Someone else must open this PR.\n' "$path" >&2
    exit 1
  fi
  echo "$id" >> "$required"
  printf '%q requires %s\n' "$path" "$email"
done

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
