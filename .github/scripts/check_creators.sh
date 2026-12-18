#!/usr/bin/env bash
# Input: NUL-separated paths of existing files changed by the PR.
set -euo pipefail

creation_commit() {
  local path=$1 revision=${2:-$BASE_SHA} sha old new
  sha=$(git --literal-pathspecs log --no-renames --diff-filter=A -1 --format=%H "$revision" -- "$path") || return 1
  [[ -n "$sha" ]] || { echo "No creation commit for $path" >&2; return 1; }

  # Git log --follow can mistake a copy for a rename. Check the full commit.
  git diff-tree --root --no-commit-id -r -M --diff-filter=R --name-status -z "$sha" \
    > "$RUNNER_TEMP/$sha.renames" || return 1
  while IFS= read -rd '' _ && IFS= read -rd '' old && IFS= read -rd '' new; do
    [[ "$new" == "$path" ]] || continue
    creation_commit "$old" "$sha^"
    return
  done < "$RUNNER_TEMP/$sha.renames"
  echo "$sha"
}

find_creators() {
  local path sha owner
  while IFS= read -rd '' path; do
    sha=$(creation_commit "$path")
    owner="$RUNNER_TEMP/$sha.owner"
    if [[ ! -f "$owner" ]]; then
      gh api "repos/$GITHUB_REPOSITORY/commits/$sha" |
        jq -er --arg sha "$sha" '
          .author | if .type == "User" then [.id, .login] | @tsv
          else error($sha + " has no linked human GitHub author") end
        ' > "$owner"
    fi
    printf '%q requires @%s\n' "$path" "$(cut -f2 "$owner")" >&2
    cat "$owner"
  done
}

approved_ids() {
  # GitHub lists reviews oldest first. Keep the last decisive review per user.
  gh api --paginate --slurp "repos/$GITHUB_REPOSITORY/pulls/$pr/reviews?per_page=100" |
    jq -r --arg head "$head" '
      add // [] | map(select(.state | IN("APPROVED", "CHANGES_REQUESTED", "DISMISSED")))
      | group_by(.user.id)[] | last
      | select(.state == "APPROVED" and .commit_id == $head) | .user.id
    '
}

find_creators | sort -u > "$RUNNER_TEMP/creators"
[[ -s "$RUNNER_TEMP/creators" ]] || exit 0

pr=$(jq -er '.pull_request.number' "$GITHUB_EVENT_PATH")
head=$(jq -er '.pull_request.head.sha' "$GITHUB_EVENT_PATH")
author=$(jq -er '.pull_request.user.id' "$GITHUB_EVENT_PATH")
jq -r '.pull_request.requested_reviewers[]?.id' "$GITHUB_EVENT_PATH" > "$RUNNER_TEMP/pending"
approved_ids > "$RUNNER_TEMP/approved"

missing=0
request=()
while IFS=$'\t' read -r id login; do
  if [[ "$id" == "$author" ]]; then
    echo "::error::@$login created a changed file. Someone else must open this PR."
    missing=1
  elif ! grep -Fxq "$id" "$RUNNER_TEMP/approved"; then
    echo "::error::Waiting for @$login to approve the current commit"
    missing=1
    if ! grep -Fxq "$id" "$RUNNER_TEMP/pending"; then request+=("$login"); fi
  fi
done < "$RUNNER_TEMP/creators"

if [[ "$GITHUB_EVENT_NAME" == pull_request && ${#request[@]} -gt 0 ]] &&
   jq -e '.pull_request.draft == false' "$GITHUB_EVENT_PATH" > /dev/null; then
  IFS=,
  gh pr edit "$pr" --repo "$GITHUB_REPOSITORY" --add-reviewer "${request[*]}"
fi
exit "$missing"
