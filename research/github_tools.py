"""Git & GitHub Automation + CI/PR Inspection for HUGUR AI (CLI & Desktop).

Supports:
- Local Git status, branches, commits, pull, push (`shell=False` fixed argv).
- GitHub REST API (`api.github.com`) via DPAPI-encrypted PAT (`credential_store`)
  or local Git Credential Manager fallback (`git credential fill`), strictly gated
  through `net_guard.validate_url` and `internet_service.is_internet_enabled()`.
- Creating repositories, creating/switching branches, pulling, pushing, listing
  PRs, creating PRs, and inspecting GitHub Actions CI workflow runs.
- Mutating operations always stage an HITL approval payload unless explicitly
  confirmed by the user.
"""

from __future__ import annotations

import concurrent.futures
import json
import os
import re
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ == "research":
    from research import credential_store, ingest, internet_service, net_guard
    from research.subprocess_win32 import no_window_kwargs
else:
    import credential_store
    import ingest
    import internet_service
    import net_guard
    from subprocess_win32 import no_window_kwargs

_SAFE_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SAFE_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,119}$")

_GITHUB_SECRET_KEY = "github_pat"


def _resolve_repo_dir(project_path: str = "") -> Path:
    if project_path and Path(project_path).is_dir():
        return Path(project_path).resolve()
    return Path.cwd().resolve()


def _run_git(
    argv: List[str], cwd: Path, timeout: float = 20.0
) -> Tuple[bool, str, str]:
    try:
        kwargs: Dict[str, Any] = {
            "cwd": str(cwd),
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "stdin": subprocess.DEVNULL,
            "timeout": timeout,
        }
        proc = subprocess.run(["git"] + argv, **no_window_kwargs(kwargs))
        return (
            proc.returncode == 0,
            (proc.stdout or "").strip(),
            (proc.stderr or "").strip(),
        )
    except Exception as exc:
        return False, "", str(exc)


def _github_auth_file() -> Path:
    cfg_dir = os.environ.get("PAI_CONFIG_DIR", "").strip()
    base = Path(cfg_dir) if cfg_dir else (Path.home() / ".pai")
    return base / "github_auth.json"


def save_github_token(token: str) -> Tuple[bool, str]:
    t = (token or "").strip()
    auth_file = _github_auth_file()
    if not t:
        try:
            auth_file.unlink(missing_ok=True)
        except OSError:
            pass
        return True, "GitHub Personal Access Token cleared."
    if len(t) < 12 or any(ch.isspace() for ch in t):
        return False, "Invalid GitHub Personal Access Token format."
    protected = credential_store.protect_secret(t)
    payload = json.dumps({"token": protected}, indent=2)
    credential_store.write_secret_file(auth_file, payload)
    return True, "GitHub Personal Access Token stored securely (encrypted)."


def _read_vault_github_token() -> str:
    auth_file = _github_auth_file()
    if not auth_file.is_file():
        return ""
    try:
        data = json.loads(auth_file.read_text(encoding="utf-8"))
        blob = str(data.get("token") or "").strip()
        return credential_store.unprotect_secret(blob).strip() if blob else ""
    except Exception:
        return ""


def get_github_token_status() -> Dict[str, Any]:
    tok = _read_vault_github_token()
    if not tok:
        # Check environment cleanly without leaking secret
        env_tok = (
            os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
        ).strip()
        if env_tok:
            return {
                "configured": True,
                "source": "env",
                "masked": f"{env_tok[:4]}...{env_tok[-4:]}",
            }
        return {"configured": False, "source": "none", "masked": ""}
    return {"configured": True, "source": "vault", "masked": f"{tok[:4]}...{tok[-4:]}"}


