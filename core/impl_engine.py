"""
Implementation Engine for Review Actions

The dashboard submit writes pending_implementations.json and calls process_trigger().
For each approved item:
- Checks if already implemented or queued (skips if so)
- Writes a task file for a Claude Code session (branch name only; the session creates it)
- Updates DB status to queued
For each rejected item:
- queued: cancels it (status none, task file removed)
- pr_created/partial/merged: writes a revert task file
Then sends a Slack notification with the summary.
"""

import json
import logging
import os
import subprocess
from datetime import datetime
from pathlib import Path

try:
    from config import *
except Exception:
    pass
from core.database import get_conn

log = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
TRIGGER_FILE = BASE_DIR / "data" / "pending_implementations.json"
TASKS_DIR = BASE_DIR / "data" / "impl_tasks"
RESULTS_DIR = BASE_DIR / "data" / "impl_results"

DONE_STATUSES = ("pr_created", "partial", "merged")
SUBPROCESS_TIMEOUT_SEC = 10
SLACK_TIMEOUT_SEC = 10


def check_trigger():
    if not TRIGGER_FILE.exists():
        return None
    try:
        data = json.loads(TRIGGER_FILE.read_text())
        if data.get("items"):
            return data
        return None
    except (json.JSONDecodeError, KeyError):
        return None


def _get_implementation_status(action_id):
    conn = get_conn()
    row = conn.execute(
        "SELECT implementation_status FROM review_actions WHERE id = ?",
        (action_id,),
    ).fetchone()
    conn.close()
    if row is None:
        return None
    return row[0] if isinstance(row, (tuple, list)) else row.get("implementation_status")


def _update_impl_status(action_id, status, branch_name=None, pr_number=None):
    conn = get_conn()
    if branch_name and pr_number:
        conn.execute(
            "UPDATE review_actions SET implementation_status=?, branch_name=?, pr_number=? WHERE id=?",
            (status, branch_name, pr_number, action_id),
        )
    elif branch_name:
        conn.execute(
            "UPDATE review_actions SET implementation_status=?, branch_name=? WHERE id=?",
            (status, branch_name, action_id),
        )
    else:
        conn.execute(
            "UPDATE review_actions SET implementation_status=? WHERE id=?",
            (status, action_id),
        )
    conn.commit()
    conn.close()


def _get_item_by_key(review_date, action_key):
    conn = get_conn()
    row = conn.execute(
        "SELECT * FROM review_actions WHERE review_date=? AND action_key=?",
        (review_date, action_key),
    ).fetchone()
    conn.close()
    return dict(row) if row else None


def _evidence(item):
    if item.get("pr_number"):
        return f"PR #{item['pr_number']}"
    if item.get("commit_sha"):
        return f"commit {item['commit_sha']}"
    return "근거 없음"


def is_already_implemented(action_key, review_date):
    item = _get_item_by_key(review_date, action_key)
    if not item:
        return False, "not_found"
    status = item.get("implementation_status", "")
    if status == "merged":
        return True, f"이미 완료 (머지 완료, {_evidence(item)})"
    if status == "pr_created":
        return True, f"이미 완료 (머지 대기, {_evidence(item)})"
    if status == "partial":
        return True, "일부만 구현됨 (남은 부분은 수동 확인)"
    if status == "skipped":
        return True, "폐기된 항목"
    if status == "implementing":
        return True, "구현 중"
    if status == "queued":
        return True, "이미 대기 중"
    return False, None


def _pr_files(pr_number):
    try:
        result = subprocess.run(
            ["gh", "pr", "view", str(pr_number), "--json", "files"],
            capture_output=True, text=True, cwd=str(BASE_DIR),
            timeout=SUBPROCESS_TIMEOUT_SEC,
        )
        if result.returncode != 0:
            log.warning("gh pr view %s failed: %s", pr_number, result.stderr.strip())
            return None
        return {f["path"] for f in json.loads(result.stdout)["files"]} or None
    except (OSError, subprocess.SubprocessError, ValueError, KeyError, TypeError) as e:
        log.warning("gh pr view %s failed: %s", pr_number, e)
        return None


def _branch_files(branch):
    try:
        result = subprocess.run(
            ["git", "diff", "--name-only", f"main...{branch}"],
            capture_output=True, text=True, cwd=str(BASE_DIR),
            timeout=SUBPROCESS_TIMEOUT_SEC,
        )
    except (OSError, subprocess.SubprocessError) as e:
        log.warning("git diff %s failed: %s", branch, e)
        return None
    if result.returncode != 0:
        log.warning("git diff %s failed: %s", branch, result.stderr.strip())
        return None
    # 머지된 브랜치는 diff 가 비므로 "바꾼 파일 없음"이 아니라 "알 수 없음"이다.
    return set(result.stdout.split()) or None


