from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daemon import autonomous_runner
from tools import daemon_service, swarm_mcp
from tools.swarm_telemetry import describe_agent_activity, parse_jsonl_event, record_jsonl_event


class SystemdUnitTests(unittest.TestCase):
    def test_unit_restarts_failures_and_survives_user_logout(self) -> None:
        unit = daemon_service.render_unit(
            "example",
            "a" * 32,
            systemd_inhibit=Path("/usr/bin/systemd-inhibit"),
            python_bin=Path("/opt/my portable/.venv/bin/python"),
            runner=Path("/opt/my portable/daemon/autonomous_runner.py"),
            base_dir=Path("/opt/my portable"),
            path="/opt/codex/bin:/usr/bin",
            home="/home/test user",
            codex_home="/home/test user/.codex",
        )

        self.assertIn("Restart=on-failure", unit)
        self.assertIn("RestartForceExitStatus=SIGTERM SIGINT", unit)
        self.assertIn("RestartSec=30s", unit)
        self.assertIn("StartLimitIntervalSec=0", unit)
        self.assertIn("WantedBy=default.target", unit)
        self.assertIn("WorkingDirectory=/opt/my\\x20portable", unit)
        self.assertIn('"--what=sleep" "--mode=block"', unit)
        self.assertIn("StandardOutput=journal", unit)
        self.assertIn('Environment="HOME=/home/test user"', unit)
        self.assertNotIn("OPENAI_API_KEY", unit)
        self.assertNotIn("CODEX_API_KEY", unit)

    def test_unit_quotes_systemd_specifiers_and_rejects_newlines(self) -> None:
        quoted = daemon_service._quote_unit_argument("/tmp/100% ready")
        self.assertEqual(quoted, '"/tmp/100%% ready"')
        with self.assertRaises(ValueError):
            daemon_service._quote_unit_argument("bad\npath")


class DaemonStatusTests(unittest.TestCase):
    def test_intentionally_stopped_run_is_not_reported_as_interrupted(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            service = {
                "LoadState": "loaded",
                "UnitFileState": "disabled",
                "ActiveState": "inactive",
                "SubState": "dead",
            }
            with (
                patch.object(swarm_mcp, "STATE_DIR", state),
                patch.object(swarm_mcp, "DB_PATH", state / "swarm.db"),
                patch.object(swarm_mcp, "unit_properties", return_value=service),
            ):
                conn = swarm_mcp._get_db()
                conn.execute(
                    "INSERT INTO daemon_runs "
                    "(run_id, project_name, pid, started_at, finished_at, status, exit_reason) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        "run-stopped",
                        "example",
                        99999999,
                        "2026-12-13T00:00:00+01:00",
                        "2026-12-13T00:01:00+01:00",
                        "STOPPED",
                        "arrêt volontaire",
                    ),
                )
                conn.commit()
                conn.close()

                report = swarm_mcp.get_swarm_status("example")

                conn = swarm_mcp._get_db()
                status = conn.execute(
                    "SELECT status FROM daemon_runs WHERE run_id = ?", ("run-stopped",)
                ).fetchone()[0]
                conn.close()

        self.assertIn("Démon : STOPPED", report)
        self.assertIn("unité systemd désactivée", report)
        self.assertNotIn("INTERRUPTED (dernier PID terminé", report)
        self.assertEqual(status, "STOPPED")


class SystemdEnvironmentTests(unittest.TestCase):
    def test_systemctl_supplies_user_bus_when_mcp_environment_omits_it(self) -> None:
        runtime_directory = Path(f"/run/user/{os.getuid()}")
        bus = runtime_directory / "bus"
        if not runtime_directory.is_dir() or not bus.exists():
            self.skipTest("bus systemd utilisateur absent")

        completed = subprocess.CompletedProcess(["systemctl"], 0, "", "")
        with (
            patch.dict(os.environ, {"XDG_RUNTIME_DIR": "", "DBUS_SESSION_BUS_ADDRESS": ""}),
            patch.object(daemon_service.subprocess, "run", return_value=completed) as run,
        ):
            daemon_service.systemctl("show", "default.target")

        environment = run.call_args.kwargs["env"]
        self.assertEqual(environment["XDG_RUNTIME_DIR"], str(runtime_directory))
        self.assertEqual(environment["DBUS_SESSION_BUS_ADDRESS"], f"unix:path={bus}")