def _load_github_token() -> str:
    tok = _read_vault_github_token()
    if tok:
        return tok
    env_tok = (
        os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or ""
    ).strip()
    if env_tok:
        return env_tok
    # Optional read from Windows Git Credential Manager if user already signed in with Git
    try:
        kwargs: Dict[str, Any] = {
            "input": "protocol=https\nhost=github.com\n\n",
            "capture_output": True,
            "text": True,
            "encoding": "utf-8",
            "errors": "replace",
            "timeout": 4.0,
        }
        proc = subprocess.run(["git", "credential", "fill"], **no_window_kwargs(kwargs))
        if proc.returncode == 0 and proc.stdout:
            for line in proc.stdout.splitlines():
                if line.startswith("password="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def _parse_github_owner_repo(remote_url: str) -> Optional[Tuple[str, str]]:
    u = (remote_url or "").strip()
    m = re.search(
        r"github\.com[:/](?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$",
        u,
    )
    if not m:
        return None
    owner, repo = m.group("owner"), m.group("repo")
    if _SAFE_OWNER_RE.match(owner) and _SAFE_REPO_NAME_RE.match(repo):
        return owner, repo
    return None


def _github_api_request(
    endpoint: str,
    method: str = "GET",
    payload: Optional[Dict[str, Any]] = None,
    require_auth: bool = False,
) -> Tuple[bool, Any, str]:
    if not internet_service.is_internet_enabled():
        return (
            False,
            None,
            "Offline Air-Gap mode is active. Enable Internet access to reach GitHub API.",
        )

    url = f"https://api.github.com{endpoint if endpoint.startswith('/') else '/' + endpoint}"
    try:
        net_guard.validate_url(url, allow_private=False)
    except Exception as exc:
        return False, None, f"Blocked unsafe URL: {exc}"

    token = _load_github_token()
    if require_auth and not token:
        return (
            False,
            None,
            "GitHub authentication token not found. Configure a GitHub Personal Access Token in Cloud & Connections (or sign in via Git Credential Manager).",
        )

    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "HUGUR-Studio/1.5",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"

    body_bytes = json.dumps(payload).encode("utf-8") if payload is not None else None
    if body_bytes is not None:
        headers["Content-Type"] = "application/json"

    req = urllib.request.Request(
        url, data=body_bytes, headers=headers, method=method.upper()
    )
    try:
        opener = net_guard.build_safe_opener(allow_private=False)
        with opener.open(req, timeout=15) as resp:
            raw = resp.read(2 * 1024 * 1024).decode("utf-8", errors="replace")
            return True, (json.loads(raw) if raw else {}), ""
    except urllib.error.HTTPError as he:
        err_body = ""
        try:
            err_body = he.read(4096).decode("utf-8", errors="replace")
            err_json = json.loads(err_body)
            err_msg = err_json.get("message") or err_body
        except Exception:
            err_msg = err_body or str(he)
        return (
            False,
            None,
            f"GitHub API HTTP {he.code}: {ingest.defang_envelope_markers(str(err_msg))}",
        )
    except Exception as exc:
        return False, None, f"GitHub API request error: {exc}"


def _parse_porcelain_v2_branch(out: str) -> Tuple[str, int, int, int]:
    """Parse `git status --porcelain=v2 --branch` output into (branch, ahead, behind, dirty_count)."""
    branch = "HEAD"
    ahead = 0
    behind = 0
    dirty_count = 0
    for line in (out or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# "):
            if stripped.startswith("# branch.head "):
                head = stripped[len("# branch.head ") :].strip()
                branch = "HEAD" if (not head or head == "(detached)") else head
            elif stripped.startswith("# branch.ab "):
                parts = stripped.split()
                if len(parts) >= 4:
                    try:
                        ahead = max(0, int(parts[2]))
                        behind = abs(int(parts[3]))
                    except ValueError:
                        ahead, behind = 0, 0
        else:
            dirty_count += 1
    return branch, ahead, behind, dirty_count


def get_git_status_report(project_path: str = "") -> Dict[str, Any]:
    """Inspects local Git status, branch, upstream ahead/behind, branches, and remote."""
    cwd = _resolve_repo_dir(project_path)
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        f_top = pool.submit(_run_git, ["rev-parse", "--show-toplevel"], cwd)
        f_st = pool.submit(_run_git, ["status", "--porcelain=v2", "--branch"], cwd)
        f_br = pool.submit(_run_git, ["branch", "--format=%(refname:short)"], cwd)
        f_rem = pool.submit(_run_git, ["remote", "get-url", "origin"], cwd)
        f_log = pool.submit(_run_git, ["log", "-n", "5", "--oneline"], cwd)

        ok_top, top_out, _ = f_top.result()
        if not ok_top:
            return {
                "success": True,
                "kind": "github",
                "title": "Git / GitHub Status",
                "repo": cwd.name,
                "branch": "not-a-git-repo",
                "dirty_count": 0,
                "branches": [],
                "markdown": (
                    f"### Git Workspace Status\n\n"
                    f"- Directory `{cwd}` is not currently a Git repository.\n"
                    f"- Say `/github init` or `/github create repo <name>` to initialize and publish it."
                ),
            }

        ok_st, st_out, _ = f_st.result()
        ok_br, br_out, _ = f_br.result()
        ok_rem, rem_out, _ = f_rem.result()
        ok_log, log_out, _ = f_log.result()

    repo_root = Path(top_out)
    branch, ahead, behind, dirty_count = (
        _parse_porcelain_v2_branch(st_out) if ok_st else ("HEAD", 0, 0, 0)
    )

    branches = (
        [b.strip() for b in br_out.splitlines() if b.strip()] if ok_br else [branch]
    )

    origin_url = rem_out.strip() if ok_rem else ""
    parsed = _parse_github_owner_repo(origin_url)
    repo_slug = f"{parsed[0]}/{parsed[1]}" if parsed else repo_root.name
    repo_html = f"https://github.com/{parsed[0]}/{parsed[1]}" if parsed else ""

    commits = (
        [
            ingest.defang_envelope_markers(l.strip())
            for l in log_out.splitlines()  # noqa: E741
            if l.strip()
        ]
        if ok_log
        else []
    )

    md_lines = [
        f"### Git & GitHub Workspace Status (`{repo_slug}`)\n",
        f"- **Directory**: `{repo_root}`",
        f"- **Current Branch**: `{branch}` (Ahead `+{ahead}`, Behind `-{behind}`)",
        f"- **Working Tree**: `{dirty_count}` modified/untracked file(s)",
        f"- **Local Branches**: {', '.join(f'`{b}`' for b in branches[:12])}",
    ]
    if repo_html:
        md_lines.append(f"- **GitHub Remote**: {repo_html}")
    if commits:
        md_lines.append("\n**Recent Commits:**")
        for c in commits:
            md_lines.append(f"- `{c}`")

    return {
        "success": True,
        "kind": "github",
        "title": f"Git Status: {repo_slug}",
        "repo": repo_slug,
        "repo_url": repo_html,
        "branch": branch,
        "ahead": ahead,
        "behind": behind,
        "dirty_count": dirty_count,
        "branches": branches,
        "recent_commits": commits,
        "markdown": "\n".join(md_lines),
    }


def get_github_ci_report(
    project_path: str = "", owner: str = "", repo: str = ""
) -> Dict[str, Any]:
    """Fetches GitHub Actions workflow runs + local `.github/workflows` files."""
    cwd = _resolve_repo_dir(project_path)
    if not owner or not repo:
        ok_rem, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd)
        parsed = _parse_github_owner_repo(rem_out if ok_rem else "")
        if parsed:
            owner, repo = parsed

    local_workflows: List[str] = []
    wf_dir = cwd / ".github" / "workflows"
    if wf_dir.is_dir():
        local_workflows = sorted(p.name for p in wf_dir.glob("*.y*ml") if p.is_file())

    if not owner or not repo:
        return {
            "success": True,
            "kind": "github",
            "title": "GitHub Actions CI Workflows",
            "repo": cwd.name,
            "ci_runs": [],
            "markdown": (
                "### GitHub Actions CI Status\n\n"
                "- Could not find a GitHub `origin` remote in this workspace.\n"
                + (
                    f"- Local workflow definitions found: {', '.join(f'`{w}`' for w in local_workflows)}"
                    if local_workflows
                    else "- No `.github/workflows/*.yml` files present yet."
                )
            ),
        }

    ok, data, err = _github_api_request(
        f"/repos/{owner}/{repo}/actions/runs?per_page=8", require_auth=False
    )
    repo_slug = f"{owner}/{repo}"
    repo_html = f"https://github.com/{repo_slug}"
    if not ok:
        return {
            "success": False,
            "kind": "github",
            "repo": repo_slug,
            "repo_url": repo_html,
            "ci_runs": [],
            "error": err,
            "markdown": f"### GitHub Actions CI ({repo_slug})\n\n- Could not fetch live workflow runs: {err}",
        }

    runs_raw = data.get("workflow_runs") or []
    ci_runs = [
        {
            "id": r.get("id"),
            "run_number": r.get("run_number"),
            "name": ingest.defang_envelope_markers(str(r.get("name") or "Workflow")),
            "branch": ingest.defang_envelope_markers(str(r.get("head_branch") or "-")),
            "event": str(r.get("event") or "push"),
            "status": str(r.get("status") or ""),
            "conclusion": str(r.get("conclusion") or r.get("status") or "pending"),
            "html_url": str(r.get("html_url") or ""),
        }
        for r in runs_raw[:8]
    ]

    md = [f"### GitHub Actions CI Report (`{repo_slug}`)\n"]
    if not ci_runs:
        md.append("- No GitHub Actions workflow runs recorded yet.")
    else:
        md.append("| # | Workflow | Branch | Event | Conclusion |")
        md.append("|---|---|---|---|---|")
        for r in ci_runs:
            md.append(
                f"| #{r['run_number']} | {r['name']} | `{r['branch']}` | {r['event']} | **{r['conclusion'].upper()}** |"
            )

    return {
        "success": True,
        "kind": "github",
        "title": f"CI Runs: {repo_slug}",
        "repo": repo_slug,
        "repo_url": repo_html,
        "ci_runs": ci_runs,
        "local_workflows": local_workflows,
        "markdown": "\n".join(md),
    }


def get_github_prs_report(
    project_path: str = "", owner: str = "", repo: str = ""
) -> Dict[str, Any]:
    """Lists Pull Requests on GitHub remote cleanly."""
    cwd = _resolve_repo_dir(project_path)
    if not owner or not repo:
        ok_rem, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd)
        parsed = _parse_github_owner_repo(rem_out if ok_rem else "")
        if parsed:
            owner, repo = parsed
    if not owner or not repo:
        return {
            "success": False,
            "kind": "github",
            "prs": [],
            "markdown": "### GitHub Pull Requests\n\n- No GitHub `origin` remote detected in active directory.",
        }

    ok, data, err = _github_api_request(
        f"/repos/{owner}/{repo}/pulls?state=open&per_page=10", require_auth=False
    )
    repo_slug = f"{owner}/{repo}"
    if not ok:
        return {
            "success": False,
            "kind": "github",
            "repo": repo_slug,
            "prs": [],
            "markdown": f"### PRs ({repo_slug})\n\n- Error: {err}",
        }

    prs = [
        {
            "number": p.get("number"),
            "title": ingest.defang_envelope_markers(str(p.get("title") or "")),
            "state": str(p.get("state") or "open"),
            "head": str((p.get("head") or {}).get("ref") or ""),
            "base": str((p.get("base") or {}).get("ref") or ""),
            "user": str((p.get("user") or {}).get("login") or ""),
            "html_url": str(p.get("html_url") or ""),
        }
        for p in (data or [])[:10]
    ]
    md = [f"### Open Pull Requests (`{repo_slug}`)\n"]
    if not prs:
        md.append("- No open pull requests.")
    else:
        for pr in prs:
            md.append(
                f"- **#{pr['number']} {pr['title']}** (`{pr['head']}` -> `{pr['base']}`) by `{pr['user']}`"
            )
    return {
        "success": True,
        "kind": "github",
        "title": f"Pull Requests: {repo_slug}",
        "repo": repo_slug,
        "repo_url": f"https://github.com/{repo_slug}",
        "prs": prs,
        "markdown": "\n".join(md),
    }


