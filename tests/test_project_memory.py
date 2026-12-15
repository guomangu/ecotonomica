import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from daemon.autonomous_runner import _cycle_prompt
from tools import git_worktree
from tools.project_memory import ensure_project_memory


class ProjectMemoryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.project = Path(self.temp.name) / "example"
        self.project.mkdir()
        self.git("init", "-q")

    def git(self, *args, check=True):
        return subprocess.run(
            ["git", *args], cwd=self.project, capture_output=True, text=True, check=check
        )

    def test_memory_is_local_private_and_preserved(self):
        memory = ensure_project_memory(self.project)
        self.assertEqual(0o600, os.stat(memory).st_mode & 0o777)
        self.assertEqual(0, self.git("check-ignore", "-q", "--", memory.name, check=False).returncode)
        memory.write_text("Décision conservée\n", encoding="utf-8")
        self.assertEqual(memory, ensure_project_memory(self.project))
        self.assertEqual("Décision conservée\n", memory.read_text(encoding="utf-8"))
        self.assertNotIn(memory.name, self.git("status", "--porcelain").stdout)

    def test_tracked_memory_is_never_untracked_or_overwritten(self):
        memory = self.project / "Mémoire.md"
        memory.write_text("Contenu suivi\n", encoding="utf-8")
        self.git("add", "--", memory.name)
        with self.assertRaises(RuntimeError):
            ensure_project_memory(self.project)
        self.assertEqual("Contenu suivi\n", memory.read_text(encoding="utf-8"))
        self.assertIn(memory.name, self.git("ls-files", "-z").stdout.split("\0"))

    def test_symlink_is_rejected(self):
        target = self.project / "other.md"
        target.write_text("Préservé", encoding="utf-8")
        (self.project / "Mémoire.md").symlink_to(target)
        with self.assertRaises(RuntimeError):
            ensure_project_memory(self.project)
        self.assertEqual("Préservé", target.read_text(encoding="utf-8"))

    def test_cycle_prompt_requires_context_and_integration(self):
        prompt = _cycle_prompt("example", self.project, 1, [], [], (), True)
        for expected in ("Mémoire.md", "CULTURE.md", "sources primaires", "intégration au projet existant"):
            self.assertIn(expected, prompt)

    def test_setup_creates_one_ignored_memory_for_all_worktrees(self):
        workspace = Path(self.temp.name) / "workspace"
        with patch.object(git_worktree, "WORKSPACE_DIR", workspace), patch.object(
            git_worktree, "WORKTREES_BASE_DIR", workspace / ".worktrees"
        ):
            project, workers = git_worktree.setup_project_worktrees("sample")
            self.assertTrue((project / "Mémoire.md").is_file())
            self.assertEqual(4, len(workers))
            self.assertTrue(all(not (path / "Mémoire.md").exists() for path in workers.values()))
            git_worktree.setup_project_worktrees("sample")
            status = subprocess.run(
                ["git", "status", "--porcelain"], cwd=project, capture_output=True, text=True, check=True
            )
            self.assertEqual("", status.stdout)


if __name__ == "__main__":
    unittest.main()
