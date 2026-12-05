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

import json
import os
import re
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

if __package__ == "research":
    from research import credential_store, ingest, internet_service, net_guard
else:
    import credential_store
    import ingest
    import internet_service
    import net_guard

_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)

_SAFE_REPO_NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
_SAFE_OWNER_RE = re.compile(r"^[A-Za-z0-9](?:[A-Za-z0-9]|-(?=[A-Za-z0-9])){0,38}$")
_SAFE_BRANCH_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._/\-]{0,119}$")

_GITHUB_SECRET_KEY = "github_pat"


def _resolve_repo_dir(project_path: str = "") -> Path:
    if project_path and Path(project_path).is_dir():
        return Path(project_path).resolve()
    return Path.cwd().resolve()


def _run_git(argv: List[str], cwd: Path, timeout: float = 20.0) -> Tuple[bool, str, str]:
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
        if sys.platform == "win32":
            kwargs["creationflags"] = _NO_WINDOW
        proc = subprocess.run(["git"] + argv, **kwargs)
        return proc.returncode == 0, (proc.stdout or "").strip(), (proc.stderr or "").strip()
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
        env_tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
        if env_tok:
            return {"configured": True, "source": "env", "masked": f"{env_tok[:4]}...{env_tok[-4:]}"}
        return {"configured": False, "source": "none", "masked": ""}
    return {"configured": True, "source": "vault", "masked": f"{tok[:4]}...{tok[-4:]}"}


def _load_github_token() -> str:
    tok = _read_vault_github_token()
    if tok:
        return tok
    env_tok = (os.environ.get("GITHUB_TOKEN") or os.environ.get("GH_TOKEN") or "").strip()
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
        if sys.platform == "win32":
            kwargs["creationflags"] = _NO_WINDOW
        proc = subprocess.run(["git", "credential", "fill"], **kwargs)
        if proc.returncode == 0 and proc.stdout:
            for line in proc.stdout.splitlines():
                if line.startswith("password="):
                    return line.split("=", 1)[1].strip()
    except Exception:
        pass
    return ""


def _parse_github_owner_repo(remote_url: str) -> Optional[Tuple[str, str]]:
    u = (remote_url or "").strip()
    m = re.search(r"github\.com[:/](?P<owner>[A-Za-z0-9_.-]+)/(?P<repo>[A-Za-z0-9_.-]+?)(?:\.git)?/?$", u)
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
        return False, None, "Offline Air-Gap mode is active. Enable Internet access to reach GitHub API."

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

    req = urllib.request.Request(url, data=body_bytes, headers=headers, method=method.upper())
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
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
        return False, None, f"GitHub API HTTP {he.code}: {ingest.defang_envelope_markers(str(err_msg))}"
    except Exception as exc:
        return False, None, f"GitHub API request error: {exc}"


def get_git_status_report(project_path: str = "") -> Dict[str, Any]:
    """Inspects local Git status, branch, upstream ahead/behind, branches, and remote."""
    cwd = _resolve_repo_dir(project_path)
    ok_top, top_out, _ = _run_git(["rev-parse", "--show-toplevel"], cwd)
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

    repo_root = Path(top_out)
    ok_b, branch_out, _ = _run_git(["branch", "--show-current"], repo_root)
    branch = branch_out.strip() or "HEAD"

    ok_st, st_out, _ = _run_git(["status", "--porcelain"], repo_root)
    dirty_lines = [l for l in st_out.splitlines() if l.strip()] if ok_st else []

    ok_br, br_out, _ = _run_git(["branch", "--format=%(refname:short)"], repo_root)
    branches = [b.strip() for b in br_out.splitlines() if b.strip()] if ok_br else [branch]

    ok_rem, rem_out, _ = _run_git(["remote", "get-url", "origin"], repo_root)
    origin_url = rem_out.strip() if ok_rem else ""
    parsed = _parse_github_owner_repo(origin_url)
    repo_slug = f"{parsed[0]}/{parsed[1]}" if parsed else repo_root.name
    repo_html = f"https://github.com/{parsed[0]}/{parsed[1]}" if parsed else ""

    ahead, behind = 0, 0
    ok_ab, ab_out, _ = _run_git(["rev-list", "--left-right", "--count", "HEAD...@{upstream}"], repo_root)
    if ok_ab and "\t" in ab_out:
        parts = ab_out.split("\t")
        if len(parts) == 2:
            ahead, behind = int(parts[0] or 0), int(parts[1] or 0)

    ok_log, log_out, _ = _run_git(["log", "-n", "5", "--oneline"], repo_root)
    commits = [ingest.defang_envelope_markers(l.strip()) for l in log_out.splitlines() if l.strip()] if ok_log else []

    md_lines = [
        f"### Git & GitHub Workspace Status (`{repo_slug}`)\n",
        f"- **Directory**: `{repo_root}`",
        f"- **Current Branch**: `{branch}` (Ahead `+{ahead}`, Behind `-{behind}`)",
        f"- **Working Tree**: `{len(dirty_lines)}` modified/untracked file(s)",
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
        "dirty_count": len(dirty_lines),
        "branches": branches,
        "recent_commits": commits,
        "markdown": "\n".join(md_lines),
    }