def execute_github_mutation(action_spec: Dict[str, Any]) -> Dict[str, Any]:
    """Executes an explicitly approved Git / GitHub mutation cleanly."""
    op = str(action_spec.get("op") or "").lower()
    cwd = _resolve_repo_dir(str(action_spec.get("project_path") or ""))

    if op == "create_repo":
        repo_name = str(action_spec.get("repo_name") or cwd.name).strip()
        if not _SAFE_REPO_NAME_RE.match(repo_name):
            return {
                "success": False,
                "error": f"Invalid GitHub repository name: '{repo_name}'.",
            }
        is_private = bool(action_spec.get("private", True))
        desc = str(
            action_spec.get("description") or "Created with HUGUR Studio"
        ).strip()[:200]
        ok, data, err = _github_api_request(
            "/user/repos",
            method="POST",
            payload={
                "name": repo_name,
                "description": desc,
                "private": is_private,
                "auto_init": False,
            },
            require_auth=True,
        )
        if not ok:
            return {"success": False, "error": err, "summary": err}
        clone_url = str(data.get("clone_url") or "")
        html_url = str(data.get("html_url") or "")
        full_name = str(data.get("full_name") or repo_name)

        # Initialize local git repo and wire origin remote if directory exists
        ok_top, _, _ = _run_git(["rev-parse", "--show-toplevel"], cwd)
        if not ok_top:
            _run_git(["init"], cwd)
        ok_rem, _, _ = _run_git(["remote", "get-url", "origin"], cwd)
        if ok_rem:
            _run_git(["remote", "set-url", "origin", clone_url], cwd)
        else:
            _run_git(["remote", "add", "origin", clone_url], cwd)

        status_data = get_git_status_report(str(cwd))
        status_data.update(
            {
                "success": True,
                "repo": full_name,
                "repo_url": html_url,
                "summary": f"Created GitHub repository `{full_name}` and configured `origin`.",
                "markdown": f"### GitHub Repository Created\n\n- **Repository**: [{full_name}]({html_url})\n- **Visibility**: {'Private' if is_private else 'Public'}\n- **Local Remote**: `origin` -> `{clone_url}`",
            }
        )
        return status_data

    if op == "create_branch":
        branch = str(action_spec.get("branch_name") or "").strip()
        if not _SAFE_BRANCH_RE.match(branch) or branch.startswith("-"):
            return {"success": False, "error": f"Invalid branch name: '{branch}'."}
        ok, out, err = _run_git(["checkout", "-b", branch], cwd)
        if not ok:
            return {"success": False, "error": err or out, "summary": err or out}
        st = get_git_status_report(str(cwd))
        st["summary"] = f"Created and switched to branch `{branch}`."
        st["markdown"] = f"### Branch Created: `{branch}`\n\n" + st["markdown"]
        return st

    if op == "switch_branch":
        branch = str(action_spec.get("branch_name") or "").strip()
        if not _SAFE_BRANCH_RE.match(branch) or branch.startswith("-"):
            return {"success": False, "error": f"Invalid branch name: '{branch}'."}
        ok, out, err = _run_git(["checkout", branch], cwd)
        if not ok:
            return {"success": False, "error": err or out, "summary": err or out}
        st = get_git_status_report(str(cwd))
        st["summary"] = f"Switched to branch `{branch}`."
        return st

    if op == "pull":
        ok, out, err = _run_git(["pull"], cwd, timeout=45.0)
        if not ok:
            return {"success": False, "error": err or out, "summary": err or out}
        st = get_git_status_report(str(cwd))
        st["summary"] = f"Git pull completed: {out or 'Already up to date.'}"
        st["markdown"] = (
            f"### Git Pull Completed\n\n```text\n{out or err}\n```\n\n" + st["markdown"]
        )
        return st

    if op == "push":
        commit_msg = str(action_spec.get("commit_message") or "").strip()
        if commit_msg:
            _run_git(["add", "-A"], cwd)
            _run_git(["commit", "-m", commit_msg], cwd)
        ok_b, br_out, _ = _run_git(["branch", "--show-current"], cwd)
        branch = str(action_spec.get("branch_name") or br_out or "main").strip()
        if not _SAFE_BRANCH_RE.match(branch):
            return {"success": False, "error": f"Invalid branch: {branch}"}
        ok, out, err = _run_git(["push", "-u", "origin", branch], cwd, timeout=60.0)
        if not ok:
            return {"success": False, "error": err or out, "summary": err or out}
        st = get_git_status_report(str(cwd))
        st["summary"] = f"Pushed branch `{branch}` to `origin`."
        st["markdown"] = (
            f"### Git Push Succeeded (`{branch}`)\n\n```text\n{out or err or 'Pushed successfully.'}\n```"
        )
        return st

    if op == "create_pr":
        title = str(action_spec.get("title") or "Update from HUGUR Studio").strip()[
            :160
        ]
        base = str(action_spec.get("base") or "main").strip()
        ok_rem, rem_out, _ = _run_git(["remote", "get-url", "origin"], cwd)
        parsed = _parse_github_owner_repo(rem_out if ok_rem else "")
        if not parsed:
            return {"success": False, "error": "No GitHub origin remote configured."}
        ok_b, br_out, _ = _run_git(["branch", "--show-current"], cwd)
        head = str(action_spec.get("head") or br_out).strip()
        ok, data, err = _github_api_request(
            f"/repos/{parsed[0]}/{parsed[1]}/pulls",
            method="POST",
            payload={
                "title": title,
                "head": head,
                "base": base,
                "body": str(action_spec.get("body") or ""),
            },
            require_auth=True,
        )
        if not ok:
            return {"success": False, "error": err, "summary": err}
        pr_url = str(data.get("html_url") or "")
        return {
            "success": True,
            "kind": "github",
            "repo": f"{parsed[0]}/{parsed[1]}",
            "repo_url": pr_url,
            "branch": head,
            "summary": f"Pull Request #{data.get('number')} created: {pr_url}",
            "markdown": f"### Pull Request #{data.get('number')} Created\n\n- **Title**: {title}\n- **Branch**: `{head}` -> `{base}`\n- **URL**: [{pr_url}]({pr_url})",
        }

    return {"success": False, "error": f"Unsupported GitHub operation: {op}"}


