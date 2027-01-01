"""
Implementation Engine for Review Actions

Watches for pending_implementations.json trigger file.
For each approved item:
- Checks if already implemented (skips if so)
- Creates a branch per item
- Dispatches implementation (writes task file for Claude Code session)
- Updates DB status
- Sends Slack notification with summary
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


def is_already_implemented(action_key, review_date):
    item = _get_item_by_key(review_date, action_key)
    if not item:
        return False, "not_found"
    status = item.get("implementation_status", "")
    if status in ("pr_created", "merged"):
        if item.get("pr_number"):
            evidence = f"PR #{item['pr_number']}"
        elif item.get("commit_sha"):
            evidence = f"commit {item['commit_sha']}"
        else:
            evidence = "근거 없음"
        return True, f"already {status} ({evidence})"
    if status == "partial":
        return True, "already partial (일부만 구현, 남은 부분은 수동 확인)"
    if status == "skipped":
        return True, "skipped (폐기)"
    if status == "implementing":
        return True, "implementation in progress"
    return False, None


def analyze_revert_dependencies(action_key, review_date):
    item = _get_item_by_key(review_date, action_key)
    if not item:
        return {"error": "item not found"}

    branch = item.get("branch_name")
    if not branch:
        return {"error": "no branch recorded", "can_skip": True}

    try:
        diff_result = subprocess.run(
            ["git", "diff", "--name-only", f"main...{branch}"],
            capture_output=True, text=True, cwd=str(BASE_DIR),
        )
        changed_files = set(diff_result.stdout.strip().split("\n")) if diff_result.stdout.strip() else set()
    except Exception as e:
        return {"error": f"git diff failed: {e}"}

    if not changed_files:
        return {"changed_files": [], "dependencies": []}

    conn = get_conn()
    rows = conn.execute(
        "SELECT * FROM review_actions WHERE review_date=? AND action_key!=? AND implementation_status IN ('pr_created','partial','merged')",
        (review_date, action_key),
    ).fetchall()
    conn.close()

    dependencies = []
    for row in rows:
        other = dict(row)
        other_branch = other.get("branch_name")
        if not other_branch:
            continue
        try:
            other_diff = subprocess.run(
                ["git", "diff", "--name-only", f"main...{other_branch}"],
                capture_output=True, text=True, cwd=str(BASE_DIR),
            )
            other_files = set(other_diff.stdout.strip().split("\n")) if other_diff.stdout.strip() else set()
        except Exception:
            continue

        overlap = changed_files & other_files
        if overlap:
            dependencies.append({
                "action_key": other.get("action_key"),
                "title": other.get("title"),
                "pr_number": other.get("pr_number"),
                "branch": other_branch,
                "overlapping_files": sorted(overlap),
            })

    return {
        "changed_files": sorted(changed_files),
        "dependencies": dependencies,
    }


def dispatch_implementation(item, review_date):
    num = item["action_key"].replace("rec_", "")
    branch_name = f"impl/{review_date}-rec-{num}"
    task_file = TASKS_DIR / f"{review_date}_rec_{num}.md"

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
        "revert_needed": [],
    }

    for entry in items:
        action_key = entry.get("action_key", "")
        status = entry.get("status", "")
        title = entry.get("title", "")

        if status == "approved":
            already, reason = is_already_implemented(action_key, review_date)
            if already:
                summary["skipped"].append({
                    "action_key": action_key,
                    "title": title,
                    "reason": reason,
                })
                continue

            item = _get_item_by_key(review_date, action_key)
            if not item:
                summary["skipped"].append({
                    "action_key": action_key,
                    "title": title,
                    "reason": "not found in DB",
                })
                continue

            branch = dispatch_implementation(item, review_date)
            summary["dispatched"].append({
                "action_key": action_key,
                "title": title,
                "branch": branch,
            })

        elif status == "rejected":
            already, reason = is_already_implemented(action_key, review_date)
            if already and "already" in str(reason):
                deps = analyze_revert_dependencies(action_key, review_date)
                summary["revert_needed"].append({
                    "action_key": action_key,
                    "title": title,
                    "implementation_info": reason,
                    "dependencies": deps.get("dependencies", []),
                    "changed_files": deps.get("changed_files", []),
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
    revert_needed = summary.get("revert_needed", [])

    if dispatched:
        lines.append(f":rocket: *구현 시작 ({len(dispatched)}건)*")
        for d in dispatched:
            lines.append(f"  • {d['title']} → `{d['branch']}`")

    if skipped:
        lines.append(f":fast_forward: *구현 시작 안 함 ({len(skipped)}건)*")
        for s in skipped:
            lines.append(f"  • {s['title']}: {s['reason']}")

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
            else:
                lines.append("    의존성 없음 — 단독 revert 가능")

    if not dispatched and not skipped and not revert_needed:
        lines.append("처리할 항목이 없습니다.")

    import requests as req
    try:
        req.post(
            "https://slack.com/api/chat.postMessage",
            headers={"Authorization": f"Bearer {token}"},
            json={"channel": channel, "text": "\n".join(lines)},
        )
    except Exception as e:
        log.error("Slack send failed: %s", e)