def _changed_files(item, cache):
    """항목이 바꾼 파일. PR 목록을 먼저 보고, 안 되면 브랜치 diff. 알 수 없으면 None."""
    pr_number = item.get("pr_number")
    branch = item.get("branch_name")
    key = (pr_number, branch)
    if key not in cache:
        files = _pr_files(pr_number) if pr_number else None
        if files is None and branch:
            files = _branch_files(branch)
        cache[key] = files
    return cache[key]


def analyze_revert_dependencies(action_key, review_date, cache=None):
    item = _get_item_by_key(review_date, action_key)
    if not item:
        return {"error": "item not found"}

    cache = {} if cache is None else cache
    changed_files = _changed_files(item, cache)
    if changed_files is None:
        return {"error": "바꾼 파일을 확인할 수 없음", "changed_files": [], "dependencies": []}

    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM review_actions WHERE review_date=? AND action_key!=? AND implementation_status IN ('pr_created','partial','merged')",
        (review_date, action_key),
    ).fetchall()
    conn.close()

    dependencies = []
    unchecked = []
    for row in rows:
        other = dict(row)
        other_files = _changed_files(other, cache)
        if other_files is None:
            unchecked.append(other.get("title"))
            continue

        overlap = changed_files & other_files
        if overlap:
            dependencies.append({
                "action_key": other.get("action_key"),
                "title": other.get("title"),
                "pr_number": other.get("pr_number"),
                "branch": other.get("branch_name"),
                "overlapping_files": sorted(overlap),
            })

    return {
        "changed_files": sorted(changed_files),
        "dependencies": dependencies,
        "unchecked": unchecked,
    }


def _task_path(review_date, action_key, suffix=""):
    num = action_key.replace("rec_", "")
    return TASKS_DIR / f"{review_date}_rec_{num}{suffix}.md"


def dispatch_implementation(item, review_date):
    num = item["action_key"].replace("rec_", "")
    branch_name = f"impl/{review_date}-rec-{num}"
    task_file = _task_path(review_date, item["action_key"])

    task_content = f"""# Implementation Task: {item['title']}

- **Review Date**: {review_date}
- **Action Key**: {item['action_key']}
- **Priority**: {item.get('priority', 'medium')}
- **Description**: {item.get('description', '')}

## Instructions

Implement the changes described above.
Create branch `{branch_name}`, commit, push, and create a PR.

## Context

This task was auto-dispatched by the implementation engine
after user approval on the review dashboard.
"""

    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    task_file.write_text(task_content)

    _update_impl_status(item["id"], "queued", branch_name=branch_name)

    log.info("Dispatched implementation for %s on branch %s", item["action_key"], branch_name)
    return branch_name


def cancel_queued(item, review_date):
    _task_path(review_date, item["action_key"]).unlink(missing_ok=True)
    conn = get_conn()
    conn.execute(
        "UPDATE review_actions SET implementation_status='none', branch_name=NULL WHERE id=?",
        (item["id"],),
    )
    conn.commit()
    conn.close()
    log.info("Cancelled queued implementation for %s/%s", review_date, item["action_key"])


def write_revert_task(item, review_date, deps):
    num = item["action_key"].replace("rec_", "")
    task_file = _task_path(review_date, item["action_key"], "_revert")

    if deps.get("error"):
        dep_lines = f"- 확인 불가: {deps['error']}"
    else:
        found = [
            f"- {d['title']} (PR #{d.get('pr_number') or '?'}): {', '.join(d['overlapping_files'])}"
            for d in deps.get("dependencies", [])
        ]
        found += [f"- 확인 못 함: {title}" for title in deps.get("unchecked", [])]
        dep_lines = "\n".join(found) or "- 같은 날짜 리뷰 항목 중 겹치는 파일 없음"
    files = "\n".join(f"- {f}" for f in deps.get("changed_files", [])) or "- 확인 불가"

    TASKS_DIR.mkdir(parents=True, exist_ok=True)
    task_file.write_text(f"""# Revert Task: {item['title']}

- **Review Date**: {review_date}
- **Action Key**: {item['action_key']}
- **Implementation Status**: {item.get('implementation_status')}
- **Evidence**: {_evidence(item)}
- **Branch**: {item.get('branch_name') or '없음'}

## Changed Files

{files}

## Dependencies

{dep_lines}

## Instructions

사용자가 구현 후에 이 항목을 거부했습니다.
- 머지된 변경이면 `revert/{review_date}-rec-{num}` 브랜치에서 되돌리고 PR 을 만드세요. 머지는 사용자가 합니다.
- PR 이 머지 전이면 머지하지 말고, PR 을 닫을지 사용자에게 확인하세요.
- 겹치는 항목이나 확인 못 한 항목이 있으면 되돌리기 전에 영향을 확인하세요.
""")
    log.info("Wrote revert task for %s/%s", review_date, item["action_key"])
    return task_file.name