_STOPWORDS = {
    "ekak",
    "hadanna",
    "create",
    "new",
    "aluth",
    "github",
    "git",
    "repo",
    "repository",
    "branch",
    "please",
    "named",
    "called",
    "kiyala",
    "public",
    "private",
    "a",
    "an",
    "the",
    "make",
    "setup",
    "to",
    "for",
    "with",
    "eka",
    "karanna",
}


def _extract_target_token(
    raw: str, keyword_pat: str, allowed_slash: bool = False
) -> str:
    char_cls = r"A-Za-z0-9._/\-" if allowed_slash else r"A-Za-z0-9._-"
    m_fwd = re.search(
        rf"(?:{keyword_pat})\s+(?:ekak\s+)?(?:(?:hadanna|create|named|called|karanna)\s+)*([{char_cls}]{{2,80}})",
        raw,
        re.IGNORECASE,
    )
    if m_fwd:
        cand = m_fwd.group(1).strip("\"'`.,;:")
        if cand.lower() not in _STOPWORDS:
            return cand
    m_rev = re.search(
        rf"([{char_cls}]{{2,80}})\s+(?:kiyala\s+)?(?:aluth\s+)?(?:github\s+)?(?:{keyword_pat})",
        raw,
        re.IGNORECASE,
    )
    if m_rev:
        cand = m_rev.group(1).strip("\"'`.,;:")
        if cand.lower() not in _STOPWORDS:
            return cand
    return ""


