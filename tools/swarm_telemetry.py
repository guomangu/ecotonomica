from __future__ import annotations

import json
import sqlite3
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

KNOWN_AGENT_NAMES = {
    "qa_mini_orchestrator",
    "worker_frontend",
    "worker_backend",
    "worker_db",
    "worker_tests",
    "explorer",
}
_AGENT_NAME_KEYS = {"agent_name", "agent_type", "agent_role"}


def parse_jsonl_event(line: str) -> dict[str, Any] | None:
    try:
        value = json.loads(line)
    except (json.JSONDecodeError, TypeError):
        return None
    return value if isinstance(value, dict) and isinstance(value.get("type"), str) else None


def _named_agent(value: Any) -> str | None:
    if isinstance(value, dict):
        for key, nested in value.items():
            if key.lower() in _AGENT_NAME_KEYS and isinstance(nested, str):
                candidate = nested.strip()
                if candidate:
                    return candidate[:120]
        for nested in value.values():
            found = _named_agent(nested)
            if found:
                return found
    elif isinstance(value, list):
        for nested in value:
            found = _named_agent(nested)
            if found:
                return found
    return None


def describe_agent_activity(event: dict[str, Any]) -> dict[str, str] | None:
    item = event.get("item") if isinstance(event.get("item"), dict) else {}
    event_type = str(event.get("type", "")).lower()
    item_type = str(item.get("type", "")).lower()
    tool_name = str(item.get("tool", item.get("name", item.get("tool_name", "")))).lower()
    name = _named_agent(event)
    context = f"{event_type} {item_type} {tool_name}"
    has_spawn_context = any(token in context for token in ("spawn", "subagent", "collab"))
    if not name and has_spawn_context:
        encoded = json.dumps(event, ensure_ascii=False).lower()
        name = next((candidate for candidate in sorted(KNOWN_AGENT_NAMES) if candidate in encoded), None)

    has_agent_lifecycle = event_type.startswith("agent.") or (
        "agent" in item_type and item_type != "agent_message"
    )
    is_agent_event = bool(name or has_spawn_context or has_agent_lifecycle)
    if not is_agent_event:
        return None

    identifier = (
        item.get("agent_id")
        or event.get("agent_id")
        or item.get("id")
        or item.get("call_id")
        or event.get("id")
        or name
        or tool_name
        or "agent"
    )
    if not name:
        name = str(item.get("agent_id") or item.get("name") or tool_name or "agent")[:120]

    raw_status = str(item.get("status", event.get("status", ""))).lower()
    if any(token in event_type for token in ("failed", "error")) or raw_status in {"failed", "error"}:
        status = "FAILED"
    elif any(token in event_type for token in ("completed", "finished", "ended")) or raw_status in {
        "completed",
        "done",
        "finished",
    }:
        status = "DONE"
    else:
        status = "RUNNING"
    return {"agent_id": str(identifier)[:160], "agent_name": name, "status": status}


def record_jsonl_event(
    database: str,
    *,
    project_name: str,
    run_id: str,
    cycle: int,
    event: dict[str, Any],
) -> None:
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    usage = event.get("usage") if isinstance(event.get("usage"), dict) else {}
    input_tokens = usage.get("input_tokens", usage.get("input_token_count", usage.get("prompt_tokens", 0)))
    output_tokens = usage.get(
        "output_tokens", usage.get("output_token_count", usage.get("completion_tokens", 0))
    )
    try:
        input_tokens = max(0, int(input_tokens or 0))
    except (TypeError, ValueError):
        input_tokens = 0
    try:
        output_tokens = max(0, int(output_tokens or 0))
    except (TypeError, ValueError):
        output_tokens = 0

    conn = sqlite3.connect(database, timeout=30)
    try:
        conn.execute(
            "UPDATE daemon_cycles SET event_count = COALESCE(event_count, 0) + 1, "
            "input_tokens = COALESCE(input_tokens, 0) + ?, "
            "output_tokens = COALESCE(output_tokens, 0) + ? "
            "WHERE run_id = ? AND cycle = ?",
            (input_tokens, output_tokens, run_id, cycle),
        )
        agent = describe_agent_activity(event)
        if agent:
            finished_at = now if agent["status"] in {"DONE", "FAILED"} else None
            conn.execute(
                "INSERT INTO agent_activity "
                "(project_name, run_id, cycle, agent_id, agent_name, status, started_at, updated_at, finished_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(run_id, cycle, agent_id) DO UPDATE SET "
                "agent_name = excluded.agent_name, status = excluded.status, updated_at = excluded.updated_at, "
                "finished_at = CASE WHEN excluded.status IN ('DONE', 'FAILED') "
                "THEN excluded.finished_at ELSE agent_activity.finished_at END",
                (
                    project_name,
                    run_id,
                    cycle,
                    agent["agent_id"],
                    agent["agent_name"],
                    agent["status"],
                    now,
                    now,
                    finished_at,
                ),
            )
        conn.commit()
    finally:
        conn.close()


def close_cycle_agents(database: str, run_id: str, cycle: int, status: str) -> None:
    if status not in {"DONE", "FAILED", "INTERRUPTED"}:
        raise ValueError("Statut final d’agent invalide.")
    now = datetime.now().astimezone().isoformat(timespec="seconds")
    conn = sqlite3.connect(database, timeout=30)
    try:
        conn.execute(
            "UPDATE agent_activity SET status = ?, updated_at = ?, finished_at = ? "
            "WHERE run_id = ? AND cycle = ? AND status = 'RUNNING'",
            (status, now, now, run_id, cycle),
        )
        conn.commit()
    finally:
        conn.close()


def git_activity_counts(repo_dir: Path) -> tuple[int, int, int] | None:
    if not (repo_dir / ".git").exists():
        return None
    files_result = subprocess.run(
        ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if files_result.returncode:
        return None
    files = {path for path in files_result.stdout.split("\0") if path}
    directories: set[str] = set()
    for path in files:
        parts = Path(path).parts[:-1]
        for depth in range(1, len(parts) + 1):
            directories.add("/".join(parts[:depth]))
    changed_result = subprocess.run(
        ["git", "status", "--porcelain=v1", "-z", "--untracked-files=all", "--no-renames"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    changed = (
        len([entry for entry in changed_result.stdout.split("\0") if entry])
        if changed_result.returncode == 0
        else 0
    )
    return len(files), len(directories), changed
