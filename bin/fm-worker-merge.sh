#!/usr/bin/env bash
set -euo pipefail

SCRIPT_DIR=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
FM_HOME=${FM_HOME:-${FM_ROOT_OVERRIDE:-${SCRIPT_DIR%/*}}}
CONFIG=${FM_CONFIG_OVERRIDE:-$FM_HOME/config}
STATE=${FM_STATE_OVERRIDE:-$FM_HOME/state}
readonly PAGE_SIZE=100
readonly CHECKS=contexts THREADS=reviewThreads REVIEWS=reviews
readonly MERGE_SCRIPT="$SCRIPT_DIR/fm-pr-merge.sh"
readonly GITHUB_HOST=github.com
readonly USAGE='Usage: fm-worker-merge.sh <task-id> <pr-url>'

# shellcheck source=bin/fm-dod-lib.sh
. "$SCRIPT_DIR/fm-dod-lib.sh"
# shellcheck source=bin/fm-role-lib.sh
. "$SCRIPT_DIR/fm-role-lib.sh"

refuse() {
  printf 'error: worker merge refused: %s\n' "$*" >&2
  exit 1
}

if [ "${1:-}" = --help ]; then
  echo "$USAGE"
  exit 0
fi
[ "$#" -eq 2 ] || refuse "$USAGE"
ID=$1
fm_pr_task_id_valid "$ID" || refuse "invalid task id"
fm_pr_url_parse "$2" && [ "$FM_PR_PROVIDER" = github ] && [ "$FM_PR_HOST" = "$GITHUB_HOST" ] ||
  refuse "expected a github.com pull request URL"
fm_worker_merge_allowed "$CONFIG" "$FM_PR_PATH" || refuse "$FM_PR_PATH is outside the allowlist, firstmate merges it"
export GH_HOST="$GITHUB_HOST"

META="$STATE/$ID.meta"
[ -f "$META" ] && [ ! -L "$META" ] || refuse "task metadata is unavailable"
[ "$(fm_dod_meta_value "$META" kind)" = ship ] || refuse "task is not a ship"
case "$(fm_dod_meta_value "$META" mode)" in
  direct-PR|no-mistakes) ;;
  *) refuse "task does not publish a PR" ;;
esac
BRANCH=$(fm_dod_meta_value "$META" branch || true)
WORKTREE=$(fm_dod_meta_value "$META" worktree || true)
PROJECT=$(fm_dod_meta_value "$META" project || true)
[ -n "$BRANCH" ] && [ -n "$WORKTREE" ] && [ -n "$PROJECT" ] || refuse "task branch or checkout missing"
TARGET=$(fm_role_publication_target "$PROJECT")
[ "$TARGET" = "$(fm_role_scope_norm "$GITHUB_HOST/$FM_PR_PATH")" ] ||
  refuse "PR does not belong to the task project"
HEAD_SHA=$(git -C "$WORKTREE" rev-parse --verify HEAD) || refuse "cannot read task HEAD"
fm_pr_head_valid "$HEAD_SHA" || refuse "invalid task HEAD"

read_pages() {
  local connection=$1 fields=$2 query selection
  selection="$connection(first:$PAGE_SIZE,after:\$endCursor) {
    totalCount pageInfo { hasNextPage endCursor } nodes { $fields }
  }"
  if [ "$connection" = "$CHECKS" ]; then
    selection="commits(last:1) { nodes { commit { oid statusCheckRollup { $selection } } } }"
  fi
  query="query(\$owner:String!,\$repo:String!,\$number:Int!,\$endCursor:String) {
    repository(owner:\$owner,name:\$repo) {
      nameWithOwner defaultBranchRef { name }
      pullRequest(number:\$number) {
        state isDraft mergeable baseRefName headRefName headRefOid author { login }
        headRepository { nameWithOwner }
        $selection
      }
    }
  }"
  gh api graphql --paginate -f query="$query" -f owner="$FM_PR_OWNER" -f repo="$FM_PR_REPO" -F number="$FM_PR_NUMBER" |
    jq -ces --arg key "$connection" --arg checks "$CHECKS" --arg repo "$FM_PR_PATH" --arg head "$HEAD_SHA" --arg branch "$BRANCH" '
      def same_repo: (. | ascii_downcase) == ($repo | ascii_downcase);
      if length == 0 or any(.[]; .errors != null) then error("GitHub query failed") else . end
      | map(.data.repository
          | if (.nameWithOwner | same_repo | not) then error("repository changed") else . end
          | .defaultBranchRef.name as $default | .pullRequest
          | if .state != "OPEN" then error("PR is not open")
            elif .isDraft != false then error("PR is draft or draft state unknown")
            elif .mergeable != "MERGEABLE" then error("PR is not mergeable: \(.mergeable)")
            elif ($default | type) != "string" or .baseRefName != $default then error("base is not the default branch")
            elif .headRefOid != $head then error("PR head differs from task HEAD")
            elif .headRefName != $branch or (.headRepository.nameWithOwner | same_repo | not) then error("wrong task branch or head repository")
            elif (.author.login | type) != "string" then error("PR author unavailable")
            elif $key == $checks then
              .commits.nodes[0].commit
              | if .oid != $head then error("check rollup is not on task HEAD")
                elif .statusCheckRollup == null then error("no checks reported")
                else {page: .statusCheckRollup.contexts} end
            else {author: .author.login, page: .[$key]} end)
      | [.[].page.nodes[]] as $nodes
      | if any(.[]; (.page.nodes | type) != "array" or .page.totalCount != ($nodes | length))
          or .[-1].page.pageInfo.hasNextPage != false then error("incomplete \($key)")
        else {author: .[0].author, nodes: $nodes} end'
}

readonly CHECK_FIELDS='__typename ... on CheckRun { name status conclusion startedAt } ... on StatusContext { context state }'
checks=$(read_pages "$CHECKS" "$CHECK_FIELDS") || refuse "could not verify checks at $HEAD_SHA"
pr=$(jq -ce 'select(.nodes | length > 0) | {statusCheckRollup: .nodes}' <<< "$checks") || refuse "no checks reported at $HEAD_SHA"
red=$(github_checks_not_green "$pr") || refuse "cannot verify checks"
[ -z "$red" ] || refuse "checks not green at $HEAD_SHA: $red"

threads=$(read_pages "$THREADS" 'isResolved') || refuse "could not verify review threads"
unresolved=$(jq '[.nodes[] | select(.isResolved != true)] | length' <<< "$threads")
[ "$unresolved" -eq 0 ] || refuse "$unresolved unresolved review threads"

reviews=$(read_pages "$REVIEWS" 'author { __typename login } state commit { oid } submittedAt databaseId') ||
  refuse "could not verify reviews"
jq -e --arg head "$HEAD_SHA" '
  def approval: .state == "APPROVED";
  def changes_requested: .state == "CHANGES_REQUESTED";
  def opinion: approval or changes_requested or .state == "DISMISSED";
  (.author | ascii_downcase) as $author
  | [.nodes[] | select(.state != "COMMENTED" and .state != "PENDING")]
  | if any(.[]; (.author.login | type) != "string" or (.submittedAt | type) != "string"
      or (opinion | not))
    then error("incomplete review data") else . end
  | group_by(.author.login | ascii_downcase) | map(max_by(.submittedAt, .databaseId))
  | [.[] | select(changes_requested) | .author.login] as $blocking
  | if ($blocking | length) > 0 then error("changes requested by \($blocking | join(", "))")
    elif any(.[]; approval and .commit.oid == $head and .author.__typename == "User"
      and (.author.login | ascii_downcase) != $author) then true
    else error("no non-author approval at current head \($head)") end
' <<< "$reviews" >/dev/null || refuse "review gate failed"

exec "$MERGE_SCRIPT" "$ID" "$FM_PR_URL" --expected-head "$HEAD_SHA" -- --squash