def detect_github_intent(prompt: str) -> Optional[Dict[str, Any]]:
    """Detects Git / GitHub workflows & slash commands (English + Singlish)."""
    raw = (prompt or "").strip()
    if not raw:
        return None
    low = raw.lower()

    # Guard against programming explanations ("how does git rebase work?")
    if any(
        low.startswith(q) for q in ("what is ", "explain ", "how does ", "why does ")
    ) and not low.startswith("/"):
        return None

    # 1. Explicit slash commands
    if low in ("/git", "/github", "/git status", "/github status") or low.startswith(
        ("/github status", "/git status")
    ):
        return {"op": "status", "read_only": True}
    if low in ("/ci", "/github ci") or low.startswith(("/ci ", "/github ci ")):
        return {"op": "ci", "read_only": True}
    if low in ("/pr", "/prs", "/github pr", "/github prs") or low.startswith(
        ("/pr list", "/github pr list")
    ):
        return {"op": "prs", "read_only": True}
    if low.startswith(("/github create repo ", "/github new repo ")):
        rest = raw.split(None, 3)[-1].strip()
        is_pub = "--public" in low or "public" in low.split()
        rname = (
            re.sub(r"\s*--?(?:public|private)\b", "", rest, flags=re.IGNORECASE)
            .strip()
            .split()[0]
        )
        return {
            "op": "create_repo",
            "repo_name": rname,
            "private": not is_pub,
            "read_only": False,
        }
    if low.startswith(("/branch ", "/github branch ", "/git branch ")):
        bname = raw.split(None, 2)[-1].strip().split()[0]
        if bname.lower() in ("list", "-a", ""):
            return {"op": "status", "read_only": True}
        return {"op": "create_branch", "branch_name": bname, "read_only": False}
    if low.startswith(("/push", "/github push", "/git push")):
        msg = ""
        m = re.search(r'-m\s+["\']([^"\']+)["\']', raw)
        if m:
            msg = m.group(1)
        return {"op": "push", "commit_message": msg, "read_only": False}
    if low.startswith(("/pull", "/github pull", "/git pull")):
        return {"op": "pull", "read_only": False}

    # 2. Natural language (Singlish + English)
    has_git = any(
        w in low
        for w in (
            "github",
            "git ",
            "branch",
            "repo",
            "repository",
            "ci ",
            "ci/",
            "actions",
            "pull request",
        )
    )
    if not has_git:
        return None

    if ("ci " in low or "github actions" in low or "workflow" in low) and any(
        v in low
        for v in ("balanna", "check", "show", "status", "list", "view", "report")
    ):
        return {"op": "ci", "read_only": True}

    if ("pull request" in low or "prs" in low) and any(
        v in low for v in ("balanna", "check", "show", "list")
    ):
        return {"op": "prs", "read_only": True}

    if ("repo" in low or "repository" in low) and any(
        v in low for v in ("create", "new", "hadanna", "make", "setup")
    ):
        rname = _extract_target_token(raw, r"repo(?:sitory)?", allowed_slash=False)
        is_pub = "public" in low
        return {
            "op": "create_repo",
            "repo_name": rname,
            "private": not is_pub,
            "read_only": False,
        }

    if "branch" in low and any(
        v in low for v in ("create", "new", "aluth", "hadanna", "make", "checkout")
    ):
        bname = _extract_target_token(raw, r"branch", allowed_slash=True)
        if bname:
            return {"op": "create_branch", "branch_name": bname, "read_only": False}

    if any(
        p in low for p in ("git push", "github push", "push karanna", "push to github")
    ):
        return {"op": "push", "read_only": False}

    if any(
        p in low
        for p in ("git pull", "github pull", "pull karanna", "pull from github")
    ):
        return {"op": "pull", "read_only": False}

    if any(
        p in low
        for p in (
            "git status",
            "github status",
            "git wisthara",
            "branch balanna",
            "check git",
        )
    ):
        return {"op": "status", "read_only": True}

    if (
        low.startswith(("/deps", "/dependency", "/dependencies"))
        or "dependency doctor" in low
        or "audit dependencies" in low
    ):
        return {"op": "deps", "read_only": True}
    if low.startswith(("/release-radar", "/radar")) or "release radar" in low:
        return {"op": "release_radar", "read_only": True}
    if low.startswith(("/scope", "/diff scope")) or "scope creep" in low:
        return {
            "op": "scope_creep",
            "intent": raw.split(None, 1)[-1] if " " in raw else "",
            "read_only": True,
        }
    if low.startswith(("/archaeology", "/blame-story", "/why-code")):
        target = raw.split(None, 1)[-1].strip() if " " in raw else ""
        return {"op": "archaeology", "file_path": target, "read_only": True}

    return None


