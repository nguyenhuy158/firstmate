import json
from pathlib import Path
import re
import subprocess
import sys

if sys.flags.isolated:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import pr_badges as badges

CHECK = "check"
CONFIRM = "confirm"
SHA = re.compile(r"[a-f0-9]{40}")
REPO = "repository"
VIEWER = "viewer"
ID = "id"
BASE = "baseRefName"
STATUS = "merge"
MERGED = "MERGED"
METHODS = {
    "SQUASH": "squashMergeAllowed",
    "MERGE": "mergeCommitAllowed",
    "REBASE": "rebaseMergeAllowed",
}
DETAIL = """
viewer{login}
repository(owner:%s,name:%s){
 viewerPermission squashMergeAllowed mergeCommitAllowed rebaseMergeAllowed
 pullRequest(number:%s){id baseRefName %s}
}
"""
MUTATION = """
mutation Merge($input:MergePullRequestInput!){
 mergePullRequest(input:$input){pullRequest{id state headRefOid}}
}
"""
MERGE = "mergePullRequest"
VARIABLES = "variables"
INPUT = "input"
PULL_ID = "pullRequestId"
EXPECTED = "expectedHeadOid"
METHOD = "mergeMethod"
INVALID = "Không xác minh được PR. Bấm Đọc lại để kiểm tra."
CHANGED = "PR, tài khoản hoặc phương thức đã thay đổi. Bấm Đọc lại trước khi merge."
BLOCKED = "Chưa thể merge. Kiểm tra quyền ghi, trạng thái PR, CI và review."
UNKNOWN = "Chưa xác minh được kết quả. Kiểm tra lại trạng thái PR trước khi thử tiếp."
REASONS = {
    badges.NO_WRITE_STATUS: "Tài khoản GitHub không có quyền merge.",
    badges.CHECKS_STATUS: "CI chưa thành công. Chờ kiểm tra xong rồi thử lại.",
    badges.DRAFT_STATUS: "PR còn ở dạng nháp.",
    badges.DISCUSSION_STATUS: "Còn thảo luận chưa giải quyết.",
    badges.CONFLICT: "Cần xử lý xung đột trước khi merge.",
    badges.OLD_REVIEW_STATUS: "Commit hiện tại cần được duyệt lại.",
}
FAILURES = (
    OSError,
    ValueError,
    TypeError,
    IndexError,
    KeyError,
    AttributeError,
    subprocess.SubprocessError,
)


def submit(node, head, method):
    variables = {INPUT: {PULL_ID: node, EXPECTED: head, METHOD: method}}
    try:
        response = subprocess.run(
            badges.CLI,
            input=json.dumps({badges.QUERY: MUTATION, VARIABLES: variables}),
            text=True,
            capture_output=True,
            timeout=badges.TIMEOUT,
        )
        payload = json.loads(response.stdout)
        if not response.returncode and not payload.get(badges.ERRORS):
            pr = payload[badges.DATA][MERGE][badges.PULL]
            if (
                pr[ID] == node
                and pr[badges.STATE] == MERGED
                and pr[badges.HEAD] == head
            ):
                return dict(merged=True)
    except FAILURES:
        pass
    return dict(error=UNKNOWN)


def handle(action, url, head, *args):
    match = badges.URL.fullmatch(url)
    if not match or not SHA.fullmatch(head) or action not in (CHECK, CONFIRM):
        return dict(error=INVALID)
    owner, name, number = match.groups()
    fields = DETAIL % (
        json.dumps(owner),
        json.dumps(name),
        number,
        badges.fields_for(number),
    )
    info = badges.query(fields)
    viewer = info[VIEWER][badges.LOGIN]
    repo = info[REPO]
    pr = repo[badges.PULL]
    node, base = pr[ID], pr[BASE]
    if not all(isinstance(value, str) and value for value in (viewer, node, base)):
        return dict(error=INVALID)
    if pr[badges.HEAD] != head:
        return dict(error=CHANGED)
    if pr[badges.STATE] == MERGED:
        return dict(merged=True)
    summary = badges.summarize(repo)
    methods = [key for key, field in METHODS.items() if repo[field] is True]
    if not summary or not methods:
        return dict(error=BLOCKED)
    if summary[STATUS] != badges.READY:
        return dict(error=REASONS.get(summary[STATUS], BLOCKED))
    if action == CHECK:
        return dict(plan=dict(viewer=viewer, node=node, base=base, methods=methods))
    if not any(args == (node, base, viewer, method) for method in methods):
        return dict(error=CHANGED)
    return submit(node, head, args[-1])


if __name__ == "__main__":
    try:
        result = handle(*sys.argv[1:])
    except FAILURES:
        result = dict(error=INVALID)
    print(json.dumps(result))