class BlockedObjectiveTests(unittest.TestCase):
    def test_roadmap_and_status_keep_history_out_of_the_active_snapshot(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            with (
                patch.object(swarm_mcp, "STATE_DIR", state),
                patch.object(swarm_mcp, "DB_PATH", state / "swarm.db"),
                patch.object(swarm_mcp, "WORKSPACE_DIR", root / "workspace"),
                patch.object(swarm_mcp, "unit_properties", return_value=None),
            ):
                swarm_mcp.update_roadmap_checkpoint("example", "Old cycle", "DONE", "Old proof.")
                swarm_mcp.update_roadmap_checkpoint("example", "Replaced goal", "SUPERSEDED", "Replaced by current priorities.")
                swarm_mcp.update_roadmap_checkpoint("example", "Current work", "IN_PROGRESS", "Current scope.")
                state.mkdir(parents=True, exist_ok=True)
                (state / "example.log").write_text("Ancien événement CLI\n", encoding="utf-8")
                roadmap = (root / "workspace" / "example" / "ROADMAP.md").read_text(encoding="utf-8")
                report = swarm_mcp.get_swarm_status("example")

        self.assertIn("Current work", roadmap)
        self.assertNotIn("Old cycle", roadmap)
        self.assertNotIn("Replaced goal", roadmap)
        self.assertIn("uniquement les objectifs ouverts", roadmap)
        self.assertIn("Historique compact : 1 terminés, 1 remplacés ou différés", report)
        self.assertIn("Current work", report)
        self.assertNotIn("Old cycle", report)
        self.assertNotIn("Replaced goal", report)
        self.assertNotIn("Ancien événement CLI", report)

    def test_blocked_status_requires_a_resume_condition_and_uses_distinct_checkbox(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.object(swarm_mcp, "STATE_DIR", root / "state"),
                patch.object(swarm_mcp, "DB_PATH", root / "state" / "swarm.db"),
                patch.object(swarm_mcp, "WORKSPACE_DIR", root / "workspace"),
            ):
                with self.assertRaisesRegex(ValueError, "condition de reprise"):
                    swarm_mcp.update_roadmap_checkpoint("example", "Waiting", "BLOCKED")
                swarm_mcp.update_roadmap_checkpoint(
                    "example", "Waiting", "BLOCKED", "Reprendre quand le compte de test sera prêt."
                )
                roadmap = (root / "workspace" / "example" / "ROADMAP.md").read_text(encoding="utf-8")

        self.assertIn("- [-] **Waiting** (`BLOCKED`", roadmap)
        self.assertIn("Reprendre quand le compte de test sera prêt.", roadmap)

    def test_superseded_status_requires_reason_and_is_not_an_active_objective(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.object(swarm_mcp, "STATE_DIR", root / "state"),
                patch.object(swarm_mcp, "DB_PATH", root / "state" / "swarm.db"),
                patch.object(swarm_mcp, "WORKSPACE_DIR", root / "workspace"),
            ):
                with self.assertRaisesRegex(ValueError, "SUPERSEDED"):
                    swarm_mcp.update_roadmap_checkpoint("example", "Old work", "SUPERSEDED")
                swarm_mcp.update_roadmap_checkpoint(
                    "example", "Old work", "SUPERSEDED", "Remplacé par la priorité actuelle."
                )
                roadmap = (root / "workspace" / "example" / "ROADMAP.md").read_text(encoding="utf-8")

        self.assertIn("Aucun objectif ouvert", roadmap)
        self.assertNotIn("Old work", roadmap)

    def test_database_migrates_existing_run_history(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir()
            database = state / "swarm.db"
            conn = sqlite3.connect(database)
            conn.execute(
                "CREATE TABLE daemon_runs (run_id TEXT PRIMARY KEY, project_name TEXT NOT NULL, "
                "pid INTEGER, max_hours REAL, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL)"
            )
            conn.commit()
            conn.close()
            with patch.object(swarm_mcp, "STATE_DIR", state), patch.object(swarm_mcp, "DB_PATH", database):
                migrated = swarm_mcp._get_db()
                columns = {row[1] for row in migrated.execute("PRAGMA table_info(daemon_runs)")}
                migrated.close()

        self.assertTrue(
            {"exit_reason", "exit_code", "stop_signal", "restart_count", "last_cycle"}.issubset(columns)
        )

    def test_user_response_can_reopen_a_blocked_goal(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with (
                patch.object(swarm_mcp, "STATE_DIR", root / "state"),
                patch.object(swarm_mcp, "DB_PATH", root / "state" / "swarm.db"),
                patch.object(swarm_mcp, "WORKSPACE_DIR", root / "workspace"),
            ):
                swarm_mcp.update_roadmap_checkpoint(
                    "example", "Waiting", "BLOCKED", "Reprendre quand la réponse sera connue."
                )
                swarm_mcp.update_roadmap_checkpoint(
                    "example", "Waiting", "PENDING", "La réponse est arrivée; poursuivre."
                )
                roadmap = (root / "workspace" / "example" / "ROADMAP.md").read_text(encoding="utf-8")

        self.assertIn("- [ ] **Waiting** (`PENDING`", roadmap)
        self.assertIn("La réponse est arrivée; poursuivre.", roadmap)

    def test_sqlite_objectives_skip_blocked_and_keep_pending(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "swarm.db"
            conn = sqlite3.connect(database)
            conn.execute(
                "CREATE TABLE milestones (id INTEGER PRIMARY KEY, project_name TEXT, milestone_title TEXT, "
                "status TEXT, summary TEXT)"
            )
            conn.executemany(
                "INSERT INTO milestones VALUES (?, 'example', ?, ?, ?)",
                [
                    (1, "Waiting", "BLOCKED", "Reprendre après réponse."),
                    (2, "Next facet", "PENDING", "Audit indépendant."),
                    (3, "Done", "DONE", "Terminé."),
                ],
            )
            conn.commit()
            conn.close()
            with patch.object(autonomous_runner, "DB_PATH", database):
                actionable, blocked = autonomous_runner._objective_snapshot("example")

        self.assertEqual([row[:2] for row in actionable], [("Next facet", "PENDING")])
        self.assertEqual(blocked, [("Waiting", "Reprendre après réponse.")])

    def test_legacy_roadmap_parses_blocked_marker_without_reopening_it(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            roadmap = root / "workspace" / "legacy" / "ROADMAP.md"
            roadmap.parent.mkdir(parents=True)
            roadmap.write_text(
                "- [ ] **Old pending** (`PENDING`)\n"
                "- [-] **Waiting** (`BLOCKED`)\n"
                "- [x] **Done** (`DONE`)\n",
                encoding="utf-8",
            )
            with (
                patch.object(autonomous_runner, "DB_PATH", root / "missing.db"),
                patch.object(autonomous_runner, "BASE_DIR", root),
            ):
                actionable, blocked = autonomous_runner._objective_snapshot("legacy")

        self.assertEqual([row[:2] for row in actionable], [("Old pending", "PENDING")])
        self.assertEqual([title for title, _reason in blocked], ["Waiting"])

    def test_prompt_says_to_skip_blockers_and_continue_another_facet(self) -> None:
        prompt = autonomous_runner._cycle_prompt(
            "example",
            Path("workspace/example"),
            1,
            [],
            [("Waiting", "Reprendre quand le compte sera prêt.")],
            (),
            False,
        )

        self.assertIn("Aucun objectif actionnable", prompt)
        self.assertIn("Jalons explicitement BLOCKED", prompt)
        self.assertIn("une facette utile et indépendante", prompt)
        self.assertIn("ne pose pas de question", prompt.lower())

    def test_detached_cycle_does_not_stop_when_chatgpt_is_open(self) -> None:
        prompt = autonomous_runner._cycle_prompt(
            "example",
            Path("workspace/example"),
            1,
            [("Useful work", "PENDING", "Continue autonomously.")],
            [],
            (),
            False,
        )

        self.assertIn("démon systemd détaché", prompt)
        self.assertIn("Ne déduis pas une demande d'arrêt du fait que ChatGPT est ouvert", prompt)
        self.assertIn("n'appelle pas `stop_autonomous_daemon`", prompt)
        self.assertIn("ne lance pas un second orchestrateur visible", prompt)


class StatePrivacyTests(unittest.TestCase):
    def test_runner_secures_state_directory_and_regular_files(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            state = Path(temporary) / "state"
            state.mkdir(mode=0o755)
            log_file = state / "guuu.log"
            log_file.write_text("old log\n", encoding="utf-8")
            log_file.chmod(0o644)
            outside_file = Path(temporary) / "outside.txt"
            outside_file.write_text("keep mode\n", encoding="utf-8")
            outside_file.chmod(0o644)
            (state / "external-link").symlink_to(outside_file)

            with patch.object(autonomous_runner, "STATE_DIR", state):
                autonomous_runner._secure_state_files()

            self.assertEqual(stat.S_IMODE(state.stat().st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(log_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(outside_file.stat().st_mode), 0o644)


class TelemetryTests(unittest.TestCase):
    def test_jsonl_agent_events_are_normalized_without_recording_prompts(self) -> None:
        started = parse_jsonl_event(
            '{"type":"item.started","item":{"id":"call-1","type":"collab_tool_call",'
            '"tool":"spawn_agent","arguments":{"agent_type":"worker_db",'
            '"task":"private user text"}}}'
        )
        completed = parse_jsonl_event(
            '{"type":"item.completed","item":{"id":"call-1","type":"collab_tool_call",'
            '"tool":"spawn_agent","arguments":{"agent_type":"worker_db"}}}'
        )
        ordinary = parse_jsonl_event(
            '{"type":"item.completed","item":{"id":"msg-1","type":"agent_message",'
            '"text":"The worker_db name in ordinary assistant output is not an agent event."}}'
        )

        self.assertEqual(describe_agent_activity(started), {
            "agent_id": "call-1", "agent_name": "worker_db", "status": "RUNNING"
        })
        self.assertEqual(describe_agent_activity(completed)["status"], "DONE")
        self.assertIsNone(describe_agent_activity(ordinary))
        self.assertIsNone(parse_jsonl_event("not json"))

    def test_event_storage_keeps_counts_and_agent_state_not_raw_text(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            database = Path(temporary) / "activity.db"
            conn = sqlite3.connect(database)
            conn.execute(
                "CREATE TABLE daemon_cycles (run_id TEXT, cycle INTEGER, event_count INTEGER, "
                "input_tokens INTEGER, output_tokens INTEGER, PRIMARY KEY(run_id, cycle))"
            )
            conn.execute(
                "INSERT INTO daemon_cycles VALUES ('run', 1, 0, 0, 0)"
            )
            conn.execute(
                "CREATE TABLE agent_activity (project_name TEXT, run_id TEXT, cycle INTEGER, agent_id TEXT, "
                "agent_name TEXT, status TEXT, started_at TEXT, updated_at TEXT, finished_at TEXT, "
                "UNIQUE(run_id, cycle, agent_id))"
            )
            conn.commit()
            conn.close()

            event = {
                "type": "item.started",
                "item": {
                    "id": "call-1",
                    "type": "collab_tool_call",
                    "tool": "spawn_agent",
                    "arguments": {"agent_type": "worker_db", "task": "private user text"},
                },
                "usage": {"input_tokens": 12, "output_tokens": 4},
            }
            record_jsonl_event(
                str(database), project_name="example", run_id="run", cycle=1, event=event
            )
            conn = sqlite3.connect(database)
            cycle = conn.execute("SELECT event_count, input_tokens, output_tokens FROM daemon_cycles").fetchone()
            agent = conn.execute("SELECT agent_name, status FROM agent_activity").fetchone()
            conn.close()

        self.assertEqual(cycle, (1, 12, 4))
        self.assertEqual(agent, ("worker_db", "RUNNING"))
        self.assertNotIn("private user text", str(agent))

    def test_codex_jsonl_stream_records_events_and_caps_timeout(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "swarm.db"
            state = root / "state"
            state.mkdir()
            conn = sqlite3.connect(database)
            conn.execute(
                "CREATE TABLE daemon_cycles (run_id TEXT, project_name TEXT, cycle INTEGER, started_at TEXT, "
                "finished_at TEXT, status TEXT, exit_code INTEGER, duration_seconds REAL, input_tokens INTEGER "
                "DEFAULT 0, output_tokens INTEGER DEFAULT 0, event_count INTEGER DEFAULT 0, "
                "no_actionable_gaps INTEGER DEFAULT 0, PRIMARY KEY(run_id, cycle))"
            )
            conn.execute(
                "CREATE TABLE agent_activity (id INTEGER PRIMARY KEY, project_name TEXT, run_id TEXT, "
                "cycle INTEGER, agent_id TEXT, agent_name TEXT, status TEXT, started_at TEXT, updated_at TEXT, "
                "finished_at TEXT, UNIQUE(run_id, cycle, agent_id))"
            )
            conn.commit()
            conn.close()
            script = root / "fake_codex.py"
            script.write_text(
                "import json\n"
                "events = [\n"
                "{'type':'thread.started'},\n"
                "{'type':'item.started','item':{'id':'agent-1','type':'collab_tool_call','tool':'spawn_agent','arguments':{'agent_type':'worker_db'}}},\n"
                "{'type':'turn.completed','usage':{'input_tokens':11,'output_tokens':5}},\n"
                "{'type':'item.completed','item':{'id':'agent-1','type':'collab_tool_call','tool':'spawn_agent','arguments':{'agent_type':'worker_db'}}},\n"
                "{'type':'item.completed','item':{'type':'agent_message','text':'NO_ACTIONABLE_GAPS'}}]\n"
                "for event in events: print(json.dumps(event))\n",
                encoding="utf-8",
            )
            with (
                patch.object(autonomous_runner, "DB_PATH", database),
                patch.object(autonomous_runner, "BASE_DIR", root),
                patch.object(autonomous_runner, "STATE_DIR", state),
            ):
                result = autonomous_runner._stream_codex_cycle(
                    [sys.executable, str(script)],
                    project_name="example",
                    run_id="run-1",
                    cycle=1,
                    env={},
                    timeout=5,
                )
                conn = sqlite3.connect(database)
                cycle = conn.execute(
                    "SELECT status, event_count, input_tokens, output_tokens, no_actionable_gaps "
                    "FROM daemon_cycles WHERE cycle=1"
                ).fetchone()
                agent = conn.execute("SELECT agent_name, status FROM agent_activity").fetchone()
                conn.close()

        self.assertEqual(result[0:3], (0, True, False))
        self.assertEqual(cycle, ("DONE", 5, 11, 5, 1))
        self.assertEqual(agent, ("worker_db", "DONE"))

    def test_codex_cycle_timeout_terminates_the_child_process(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            database = root / "swarm.db"
            conn = sqlite3.connect(database)
            conn.execute(
                "CREATE TABLE daemon_cycles (run_id TEXT, project_name TEXT, cycle INTEGER, started_at TEXT, "
                "finished_at TEXT, status TEXT, exit_code INTEGER, duration_seconds REAL, input_tokens INTEGER "
                "DEFAULT 0, output_tokens INTEGER DEFAULT 0, event_count INTEGER DEFAULT 0, "
                "no_actionable_gaps INTEGER DEFAULT 0, PRIMARY KEY(run_id, cycle))"
            )
            conn.execute(
                "CREATE TABLE agent_activity (id INTEGER PRIMARY KEY, project_name TEXT, run_id TEXT, "
                "cycle INTEGER, agent_id TEXT, agent_name TEXT, status TEXT, started_at TEXT, updated_at TEXT, "
                "finished_at TEXT, UNIQUE(run_id, cycle, agent_id))"
            )
            conn.commit()
            conn.close()
            sleeper = root / "slow_codex.py"
            sleeper.write_text("import time\ntime.sleep(10)\n", encoding="utf-8")
            state = root / "state"
            state.mkdir()
            with (
                patch.object(autonomous_runner, "DB_PATH", database),
                patch.object(autonomous_runner, "BASE_DIR", root),
                patch.object(autonomous_runner, "STATE_DIR", state),
                patch.object(autonomous_runner, "STOP_EVENT", __import__('threading').Event()),
            ):
                result = autonomous_runner._stream_codex_cycle(
                    [sys.executable, str(sleeper)],
                    project_name="example",
                    run_id="run-2",
                    cycle=1,
                    env={},
                    timeout=0.1,
                )
                conn = sqlite3.connect(database)
                status = conn.execute("SELECT status FROM daemon_cycles WHERE cycle=1").fetchone()[0]
                conn.close()

        self.assertTrue(result[2])
        self.assertEqual(status, "INTERRUPTED")

    def test_chatgpt_activity_tool_reports_cycle_agents_and_git_counts(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            state = root / "state"
            state.mkdir()
            project = root / "workspace" / "example"
            (project / "docs").mkdir(parents=True)
            subprocess.run(["git", "init", "-b", "main"], cwd=project, check=True, capture_output=True)
            subprocess.run(["git", "config", "user.name", "Test"], cwd=project, check=True)
            subprocess.run(["git", "config", "user.email", "test@example.invalid"], cwd=project, check=True)
            (project / "README.md").write_text("# demo\n", encoding="utf-8")
            (project / "docs" / "guide.md").write_text("Guide\n", encoding="utf-8")
            subprocess.run(["git", "add", "README.md", "docs/guide.md"], cwd=project, check=True)
            subprocess.run(["git", "commit", "-m", "test fixture"], cwd=project, check=True, capture_output=True)
            database = state / "swarm.db"
            with (
                patch.object(swarm_mcp, "STATE_DIR", state),
                patch.object(swarm_mcp, "DB_PATH", database),
                patch.object(swarm_mcp, "WORKSPACE_DIR", root / "workspace"),
                patch.object(swarm_mcp, "WORKTREES_BASE_DIR", root / "workspace" / ".worktrees"),
            ):
                conn = swarm_mcp._get_db()
                conn.execute(
                    "INSERT INTO daemon_cycles (run_id, project_name, cycle, started_at, finished_at, status, "
                    "input_tokens, output_tokens, event_count) VALUES ('run', 'example', 1, 'start', 'end', 'DONE', 10, 4, 3)"
                )
                conn.execute(
                    "INSERT INTO agent_activity (project_name, run_id, cycle, agent_id, agent_name, status, "
                    "started_at, updated_at, finished_at) VALUES ('example', 'run', 1, 'id', 'worker_tests', 'DONE', 'start', 'end', 'end')"
                )
                conn.commit()
                conn.close()
                report = swarm_mcp.get_swarm_activity("example")

        self.assertIn("Cycles: 1; réussis: 1", report)
        self.assertIn("tokens d’entrée/sortie rapportés: 10/4", report)
        self.assertIn("worker_tests: DONE", report)
        self.assertIn("main: 2 fichiers, 1 dossier, 0 modifié(s)/non suivi(s)", report)


if __name__ == "__main__":
    unittest.main()