_STDLIB_SHADOW_NAMES = frozenset(
    {
        "os",
        "sys",
        "json",
        "re",
        "math",
        "time",
        "datetime",
        "pathlib",
        "typing",
        "asyncio",
        "subprocess",
        "socket",
        "threading",
        "collections",
        "itertools",
        "functools",
        "hashlib",
        "hmac",
        "base64",
        "urllib",
        "http",
        "logging",
        "unittest",
        "csv",
        "sqlite3",
        "shutil",
        "tempfile",
        "glob",
        "io",
    }
)

_ABANDONED_BACKPORTS = frozenset(
    {
        "enum34",
        "futures",
        "mock",
        "typing",
        "pathlib",
        "pathlib2",
        "ipaddress",
        "configparser",
        "backports.functools-lru-cache",
        "unittest2",
        "nose",
    }
)


def get_git_file_archaeology(
    file_path: str, project_path: Optional[str] = None, limit: int = 12
) -> Dict[str, Any]:
    """Commit Archaeologist (offline local git history): traces origin, edits & co-changed files."""
    cwd = _resolve_repo_dir(project_path or "")
    clean_fp = (file_path or "").strip().strip("\"'`")
    if not clean_fp:
        ok_top, out_top, _ = _run_git(
            ["log", "-n", str(min(10, limit)), "--oneline"], cwd
        )
        if not ok_top:
            return {
                "success": False,
                "error": "Not a Git repository or no commits found.",
            }
        return {
            "success": True,
            "kind": "github",
            "title": "Git Recent Commit History",
            "markdown": "### Commit Archaeologist (Recent Commits)\n\n```text\n"
            + out_top
            + "\n```\n\nProvide a file path (`/archaeology path/to/file.py`) to inspect its introducing commit and companion files.",
        }
    if ".." in Path(clean_fp).parts or Path(clean_fp).is_absolute():
        return {
            "success": False,
            "error": "Invalid relative workspace path for archaeology inspection.",
        }

    ok, out, err = _run_git(
        [
            "log",
            "--follow",
            f"-n{limit}",
            "--stat",
            "--format=%h|%an|%ad|%s",
            "--date=short",
            "--",
            clean_fp,
        ],
        cwd,
    )
    if not ok or not out:
        return {
            "success": False,
            "error": err or f"No git history found for '{clean_fp}'.",
        }

    commits: List[Dict[str, str]] = []
    companion_counts: Dict[str, int] = {}
    for line in out.splitlines():
        if "|" in line and line.count("|") >= 3:
            parts = line.split("|", 3)
            if len(parts[0].strip()) >= 6 and " " not in parts[0].strip():
                commits.append(
                    {
                        "hash": parts[0].strip(),
                        "author": parts[1].strip(),
                        "date": parts[2].strip(),
                        "subject": parts[3].strip(),
                    }
                )
                continue
        m_stat = re.match(r"^\s+([^|\s]+)\s+\|\s+", line)
        if m_stat:
            comp = m_stat.group(1).strip()
            if comp and comp != clean_fp:
                companion_counts[comp] = companion_counts.get(comp, 0) + 1

    companions = sorted(companion_counts.items(), key=lambda kv: -kv[1])[:6]
    md = [f"### Commit Archaeology: `{clean_fp}`\n"]
    if commits:
        origin = commits[-1]
        latest = commits[0]
        md.append(
            f"- **Oldest Tracked Origin (in last {limit})**: `{origin['hash']}` ({origin['date']}) by **{origin['author']}** — _{origin['subject']}_"
        )
        md.append(
            f"- **Latest Change**: `{latest['hash']}` ({latest['date']}) — _{latest['subject']}_\n"
        )
        md.append("| Commit | Date | Author | Intent Message |")
        md.append("|---|---|---|---|")
        for c in commits[:10]:
            md.append(
                f"| `{c['hash']}` | {c['date']} | {c['author']} | {c['subject'].replace('|', '/')} |"
            )
    if companions:
        md.append("\n#### Co-Changed Companion Files")
        for comp, cnt in companions:
            md.append(f"- `{comp}` ({cnt} co-edits)")
    return {
        "success": True,
        "kind": "github",
        "title": f"Archaeology: {clean_fp}",
        "commits": commits,
        "markdown": "\n".join(md),
    }


