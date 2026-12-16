import json
import re
import subprocess
import sys

URL = re.compile(
    r"https://github\.com/([A-Za-z0-9_.-]+)/([A-Za-z0-9_.-]+)/pull/([1-9][0-9]*)"
)
CLI = ("gh", "api", "--hostname", "github.com", "graphql", "--input", "-")
TIMEOUT = 12
QUERY = "query"
DATA = "data"
ERRORS = "errors"
PATH = "path"
PERMISSION = "viewerPermission"
WRITERS = {"ADMIN", "MAINTAIN", "WRITE"}
READERS = {"READ", "TRIAGE"}
PULL = "pullRequest"
STATE = "state"
HEAD = "headRefOid"
DRAFT = "isDraft"
MERGE = "mergeStateStatus"
MERGEABLE = "mergeable"
DECISION = "reviewDecision"
THREADS = "reviewThreads"
REVIEWS = "reviews"
RESOLVED = "isResolved"
COUNT = "totalCount"
NODES = "nodes"
AUTHOR = "author"
LOGIN = "login"
COMMIT = "commit"
COMMITS = "commits"
OID = "oid"
CHECKS = "statusCheckRollup"
APPROVED = "APPROVED"
OPEN = "OPEN"
UNKNOWN = "UNKNOWN"
SUCCESS = "SUCCESS"
NONE = "NONE"
CLEAN = "CLEAN"
READY = "READY"
DRAFT_STATUS = "DRAFT"
CHECKS_STATUS = "CHECKS"
NO_WRITE_STATUS = "NO_WRITE"
OLD_REVIEW_STATUS = "OLD_REVIEW"
DISCUSSION_STATUS = "DISCUSSION"
CONFLICT = "CONFLICTING"
ALLOWED = {"MERGEABLE"}
CLOSED_STATES = {"CLOSED", "MERGED"}
REVIEW_BLOCKS = {"CHANGES_REQUESTED", "REVIEW_REQUIRED"}
BRANCH_BLOCKS = {"BEHIND", "BLOCKED", "DIRTY", "UNSTABLE", "HAS_HOOKS"}
SHORT = 10
FIELDS = """
state headRefOid isDraft mergeable mergeStateStatus reviewDecision
reviews:latestOpinionatedReviews(first:100){totalCount nodes{state author{login} commit{oid}}}
reviewThreads(first:100){totalCount nodes{isResolved}}
commits(last:1){nodes{commit{oid statusCheckRollup{state}}}}
"""
ALIAS = "item"
QUERY_TEMPLATE = """
%s:repository(owner:%s,name:%s){
 viewerPermission pullRequest(number:%s){%s}
}
"""


def merge_status(pr, permission, ci, unresolved, approvals):
    if pr[STATE] in CLOSED_STATES:
        return pr[STATE]
    if pr[STATE] != OPEN:
        return UNKNOWN
    if pr[DRAFT]:
        return DRAFT_STATUS
    if pr[MERGEABLE] == CONFLICT:
        return CONFLICT
    if pr[DECISION] in REVIEW_BLOCKS:
        return pr[DECISION]
    if unresolved:
        return DISCUSSION_STATUS
    if ci not in (SUCCESS, NONE):
        return CHECKS_STATUS
    if pr[MERGE] in BRANCH_BLOCKS:
        return pr[MERGE]
    if permission in READERS:
        return NO_WRITE_STATUS
    if pr[DECISION] == APPROVED and approvals == 0:
        return OLD_REVIEW_STATUS
    if (
        permission in WRITERS
        and pr[MERGE] == CLEAN
        and pr[MERGEABLE] in ALLOWED
        and pr[DECISION] in (None, APPROVED)
        and pr[DRAFT] is False
        and unresolved == 0
        and approvals is not None
    ):
        return READY
    return UNKNOWN


def complete(connection):
    return len(connection[NODES]) == connection[COUNT] and all(connection[NODES])


def summarize(repo):
    pr = repo[PULL]
    head = pr[HEAD]
    latest = pr[COMMITS][NODES][0][COMMIT]
    if not head or latest[OID] != head:
        return None
    checks = latest[CHECKS]
    ci = NONE if checks is None else checks[STATE]
    threads = pr[THREADS]
    unresolved = None
    if complete(threads) and all(isinstance(t[RESOLVED], bool) for t in threads[NODES]):
        unresolved = sum(not t[RESOLVED] for t in threads[NODES])
    reviews = pr[REVIEWS]
    approvals = None
    if complete(reviews):
        positive = [r for r in reviews[NODES] if r[STATE] == APPROVED]
        if all(r[AUTHOR] and r[COMMIT] and r[AUTHOR][LOGIN] for r in positive):
            approvals = len(
                {
                    r[AUTHOR][LOGIN].casefold()
                    for r in positive
                    if r[COMMIT][OID] == head
                }
            )
    return dict(
        head=head[:SHORT],
        ci=ci,
        threads=unresolved,
        approvals=approvals,
        merge=merge_status(pr, repo[PERMISSION], ci, unresolved, approvals),
    )


def query(fields):
    response = subprocess.run(
        CLI,
        input=json.dumps({QUERY: "{" + fields + "}"}),
        text=True,
        capture_output=True,
        timeout=TIMEOUT,
    )
    payload = json.loads(response.stdout)
    errors = payload.get(ERRORS) or []
    if any(not error.get(PATH) for error in errors) or (
        response.returncode and not errors
    ):
        return {}
    failed = {error[PATH][0] for error in errors}
    return {key: value for key, value in payload[DATA].items() if key not in failed}


def fetch(urls):
    fields = []
    aliases = {}
    for url in dict.fromkeys(urls):
        match = URL.fullmatch(url)
        if match:
            owner, repo, number = match.groups()
            alias = f"{ALIAS}{len(aliases)}"
            aliases[alias] = url
            fields.append(
                QUERY_TEMPLATE
                % (alias, json.dumps(owner), json.dumps(repo), number, FIELDS)
            )
    if not fields:
        return {}
    result = {}
    try:
        data = query("".join(fields))
    except (
        OSError,
        subprocess.SubprocessError,
        ValueError,
        KeyError,
        TypeError,
        AttributeError,
    ):
        return {}
    for alias, url in aliases.items():
        try:
            summary = summarize(data[alias])
            if summary:
                result[url] = summary
        except (KeyError, TypeError, IndexError, AttributeError):
            continue
    return result


if __name__ == "__main__":
    print(json.dumps(fetch(sys.argv[1:])))
