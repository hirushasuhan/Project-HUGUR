"""Unit and regression tests for consolidated parallel git status reporting."""

from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

RESEARCH_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = RESEARCH_DIR.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
if str(RESEARCH_DIR) not in sys.path:
    sys.path.insert(0, str(RESEARCH_DIR))

from research import github_tools  # noqa: E402


def _git(cwd: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(cwd),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=True,
    )
    return (proc.stdout or "").strip()


def _init_repo(repo_dir: Path, branch: str = "main") -> None:
    repo_dir.mkdir(parents=True, exist_ok=True)
    _git(repo_dir, "init", "-b", branch)
    _git(repo_dir, "config", "user.name", "Test User")
    _git(repo_dir, "config", "user.email", "test@example.com")


class TestParsePorcelainV2Branch(unittest.TestCase):
    """Unit tests and negative controls for _parse_porcelain_v2_branch."""

    def test_clean_branch_with_ahead_behind(self) -> None:
        sample = "\n".join(
            [
                "# branch.oid 1234567890abcdef1234567890abcdef12345678",
                "# branch.head feature/fast-status",
                "# branch.upstream origin/feature/fast-status",
                "# branch.ab +4 -2",
            ]
        )
        self.assertEqual(
            github_tools._parse_porcelain_v2_branch(sample),
            ("feature/fast-status", 4, 2, 0),
        )

    def test_detached_head_and_dirty_entries(self) -> None:
        sample = "\n".join(
            [
                "# branch.oid 1234567890abcdef1234567890abcdef12345678",
                "# branch.head (detached)",
                "1 .M N... 100644 100644 100644 aaaaaaa bbbbbbb tracked.txt",
                "? untracked.txt",
                "? #hash-named-file.txt",
            ]
        )
        self.assertEqual(
            github_tools._parse_porcelain_v2_branch(sample),
            ("HEAD", 0, 0, 3),
        )

    def test_empty_and_malformed_branch_ab_negative_controls(self) -> None:
        self.assertEqual(
            github_tools._parse_porcelain_v2_branch(""),
            ("HEAD", 0, 0, 0),
        )
        malformed = "\n".join(
            [
                "# branch.head main",
                "# branch.ab +abc -xyz",
                "? dirty.txt",
            ]
        )
        self.assertEqual(
            github_tools._parse_porcelain_v2_branch(malformed),
            ("main", 0, 0, 1),
        )

        empty_head = "# branch.head   \n"
        self.assertEqual(
            github_tools._parse_porcelain_v2_branch(empty_head),
            ("HEAD", 0, 0, 0),
        )