def analyze_diff_scope_creep(
    project_path: Optional[str] = None, stated_intent: str = ""
) -> Dict[str, Any]:
    """Scope Creep Detector (offline): inspects git diff against intent and classifies changes."""
    cwd = _resolve_repo_dir(project_path or "")
    ok_st, out_st, err_st = _run_git(["status", "--short"], cwd)
    if not ok_st:
        return {"success": False, "error": err_st or "Not a Git workspace."}
    ok_df, out_df, _ = _run_git(["diff", "--numstat"], cwd)
    changed_files: List[Dict[str, Any]] = []
    categories = {"code": 0, "tests": 0, "deps": 0, "config_ci": 0, "docs": 0}
    for line in out_df.splitlines():
        parts = line.split("\t")
        if len(parts) < 3:
            continue
        adds = int(parts[0]) if parts[0].isdigit() else 0
        dels = int(parts[1]) if parts[1].isdigit() else 0
        fp = parts[2].strip()
        low_fp = fp.lower()
        if any(
            x in low_fp
            for x in (
                "requirements",
                "package.json",
                "cargo.toml",
                "pyproject.toml",
                "lock",
            )
        ):
            cat = "deps"
        elif low_fp.startswith(".github/") or any(
            x in low_fp for x in ("tauri.conf", ".yml", ".yaml", "config")
        ):
            cat = "config_ci"
        elif "test" in low_fp:
            cat = "tests"
        elif low_fp.endswith((".md", ".txt")):
            cat = "docs"
        else:
            cat = "code"
        categories[cat] += 1
        changed_files.append(
            {"file": fp, "added": adds, "deleted": dels, "category": cat}
        )

    signals: List[str] = []
    if len(changed_files) > 10:
        signals.append(
            f"Broad diff footprint ({len(changed_files)} modified tracked files)"
        )
    if categories["deps"] > 0 and categories["code"] > 0:
        signals.append("Dependency manifest edited alongside feature code")
    if categories["config_ci"] > 0 and categories["code"] > 0:
        signals.append("CI/configuration edited alongside application code")
    large = [c["file"] for c in changed_files if (c["added"] + c["deleted"]) > 300]
    if large:
        signals.append("Oversized hunks (>300 changed lines): " + ", ".join(large[:4]))

    md = ["### Scope Creep Diff Audit\n"]
    if stated_intent:
        md.append(f"- **Stated Intent**: _{stated_intent[:160]}_")
    md.append(
        f"- **Tracked Modified Files**: {len(changed_files)} (Code: {categories['code']}, Tests: {categories['tests']}, Deps: {categories['deps']}, Config/CI: {categories['config_ci']}, Docs: {categories['docs']})"
    )
    if signals:
        md.append("\n#### Scope Warnings")
        for s in signals:
            md.append(f"- {s}")
    else:
        md.append("\n- Diff scope looks focused across tracked files.")
    return {
        "success": True,
        "kind": "github",
        "title": "Scope Creep Audit",
        "dirty_count": len(out_st.splitlines()),
        "changed_files": changed_files,
        "signals": signals,
        "markdown": "\n".join(md),
    }