def get_github_ci_report(project_path: str = "", owner: str = "", repo: str = "") -> Dict[str, Any]:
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

    ok, data, err = _github_api_request(f"/repos/{owner}/{repo}/actions/runs?per_page=8", require_auth=False)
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


def get_github_prs_report(project_path: str = "", owner: str = "", repo: str = "") -> Dict[str, Any]:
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

    ok, data, err = _github_api_request(f"/repos/{owner}/{repo}/pulls?state=open&per_page=10", require_auth=False)
    repo_slug = f"{owner}/{repo}"
    if not ok:
        return {"success": False, "kind": "github", "repo": repo_slug, "prs": [], "markdown": f"### PRs ({repo_slug})\n\n- Error: {err}"}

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
            md.append(f"- **#{pr['number']} {pr['title']}** (`{pr['head']}` -> `{pr['base']}`) by `{pr['user']}`")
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
            return {"success": False, "error": f"Invalid GitHub repository name: '{repo_name}'."}
        is_private = bool(action_spec.get("private", True))
        desc = str(action_spec.get("description") or "Created with HUGUR Studio").strip()[:200]
        ok, data, err = _github_api_request(
            "/user/repos",
            method="POST",
            payload={"name": repo_name, "description": desc, "private": is_private, "auto_init": False},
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
        status_data.update({
            "success": True,
            "repo": full_name,
            "repo_url": html_url,
            "summary": f"Created GitHub repository `{full_name}` and configured `origin`.",
            "markdown": f"### GitHub Repository Created\n\n- **Repository**: [{full_name}]({html_url})\n- **Visibility**: {'Private' if is_private else 'Public'}\n- **Local Remote**: `origin` -> `{clone_url}`",
        })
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
        st["markdown"] = f"### Git Pull Completed\n\n```text\n{out or err}\n```\n\n" + st["markdown"]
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
        st["markdown"] = f"### Git Push Succeeded (`{branch}`)\n\n```text\n{out or err or 'Pushed successfully.'}\n```"
        return st

    if op == "create_pr":
        title = str(action_spec.get("title") or "Update from HUGUR Studio").strip()[:160]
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
            payload={"title": title, "head": head, "base": base, "body": str(action_spec.get("body") or "")},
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
    "ekak", "hadanna", "create", "new", "aluth", "github", "git", "repo", "repository",
    "branch", "please", "named", "called", "kiyala", "public", "private", "a", "an",
    "the", "make", "setup", "to", "for", "with", "eka", "karanna",
}


def _extract_target_token(raw: str, keyword_pat: str, allowed_slash: bool = False) -> str:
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
    if any(low.startswith(q) for q in ("what is ", "explain ", "how does ", "why does ")) and not low.startswith("/"):
        return None

    # 1. Explicit slash commands
    if low in ("/git", "/github", "/git status", "/github status") or low.startswith(("/github status", "/git status")):
        return {"op": "status", "read_only": True}
    if low in ("/ci", "/github ci") or low.startswith(("/ci ", "/github ci ")):
        return {"op": "ci", "read_only": True}
    if low in ("/pr", "/prs", "/github pr", "/github prs") or low.startswith(("/pr list", "/github pr list")):
        return {"op": "prs", "read_only": True}
    if low.startswith(("/github create repo ", "/github new repo ")):
        rest = raw.split(None, 3)[-1].strip()
        is_pub = "--public" in low or "public" in low.split()
        rname = re.sub(r"\s*--?(?:public|private)\b", "", rest, flags=re.IGNORECASE).strip().split()[0]
        return {"op": "create_repo", "repo_name": rname, "private": not is_pub, "read_only": False}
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
    has_git = any(w in low for w in ("github", "git ", "branch", "repo", "repository", "ci ", "ci/", "actions", "pull request"))
    if not has_git:
        return None

    if ("ci " in low or "github actions" in low or "workflow" in low) and any(v in low for v in ("balanna", "check", "show", "status", "list", "view", "report")):
        return {"op": "ci", "read_only": True}

    if ("pull request" in low or "prs" in low) and any(v in low for v in ("balanna", "check", "show", "list")):
        return {"op": "prs", "read_only": True}

    if ("repo" in low or "repository" in low) and any(v in low for v in ("create", "new", "hadanna", "make", "setup")):
        rname = _extract_target_token(raw, r"repo(?:sitory)?", allowed_slash=False)
        is_pub = "public" in low
        return {"op": "create_repo", "repo_name": rname, "private": not is_pub, "read_only": False}

    if "branch" in low and any(v in low for v in ("create", "new", "aluth", "hadanna", "make", "checkout")):
        bname = _extract_target_token(raw, r"branch", allowed_slash=True)
        if bname:
            return {"op": "create_branch", "branch_name": bname, "read_only": False}

    if any(p in low for p in ("git push", "github push", "push karanna", "push to github")):
        return {"op": "push", "read_only": False}

    if any(p in low for p in ("git pull", "github pull", "pull karanna", "pull from github")):
        return {"op": "pull", "read_only": False}

    if any(p in low for p in ("git status", "github status", "git wisthara", "branch balanna", "check git")):
        return {"op": "status", "read_only": True}

    return None