def process_trigger():
    trigger_data = check_trigger()
    if not trigger_data:
        return None

    review_date = trigger_data.get("review_date", "")
    items = trigger_data.get("items", [])
    submitted_at = trigger_data.get("submitted_at", "")

    summary = {
        "review_date": review_date,
        "submitted_at": submitted_at,
        "processed_at": datetime.now().isoformat(),
        "dispatched": [],
        "skipped": [],
        "cancelled": [],
        "revert_needed": [],
    }
    file_cache = {}

    for entry in items:
        action_key = entry.get("action_key", "")
        status = entry.get("status", "")
        record = {"action_key": action_key, "title": entry.get("title", "")}

        if status not in ("approved", "rejected"):
            continue
        item = _get_item_by_key(review_date, action_key)
        if not item:
            if status == "approved":
                summary["skipped"].append({**record, "reason": "DB에 없는 항목"})
            continue
        impl_status = item.get("implementation_status") or "none"

        if status == "approved":
            already, reason = is_already_implemented(action_key, review_date)
            # 마지막 결정이 승인이면 남아 있는 되돌림 요청은 거둔다.
            revert_file = _task_path(review_date, action_key, "_revert")
            if revert_file.exists():
                revert_file.unlink()
                reason = f"{reason}, 이전 되돌림 요청은 삭제" if reason else reason
            if already:
                summary["skipped"].append({**record, "reason": reason})
                continue
            branch = dispatch_implementation(item, review_date)
            summary["dispatched"].append({**record, "branch": branch})

        elif impl_status == "queued":
            cancel_queued(item, review_date)
            summary["cancelled"].append(record)

        elif impl_status == "implementing":
            summary["skipped"].append({**record, "reason": "구현 중이라 자동 취소 안 됨 (수동 확인)"})

        elif impl_status in DONE_STATUSES:
            deps = analyze_revert_dependencies(action_key, review_date, file_cache)
            summary["revert_needed"].append({
                **record,
                "implementation_info": is_already_implemented(action_key, review_date)[1],
                "dependencies": deps.get("dependencies", []),
                "unchecked": deps.get("unchecked", []),
                "dependency_error": deps.get("error"),
                "changed_files": deps.get("changed_files", []),
                "task_file": write_revert_task(item, review_date, deps),
            })

    RESULTS_DIR.mkdir(parents=True, exist_ok=True)
    result_file = RESULTS_DIR / f"{review_date}.json"
    result_file.write_text(json.dumps(summary, indent=2, ensure_ascii=False))

    try:
        TRIGGER_FILE.unlink()
    except OSError:
        pass

    send_implementation_report(summary)

    return summary


def send_implementation_report(summary):
    token = os.getenv("SLACK_BOT_TOKEN", "")
    channel = os.getenv("SLACK_CHANNEL_ID", "")
    if not token or not channel:
        log.warning("Slack credentials not found, skipping report")
        return

    date = summary.get("review_date", "")
    lines = [f":gear: *{date} 구현 엔진 처리 결과*\n"]

    dispatched = summary.get("dispatched", [])
    skipped = summary.get("skipped", [])
    cancelled = summary.get("cancelled", [])
    revert_needed = summary.get("revert_needed", [])

    if dispatched:
        lines.append(f":rocket: *구현 대기 등록 ({len(dispatched)}건)*")
        for d in dispatched:
            lines.append(f"  • {d['title']} → `{d['branch']}`")

    if skipped:
        lines.append(f":fast_forward: *구현 시작 안 함 ({len(skipped)}건)*")
        for s in skipped:
            lines.append(f"  • {s['title']}: {s['reason']}")

    if cancelled:
        lines.append(f":no_entry_sign: *대기 취소 ({len(cancelled)}건)*")
        for c in cancelled:
            lines.append(f"  • {c['title']}")

    if revert_needed:
        lines.append(f":warning: *revert 필요 ({len(revert_needed)}건) — 의존성 확인 필요*")
        for r in revert_needed:
            lines.append(f"  • {r['title']} ({r['implementation_info']})")
            deps = r.get("dependencies", [])
            if deps:
                lines.append("    :rotating_light: *의존성 충돌:*")
                for dep in deps:
                    files = ", ".join(dep["overlapping_files"][:3])
                    lines.append(f"      → {dep['title']} (PR #{dep.get('pr_number','?')}) — 겹치는 파일: {files}")
                lines.append("    > revert 진행 시 위 항목에 영향. 대시보드에서 함께 거부 후 재전송하세요.")
            unchecked = r.get("unchecked", [])
            if r.get("dependency_error"):
                lines.append(f"    의존성 확인 불가: {r['dependency_error']}")
            elif unchecked:
                lines.append(f"    확인 못 한 항목: {', '.join(unchecked)}")
            elif not deps:
                lines.append("    같은 날짜 리뷰 항목 중 겹치는 파일 없음")

    if not dispatched and not skipped and not cancelled and not revert_needed:
        lines.append("처리할 항목이 없습니다.")

    import requests as req
    try:
        req.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json={"channel": channel, "text": "\n".join(lines)},
            timeout=SLACK_TIMEOUT_SEC,
        )
    except Exception as e:
        log.error("Slack send failed: %s", e)