def audit_dependency_manifest(project_path: Optional[str] = None) -> Dict[str, Any]:
    """Dependency Doctor (offline): audits requirements.txt, pyproject.toml & package.json for footguns."""
    root = _resolve_repo_dir(project_path or "")
    findings: List[Dict[str, str]] = []
    scanned: List[str] = []

    req_file = root / "requirements.txt"
    if req_file.is_file():
        scanned.append("requirements.txt")
        seen_pkgs: set[str] = set()
        for ln_no, raw_ln in enumerate(
            req_file.read_text(encoding="utf-8", errors="replace").splitlines(), 1
        ):
            clean = raw_ln.split("#", 1)[0].strip()
            if not clean or clean.startswith("-"):
                continue
            m = re.match(r"^([A-Za-z0-9._-]+)(.*)$", clean)
            if not m:
                continue
            pkg = m.group(1).lower().replace("_", "-")
            spec = m.group(2).strip()
            if pkg in _STDLIB_SHADOW_NAMES:
                findings.append(
                    {
                        "file": "requirements.txt",
                        "pkg": pkg,
                        "severity": "HIGH",
                        "issue": f"Line {ln_no}: Shadows Python stdlib module `{pkg}`.",
                    }
                )
            if pkg in _ABANDONED_BACKPORTS:
                findings.append(
                    {
                        "file": "requirements.txt",
                        "pkg": pkg,
                        "severity": "MEDIUM",
                        "issue": f"Line {ln_no}: Obsolete/backport package `{pkg}` on Python 3.12+.",
                    }
                )
            if not spec:
                findings.append(
                    {
                        "file": "requirements.txt",
                        "pkg": pkg,
                        "severity": "LOW",
                        "issue": f"Line {ln_no}: Unpinned dependency `{pkg}` (consider `==` or `>=,<`).",
                    }
                )
            if pkg in seen_pkgs:
                findings.append(
                    {
                        "file": "requirements.txt",
                        "pkg": pkg,
                        "severity": "MEDIUM",
                        "issue": f"Line {ln_no}: Duplicate dependency entry `{pkg}`.",
                    }
                )
            seen_pkgs.add(pkg)

    pkg_json = root / "package.json"
    if pkg_json.is_file():
        scanned.append("package.json")
        try:
            pdata = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
            deps = pdata.get("dependencies") or {}
            dev_deps = pdata.get("devDependencies") or {}
            overlap = sorted(set(deps.keys()) & set(dev_deps.keys()))
            for o in overlap:
                findings.append(
                    {
                        "file": "package.json",
                        "pkg": o,
                        "severity": "LOW",
                        "issue": "Listed in both `dependencies` and `devDependencies`.",
                    }
                )
            for d_map_name, d_map in (
                ("dependencies", deps),
                ("devDependencies", dev_deps),
            ):
                for k, v in d_map.items():
                    if str(v).strip() in ("*", "latest", ""):
                        findings.append(
                            {
                                "file": "package.json",
                                "pkg": str(k),
                                "severity": "MEDIUM",
                                "issue": f"Wildcard/unpinned version `{v}` in `{d_map_name}`.",
                            }
                        )
        except Exception as exc:
            findings.append(
                {
                    "file": "package.json",
                    "pkg": "-",
                    "severity": "HIGH",
                    "issue": f"Invalid JSON: {exc}",
                }
            )

    md = ["### Dependency Doctor Audit (Offline)\n"]
    md.append(f"- **Workspace**: `{root}`")
    md.append(
        f"- **Manifests Scanned**: {', '.join(f'`{s}`' for s in scanned) if scanned else 'None found (`requirements.txt`, `package.json`)'}"
    )
    if findings:
        md.append(f"\nFound **{len(findings)}** issue(s):\n")
        md.append("| Severity | Manifest | Package | Finding |")
        md.append("|---|---|---|---|")
        for f in findings[:25]:
            md.append(
                f"| **{f['severity']}** | `{f['file']}` | `{f['pkg']}` | {f['issue']} |"
            )
    elif scanned:
        md.append(
            "\n- No stdlib-shadowing, obsolete backports, duplicate pins, or wildcard footguns detected."
        )
    return {
        "success": True,
        "kind": "github",
        "title": "Dependency Doctor Report",
        "scanned": scanned,
        "findings": findings,
        "markdown": "\n".join(md),
    }


def get_release_radar_report(
    project_path: Optional[str] = None, max_repos: int = 4
) -> Dict[str, Any]:
    """Release Radar (Air-Gap Gated): scans local manifest + GitHub releases for breaking/security signals."""
    offline_dep = audit_dependency_manifest(project_path)
    if not internet_service.is_internet_enabled():
        offline_dep["markdown"] += (
            "\n\n*(Offline Air-Gap Mode: remote GitHub release scan skipped; showing local manifest audit only.)*"
        )
        return offline_dep
    cwd = _resolve_repo_dir(project_path or "")
    ok_u, rem_u, _ = _run_git(["config", "--get", "remote.origin.url"], cwd)
    owner_repo = _parse_github_owner_repo(rem_u.strip()) if ok_u else None
    if not owner_repo:
        return offline_dep
    ok_r, rel_data, _ = _github_api_request(
        f"/repos/{owner_repo[0]}/{owner_repo[1]}/releases?per_page={max_repos}",
        method="GET",
        require_auth=False,
    )
    lines = [
        offline_dep["markdown"],
        f"\n#### Recent GitHub Releases (`{owner_repo[0]}/{owner_repo[1]}`)",
    ]
    if ok_r and isinstance(rel_data, list) and rel_data:
        lines.append("| Tag | Title | Channel | Published |")
        lines.append("|---|---|---|---|")
        for rel in rel_data[:max_repos]:
            tag = str(rel.get("tag_name") or "")
            name = str(rel.get("name") or tag).replace("|", "/")
            ch = "Pre-release" if rel.get("prerelease") else "Stable"
            pub = str(rel.get("published_at") or "")[:10]
            lines.append(f"| `{tag}` | {name} | {ch} | {pub} |")
    else:
        lines.append("- No published GitHub releases returned or network unavailable.")
    offline_dep["markdown"] = "\n".join(lines)
    return offline_dep