class TestGetGitStatusReport(unittest.TestCase):
    """End-to-end and regression tests for get_git_status_report."""

    def test_non_git_directory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            non_git = Path(tmp) / "plain-dir"
            non_git.mkdir()
            report = github_tools.get_git_status_report(str(non_git))
            self.assertTrue(report["success"])
            self.assertEqual(report["kind"], "github")
            self.assertEqual(report["title"], "Git / GitHub Status")
            self.assertEqual(report["repo"], "plain-dir")
            self.assertEqual(report["branch"], "not-a-git-repo")
            self.assertEqual(report["dirty_count"], 0)
            self.assertEqual(report["branches"], [])
            self.assertIn("not currently a Git repository", report["markdown"])

    def test_unborn_branch_with_no_commits(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "unborn-repo"
            _init_repo(repo, branch="main")
            report = github_tools.get_git_status_report(str(repo))
            self.assertTrue(report["success"])
            self.assertEqual(report["repo"], "unborn-repo")
            self.assertEqual(report["branch"], "main")
            self.assertEqual(report["ahead"], 0)
            self.assertEqual(report["behind"], 0)
            self.assertEqual(report["dirty_count"], 0)
            self.assertEqual(report["branches"], [])
            self.assertEqual(report["recent_commits"], [])
            self.assertIn("`main` (Ahead `+0`, Behind `-0`)", report["markdown"])

    def test_clean_repo_and_ahead_behind_tracking(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            remote = base / "origin.git"
            remote.mkdir()
            _git(remote, "init", "--bare", "-b", "main")

            repo = base / "clean-repo"
            _init_repo(repo, branch="main")
            (repo / "README.md").write_text("hello\n", encoding="utf-8")
            _git(repo, "add", "README.md")
            _git(repo, "commit", "-m", "initial commit")
            _git(repo, "remote", "add", "origin", str(remote))
            _git(repo, "push", "-u", "origin", "main")

            # Clean state
            clean = github_tools.get_git_status_report(str(repo))
            self.assertTrue(clean["success"])
            self.assertEqual(clean["branch"], "main")
            self.assertEqual(clean["ahead"], 0)
            self.assertEqual(clean["behind"], 0)
            self.assertEqual(clean["dirty_count"], 0)
            self.assertEqual(clean["branches"], ["main"])
            self.assertEqual(len(clean["recent_commits"]), 1)
            self.assertIn("initial commit", clean["recent_commits"][0])

            # Create ahead=2, behind=1 divergence using a peer clone
            peer = base / "peer-repo"
            _git(base, "clone", str(remote), str(peer))
            _git(peer, "config", "user.name", "Peer User")
            _git(peer, "config", "user.email", "peer@example.com")
            (peer / "peer.txt").write_text("remote change\n", encoding="utf-8")
            _git(peer, "add", "peer.txt")
            _git(peer, "commit", "-m", "peer commit")
            _git(peer, "push", "origin", "main")

            (repo / "local1.txt").write_text("one\n", encoding="utf-8")
            _git(repo, "add", "local1.txt")
            _git(repo, "commit", "-m", "local commit 1")
            (repo / "local2.txt").write_text("two\n", encoding="utf-8")
            _git(repo, "add", "local2.txt")
            _git(repo, "commit", "-m", "local commit 2")
            _git(repo, "fetch", "origin")

            diverged = github_tools.get_git_status_report(str(repo))
            self.assertEqual(diverged["branch"], "main")
            self.assertEqual(diverged["ahead"], 2)
            self.assertEqual(diverged["behind"], 1)
            self.assertEqual(diverged["dirty_count"], 0)
            self.assertIn("Ahead `+2`, Behind `-1`", diverged["markdown"])

    def test_dirty_working_tree_without_upstream_and_subdirectory(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "dirty-repo"
            _init_repo(repo, branch="main")
            (repo / "tracked.txt").write_text("v1\n", encoding="utf-8")
            _git(repo, "add", "tracked.txt")
            _git(repo, "commit", "-m", "base")

            (repo / "tracked.txt").write_text("v2\n", encoding="utf-8")
            (repo / "untracked.txt").write_text("new\n", encoding="utf-8")
            subdir = repo / "nested" / "dir"
            subdir.mkdir(parents=True)

            report = github_tools.get_git_status_report(str(subdir))
            self.assertEqual(report["branch"], "main")
            self.assertEqual(report["ahead"], 0)
            self.assertEqual(report["behind"], 0)
            self.assertEqual(report["dirty_count"], 2)
            self.assertIn(str(repo.resolve()), report["markdown"])

    def test_detached_head(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            repo = Path(tmp) / "detached-repo"
            _init_repo(repo, branch="main")
            (repo / "a.txt").write_text("1\n", encoding="utf-8")
            _git(repo, "add", "a.txt")
            _git(repo, "commit", "-m", "first")
            sha = _git(repo, "rev-parse", "HEAD")
            _git(repo, "checkout", "--detach", sha)

            report = github_tools.get_git_status_report(str(repo))
            self.assertEqual(report["branch"], "HEAD")
            self.assertEqual(report["ahead"], 0)
            self.assertEqual(report["behind"], 0)
            self.assertEqual(report["dirty_count"], 0)

    def test_at_most_five_run_git_calls_and_parallel_execution(self) -> None:
        calls: list[list[str]] = []
        lock = threading.Lock()
        barrier = threading.Barrier(5, timeout=5.0)
        all_concurrent = threading.Event()

        def fake_run_git(argv: list[str], cwd: Path, timeout: float = 20.0):
            with lock:
                calls.append(list(argv))
            # All 5 calls must arrive at the barrier concurrently; sequential execution would time out.
            if barrier.wait() == 0:
                all_concurrent.set()
            if argv == ["rev-parse", "--show-toplevel"]:
                return True, str(cwd), ""
            if argv == ["status", "--porcelain=v2", "--branch"]:
                return (
                    True,
                    "# branch.head main\n# branch.ab +1 -0\n? dirty.py",
                    "",
                )
            if argv == ["branch", "--format=%(refname:short)"]:
                return True, "main\ndev", ""
            if argv == ["remote", "get-url", "origin"]:
                return True, "https://github.com/octocat/hello-world.git", ""
            if argv == ["log", "-n", "5", "--oneline"]:
                return True, "abc1234 initial", ""
            return False, "", "unexpected"

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(github_tools, "_run_git", side_effect=fake_run_git):
                report = github_tools.get_git_status_report(tmp)

        self.assertTrue(all_concurrent.is_set())
        self.assertLessEqual(len(calls), 5)
        self.assertEqual(len(calls), 5)
        self.assertEqual(report["repo"], "octocat/hello-world")
        self.assertEqual(report["repo_url"], "https://github.com/octocat/hello-world")
        self.assertEqual(report["branch"], "main")
        self.assertEqual(report["ahead"], 1)
        self.assertEqual(report["behind"], 0)
        self.assertEqual(report["dirty_count"], 1)
        self.assertEqual(report["branches"], ["main", "dev"])
        self.assertEqual(report["recent_commits"], ["abc1234 initial"])

    def test_fallbacks_when_status_or_branch_list_fails(self) -> None:
        def fake_run_git(argv: list[str], cwd: Path, timeout: float = 20.0):
            if argv == ["rev-parse", "--show-toplevel"]:
                return True, str(cwd), ""
            return False, "", "simulated error"

        with tempfile.TemporaryDirectory() as tmp:
            with patch.object(github_tools, "_run_git", side_effect=fake_run_git):
                report = github_tools.get_git_status_report(tmp)

        self.assertTrue(report["success"])
        self.assertEqual(report["branch"], "HEAD")
        self.assertEqual(report["ahead"], 0)
        self.assertEqual(report["behind"], 0)
        self.assertEqual(report["dirty_count"], 0)
        self.assertEqual(report["branches"], ["HEAD"])
        self.assertEqual(report["recent_commits"], [])


if __name__ == "__main__":
    unittest.main()
