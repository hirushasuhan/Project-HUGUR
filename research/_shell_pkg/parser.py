"""Interactive shell line parser and slash-command router for ``research.shell``."""

from __future__ import annotations

import logging
from pathlib import Path

from research._shell_pkg.project_ops import (
    get_active_project_dir,
    parse_natural_folder_intent,
    parse_natural_save_intent,
    resolve_target_file,
)
from research._shell_pkg.terminal import (
    CANONICAL_SLASH_COMMANDS,
    tokenize_windows_line,
    tokenize_windows_line_with_spans,
)

_diagnostic_log = logging.getLogger(__name__)


def parse_shell_line(line: str) -> tuple[str, list[str]]:
    """
    Parses a single shell input line using Windows-aware tokenizer (Finding DW).
    Returns (action: str, argv: List[str]).
    Actions:
      - 'empty': Blank line, no-op.
      - 'exit': Clean exit request (/exit, /quit).
      - 'help': Display shell command reference (/help, /?).
      - 'time': Current system clock context (/time).
      - 'clear': Clear chat screen/buffer (/clear, /cls).
      - 'history': In-memory session history (/history [N]).
      - 'unknown_slash': Unrecognized slash command.
      - 'canonical': Recognized slash command mapped to canonical CLI argv.
      - 'chat': Non-slash text routed to canonical 'pai chat'.
      - 'error': Syntax or tokenization error.
    """
    stripped = line.strip()
    if not stripped:
        return "empty", []

    if stripped.startswith("/"):
        try:
            spans = tokenize_windows_line_with_spans(stripped)
        except ValueError as e:
            return "error", [f"Error: {e}"]

        if not spans:
            return "empty", []

        tokens = [tok for tok, _, _ in spans]

        raw_cmd = tokens[0].lstrip("/").lower()

        if raw_cmd in ("exit", "quit"):
            return "exit", []

        if raw_cmd in ("help", "?"):
            return "help", []

        if raw_cmd in ("time", "clock"):
            return "time", []

        if raw_cmd in ("clear", "cls"):
            return "clear", []

        if raw_cmd in ("wifi", "wlan"):
            return "wifi", []

        if raw_cmd in ("disk", "storage"):
            return "diag", ["disk"]

        if raw_cmd in ("battery", "power"):
            return "diag", ["battery"]

        if raw_cmd in ("network", "ip"):
            return "diag", ["network"]

        if raw_cmd in ("processes", "tasks"):
            return "diag", ["processes"]

        if raw_cmd in ("cmd", "run"):
            subcmd = stripped[len(tokens[0]) :].strip()
            if not subcmd:
                return "error", [
                    "Error: /cmd requires a Windows command to execute (e.g. /cmd dir)."
                ]
            return "cmd", [subcmd]

        if raw_cmd in ("ps", "powershell"):
            subcmd = stripped[len(tokens[0]) :].strip()
            if not subcmd:
                return "error", [
                    "Error: /ps requires a PowerShell command (e.g. /ps Get-Service)."
                ]
            return "ps", [subcmd]

        if raw_cmd in ("github", "git", "ci", "pr", "push", "pull", "branch"):
            return "github", [stripped]

        if raw_cmd == "save":
            args = tokens[1:]
            if not args:
                return "error", [
                    "Error: /save requires a destination file path (e.g. /save C:\\path\\to\\file.ext)."
                ]
            target = stripped[len(tokens[0]) :].strip()
            if len(args) == 1:
                target = args[0]
            return "save", [target]

        if raw_cmd in ("edit", "modify"):
            args = tokens[1:]
            active_p = get_active_project_dir()
            if not args:
                return "error", [
                    "Error: /edit requires a target file path and instructions (e.g. /edit script.js add score counter)."
                ]
            idx = stripped.find(tokens[0]) + len(tokens[0])
            rest = stripped[idx:].strip()

            has_file_indicator = "." in args[0] or "\\" in args[0] or "/" in args[0]
            if (
                not has_file_indicator
                and active_p
                and (
                    (active_p / "script.js").is_file()
                    or (active_p / "main.py").is_file()
                )
            ):
                target = (
                    str(active_p / "script.js")
                    if (active_p / "script.js").is_file()
                    else str(active_p / "main.py")
                )
                instructions = rest
                return "edit", [target, instructions]

            target = args[0]
            if len(args) == 1:
                return "error", [
                    f"Error: Please provide modification instructions (e.g. /edit {target} add score counter)."
                ]
            if rest.startswith('"'):
                end_quote = rest.find('"', 1)
                instructions = (
                    rest[end_quote + 1 :].strip()
                    if end_quote != -1
                    else " ".join(args[1:])
                )
            elif rest.startswith("'"):
                end_quote = rest.find("'", 1)
                instructions = (
                    rest[end_quote + 1 :].strip()
                    if end_quote != -1
                    else " ".join(args[1:])
                )
            else:
                instructions = (
                    rest.split(None, 1)[1]
                    if len(rest.split(None, 1)) > 1
                    else " ".join(args[1:])
                )
            return "edit", [target, instructions]

        if raw_cmd == "model":
            args = tokens[1:]
            if not args or args[0].lower() in ("list", "ls", "show"):
                return "model_list", []
            target_model = (
                args[1]
                if args[0].lower() in ("switch", "use", "set") and len(args) > 1
                else args[0]
            )
            return "model_switch", [target_model]

        if raw_cmd in ("switch", "use"):
            args = tokens[1:]
            if not args:
                return "model_list", []
            return "model_switch", [args[0]]

        if raw_cmd in ("project", "new", "folder", "mkdir"):
            args = tokens[1:]
            if not args and raw_cmd in ("project", "folder"):
                return "project_status", []
            target_dir = args[0] if args else "my_project"
            proj_prompt = stripped[spans[1][2] :].strip() if len(args) > 1 else ""
            return "project", [target_dir, proj_prompt]

        if raw_cmd in ("fix", "bugfix"):
            args = tokens[1:]
            active_p = get_active_project_dir()
            rest = stripped[spans[0][2] :].strip()
            if not args:
                target_file_or_dir = (
                    str(active_p) if (active_p and active_p.is_dir()) else "."
                )
                return "fix", [target_file_or_dir, ""]
            first = args[0]
            looks_like_path = (
                first == "."
                or "." in first
                or "\\" in first
                or "/" in first
                or resolve_target_file(first) is not None
                or Path(first).expanduser().exists()
            )
            if looks_like_path:
                target_file_or_dir = first
                fix_inst = stripped[spans[1][2] :].strip() if len(args) > 1 else ""
            elif active_p and active_p.is_dir():
                target_file_or_dir = str(active_p)
                fix_inst = rest
            else:
                target_file_or_dir = first
                fix_inst = stripped[spans[1][2] :].strip() if len(args) > 1 else ""
            return "fix", [target_file_or_dir, fix_inst]

        if raw_cmd in (
            "auto",
            "automate",
            "mail",
            "email",
            "whatsapp",
            "wa",
            "antigravity",
            "agy",
            "weather",
            "web",
            "search",
        ):
            if raw_cmd in ("mail", "email"):
                sub_kind = "mail"
            elif raw_cmd in ("whatsapp", "wa"):
                sub_kind = "whatsapp"
            elif raw_cmd in ("antigravity", "agy"):
                sub_kind = "antigravity"
            elif raw_cmd in ("weather",):
                sub_kind = "weather"
            elif raw_cmd in ("web", "search"):
                sub_kind = "web"
            else:
                sub_kind = "auto"
            auto_prompt = stripped[len(tokens[0]) :].strip()
            return "automate", [sub_kind, auto_prompt]

        if raw_cmd in ("internet", "online", "offline"):
            args = tokens[1:]
            action_arg = (
                args[0].lower()
                if args
                else ("off" if raw_cmd == "offline" else "status")
            )
            return "internet_toggle", [action_arg]

        if raw_cmd in ("factcheck", "fact-check", "fact", "grounding"):
            args = tokens[1:]
            sub_cmd = args[0].lower() if args else "status"
            rest_args = stripped[spans[1][2] :].strip() if len(args) > 1 else ""
            return "factcheck", [sub_cmd, rest_args]

        if raw_cmd in ("desktop", "gui", "studio", "ui"):
            return "launch_desktop", []

        if raw_cmd in ("api", "cloud", "key", "keys"):
            args = tokens[1:]
            sub_cmd = args[0].lower() if args else "status"
            rest_args = stripped[spans[1][2] :].strip() if len(args) > 1 else ""
            return "cloud_api", [sub_cmd, rest_args]

        if raw_cmd in ("open", "preview", "browse"):
            args = tokens[1:]
            target = stripped[len(tokens[0]) :].strip() if args else ""
            return "browser_open", [target]

        if raw_cmd in ("agent", "team", "plan"):
            args = tokens[1:]
            if not args:
                return "multi_agent", ["status"]
            first_arg = args[0].lower()
            if first_arg in (
                "set",
                "assign",
                "config",
                "configure",
                "models",
                "reset",
                "roles",
            ):
                sub_args = stripped[spans[1][2] :].strip()
                return "team_config", [first_arg, sub_args]
            rest = stripped[spans[0][2] :].strip()
            return "multi_agent", [rest]

        if raw_cmd == "mcp":
            args = tokens[1:]
            sub = args[0].lower() if args else "status"
            rest = " ".join(args[1:]) if len(args) > 1 else ""
            return "mcp_hub", [sub, rest]

        if raw_cmd in ("graphql", "gql"):
            args = tokens[1:]
            rest = stripped[len(tokens[0]) :].strip()
            if not rest:
                return "error", [
                    "Error: /graphql requires a query or command (e.g. /graphql { drone { speed } } or /graphql introspect)."
                ]
            return "graphql_cmd", [rest]

        if raw_cmd in ("skills", "skill"):
            args = tokens[1:]
            if not args or args[0].lower() in ("list", "ls"):
                return "skills_list", []
            sub = args[0].lower()
            if sub in ("learn", "add", "create", "new"):
                if len(args) < 2:
                    return "error", [
                        "Error: /skill learn requires a skill name and guidance instructions."
                    ]
                name = args[1]
                guidance = stripped[spans[2][2] :].strip()
                if not guidance:
                    return "error", [
                        f"Error: Please provide guidance instructions for skill '{name}'."
                    ]
                return "skill_learn", [name, guidance]
            if sub in ("delete", "remove", "forget", "rm"):
                if len(args) < 2:
                    return "error", ["Error: /skill delete requires a skill name."]
                return "skill_delete", [args[1]]
            return "skill_show", [args[0]]

        if raw_cmd == "learn":
            args = tokens[1:]
            if not args:
                return "error", [
                    "Error: /learn requires a skill name and guidance instructions (e.g. /learn web-game Focus on modular Three.js scripts)."
                ]
            name = args[0]
            guidance = stripped[spans[1][2] :].strip()
            if not guidance:
                return "error", [
                    f"Error: Please provide guidance instructions for skill '{name}'."
                ]
            return "skill_learn", [name, guidance]

        if raw_cmd in ("forget", "unlearn"):
            args = tokens[1:]
            if not args:
                return "error", ["Error: /forget requires a skill name to remove."]
            return "skill_delete", [args[0]]

        if raw_cmd == "history":
            args = tokens[1:]
            if args:
                try:
                    n = int(args[0])
                    if n <= 0:
                        return "error", [
                            "Error: /history argument must be a positive integer."
                        ]
                except ValueError:
                    return "error", [
                        "Error: /history argument must be a positive integer."
                    ]
            return "history", args

        if raw_cmd in CANONICAL_SLASH_COMMANDS:
            # Ergonomics for /chat: pass prompt after '--' sentinel so leading dashes are preserved (Finding DX)
            if raw_cmd == "chat":
                chat_prompt = stripped[len(tokens[0]) :].strip()
                if not chat_prompt:
                    return "error", ["Error: /chat requires a prompt message."]
                return "canonical", ["chat", "--", chat_prompt]

            argv = [raw_cmd] + tokens[1:]
            return "canonical", argv

        # Fail-safe: Unrecognized slash commands are NEVER forwarded to the reasoner
        # If tokens[0] contains internal slashes/backslashes (e.g. /tmp/app.py, /path/to/file)
        # or resolves to an existing filesystem entity, it is a POSIX path rather than a slash command.
        is_path_token = (
            "/" in tokens[0][1:]
            or "\\" in tokens[0]
            or (resolve_target_file(tokens[0]) is not None or Path(tokens[0]).exists())
        )
        if not is_path_token:
            return "unknown_slash", [tokens[0]]

    # Check for unslashed 'edit' or 'modify' command
    lower_unslashed = stripped.lower()
    if lower_unslashed.startswith("edit ") or lower_unslashed.startswith("modify "):
        try:
            tokens = tokenize_windows_line(stripped)
            if len(tokens) >= 3:
                target_file = tokens[1]
                idx = stripped.find(tokens[0]) + len(tokens[0])
                rest = stripped[idx:].strip()
                if rest.startswith('"'):
                    end_quote = rest.find('"', 1)
                    instructions = (
                        rest[end_quote + 1 :].strip()
                        if end_quote != -1
                        else " ".join(tokens[2:])
                    )
                elif rest.startswith("'"):
                    end_quote = rest.find("'", 1)
                    instructions = (
                        rest[end_quote + 1 :].strip()
                        if end_quote != -1
                        else " ".join(tokens[2:])
                    )
                else:
                    instructions = (
                        rest.split(None, 1)[1]
                        if len(rest.split(None, 1)) > 1
                        else " ".join(tokens[2:])
                    )
                return "edit", [target_file, instructions]
            elif len(tokens) == 2:
                return "error", [
                    f"Error: Please provide modification instructions (e.g. {tokens[0]} Downloads\\game.html add score counter)."
                ]
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in parse_shell_line")

    # Check for save intent (natural language or unslashed command)
    nat_save = parse_natural_save_intent(stripped)
    if nat_save is not None:
        return "save", [nat_save]

    # Check for folder / project creation intent (natural language or unslashed command)
    nat_folder = parse_natural_folder_intent(stripped)
    if nat_folder is not None:
        return "project", [nat_folder[0], nat_folder[1]]

    # Check for unslashed fix / bugfix command
    if lower_unslashed.startswith("fix ") or lower_unslashed.startswith("bugfix "):
        try:
            spans = tokenize_windows_line_with_spans(stripped)
            target = spans[1][0] if len(spans) > 1 else "."
            inst = stripped[spans[1][2] :].strip() if len(spans) > 2 else ""
            return "fix", [target, inst]
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in parse_shell_line")

    # Check for natural language model change intent
    if any(
        k in lower_unslashed
        for k in (
            "change model",
            "switch model",
            "use model",
            "model eka change",
            "model eka wenas",
            "model maru",
            "aluth model",
        )
    ):
        if any(
            q in lower_unslashed
            for q in ("monawada", "what", "list", "show", "available", "thiyena")
        ):
            return "model_list", []
        tokens = stripped.split()
        cand = None
        for t in reversed(tokens):
            clean_t = t.strip(".,;:?!'\"")
            if clean_t and clean_t.lower() not in (
                "model",
                "eka",
                "ekata",
                "change",
                "switch",
                "use",
                "to",
                "karanna",
                "maru",
                "wenas",
            ):
                cand = clean_t
                break
        if cand:
            return "model_switch", [cand]
        return "model_list", []

    # Check for natural language bug analysis and fix intent
    is_info_question = lower_unslashed.startswith(
        ("what is ", "explain ", "how does ", "why does ")
    )
    if (
        not is_info_question
        and any(
            k in lower_unslashed
            for k in (
                "bug",
                "bugs",
                "error",
                "errors",
                "weradi",
                "waradi",
                "awul",
                "not working",
                "wada karanne na",
                "wada na",
                "hariyata wada",
            )
        )
        and any(
            k in lower_unslashed
            for k in (
                "hadanna",
                "fix",
                "analyze",
                "check",
                "balala",
                "repair",
                "balanna",
                "debug",
                "resolve",
                "karanna",
            )
        )
    ):
        active_p = get_active_project_dir()
        target = str(active_p) if (active_p and active_p.is_dir()) else "."
        for tok in stripped.split():
            clean_tok = tok.strip(".,;:?!'\"")
            if not clean_tok:
                continue
            res = resolve_target_file(clean_tok)
            if res is not None:
                target = str(res)
                break
            cand_p = Path(clean_tok).expanduser()
            if (clean_tok in (".", "..") or "\\" in clean_tok or "/" in clean_tok) and (
                cand_p.is_dir() or cand_p.is_file()
            ):
                target = str(cand_p.resolve())
                break
        return "fix", [target, stripped]

    # Check for unslashed open / preview / browse command
    if (
        lower_unslashed.startswith("open ")
        or lower_unslashed.startswith("preview ")
        or lower_unslashed.startswith("browse ")
    ):
        first_word = lower_unslashed.split()[0]
        rest_target = stripped[len(first_word) :].strip()
        if (
            any(
                rest_target.lower().endswith(ext)
                for ext in (".html", ".htm", ".js", ".css", ".py", ".md")
            )
            or rest_target.startswith(("http://", "https://", "localhost:"))
            or "browser" in lower_unslashed
        ):
            clean_t = (
                rest_target.replace("in browser", "").replace("browser eke", "").strip()
            )
            return "browser_open", [clean_t]

    # Check for natural language browser open intent
    if any(
        k in lower_unslashed
        for k in (
            "browser eke",
            "browser eka",
            "open in browser",
            "preview in browser",
            "preview karanna",
            "open karanna browser",
            "open browser",
        )
    ):
        tokens = stripped.split()
        cand_target = ""
        for tok in tokens:
            clean_tok = tok.strip(".,;:?!'\"")
            if clean_tok.startswith(("http://", "https://", "localhost:")):
                cand_target = clean_tok
                break
            if any(
                clean_tok.lower().endswith(ext)
                for ext in (".html", ".htm", ".js", ".css", ".py", ".md")
            ):
                cand_target = clean_tok
                break
            res = resolve_target_file(clean_tok)
            if res and res.is_file():
                cand_target = str(res)
                break
        return "browser_open", [cand_target]

    # Check for natural language skills intent
    if any(
        k in lower_unslashed
        for k in (
            "skills monawada",
            "skills list",
            "show skills",
            "list skills",
            "thiyena skills",
        )
    ):
        return "skills_list", []

    if any(
        k in lower_unslashed
        for k in ("skill eka pennanna", "view skill", "skill details")
    ):
        tokens = stripped.split()
        cand_name = ""
        for tok in reversed(tokens):
            clean_tok = tok.strip(".,;:?!'\"")
            if clean_tok.lower() not in (
                "skill",
                "eka",
                "details",
                "pennanna",
                "view",
                "show",
            ):
                cand_name = clean_tok
                break
        if cand_name:
            return "skill_show", [cand_name]
        return "skills_list", []

    if any(
        k in lower_unslashed
        for k in (
            "skill ekak hadanna",
            "skill hadanna",
            "aluth skill ekak",
            "learn skill",
            "create skill",
        )
    ):
        tokens = stripped.split()
        cand_name = "custom-skill"
        for idx, tok in enumerate(tokens):
            if tok.lower() in (
                "skill",
                "called",
                "namata",
                "name",
                "skill:",
            ) and idx + 1 < len(tokens):
                nxt = tokens[idx + 1].strip(".,;:?!'\"")
                if nxt.lower() not in ("ekak", "hadanna", "a", "new", "aluth"):
                    cand_name = nxt
                    break
        return "skill_learn", [cand_name, stripped]

    # Check for natural language team model configuration intent
    is_team_scope = any(
        k in lower_unslashed
        for k in (
            "team eke",
            "team model",
            "roles walata",
            "role walata",
            "team roles",
            "team set",
            "team config",
        )
    )
    has_model_mention = any(
        k in lower_unslashed for k in ("model", "models", "role", "roles")
    )
    has_config_action = any(
        k in lower_unslashed
        for k in (
            "wenas",
            "maru",
            "change",
            "set",
            "danna",
            "dala",
            "configure",
            "assign",
            "switch",
        )
    ) or (
        has_model_mention
        and any(
            tok.lower()
            .strip(".,;:?!'\"")
            .startswith(("llama", "qwen", "gemma", "mistral", "phi"))
            for tok in stripped.split()
        )
    )
    has_role_direct = any(
        r in lower_unslashed.split() or f" {r} " in f" {lower_unslashed} "
        for r in (
            "pm",
            "qa",
            "dev",
            "coder",
            "senior",
            "specialist",
            "tester",
            "manager",
            "lead",
        )
    ) or any(
        r in lower_unslashed
        for r in ("project manager", "senior dev", "specialist dev", "qa engineer")
    )
    has_model_family = any(
        tok.lower()
        .strip(".,;:?!'\"")
        .startswith(("llama", "qwen", "gemma", "mistral", "phi"))
        for tok in stripped.split()
    )
    has_assign_verb = any(
        k in lower_unslashed
        for k in (
            "dala",
            "danna",
            "set",
            "wenas",
            "maru",
            "change",
            "hadla",
            "assign",
            "switch",
            "configure",
            "put",
        )
    )
    is_role_model_assignment = (
        has_role_direct and has_model_family and (has_assign_verb or "=" in stripped)
    )

    if (
        is_team_scope and (has_model_mention or has_config_action)
    ) or is_role_model_assignment:
        assignments = []
        for word in stripped.split():
            if "=" in word and any(
                r in word.lower().split("=")[0]
                for r in (
                    "pm",
                    "dev",
                    "coder",
                    "senior",
                    "ui",
                    "specialist",
                    "qa",
                    "tester",
                    "manager",
                    "lead",
                )
            ):
                assignments.append(word)
        if assignments:
            return "team_config", ["set", " ".join(assignments)]
        for r_key in (
            "project manager",
            "senior dev",
            "specialist dev",
            "qa engineer",
            "pm",
            "dev",
            "coder",
            "ui",
            "specialist",
            "qa",
            "senior",
        ):
            if (
                r_key in lower_unslashed.split()
                or f" {r_key} " in f" {lower_unslashed} "
            ):
                for tok in stripped.split():
                    clean_tok = tok.strip(".,;:?!'\"")
                    if any(
                        clean_tok.lower().startswith(m_prefix)
                        for m_prefix in ("llama", "qwen", "gemma", "mistral", "phi")
                    ):
                        canon_key = r_key
                        if r_key == "project manager":
                            canon_key = "pm"
                        elif r_key == "senior dev":
                            canon_key = "dev"
                        elif r_key in ("specialist dev", "specialist"):
                            canon_key = "ui"
                        elif r_key == "qa engineer":
                            canon_key = "qa"
                        return "team_config", ["set", f"{canon_key}={clean_tok}"]
        return "team_config", ["help", ""]

    # Check for natural language multi-agent intent
    if (
        lower_unslashed.startswith("agent ")
        or lower_unslashed.startswith("team ")
        or any(
            k in lower_unslashed
            for k in (
                "agent team",
                "multi agent",
                "agents use karala",
                "agents la",
                "developer team",
                "dev team",
                "team eka",
                "team ekata",
                "team ekath",
                "team ekath ekka",
            )
        )
    ):
        return "multi_agent", [stripped]

    # Check for natural-language computer/browser automation intent (email compose, web search, apps, clipboard)
    try:
        from research.automation import (
            parse_automation_intent as _parse_auto_intent,
        )

        if _parse_auto_intent(stripped) is not None:
            return "automate", ["auto", stripped]
    except Exception:
        _diagnostic_log.debug("Optional operation unavailable in parse_shell_line")

    # Check for natural language editing intent referencing an existing file or active project
    is_creation_intent = lower_unslashed.startswith(
        ("create ", "make a ", "build a ", "i want to create", "create a ", "make an ")
    )
    edit_keywords = (
        "edit",
        "modify",
        "wenas",
        "update",
        "change",
        "hadanna",
        "danna",
        "ekathu",
        "wedi",
        "adu",
        "improve",
        "faster",
        "slower",
        "increase",
        "decrease",
        "add",
        "make",
        "put",
        "remove",
        "replace",
        "texture",
        "textures",
        "missile",
        "missiles",
        "bullet",
        "bullets",
        "hellfire",
        "cctv",
        "camera",
        "tank",
        "tanks",
        "drone",
        "game",
        "sound",
        "audio",
        "hud",
        "ui",
        "physics",
        "shoot",
        "laser",
        "enemy",
        "enemies",
        "weapon",
        "weapons",
        "graphics",
        "view",
        "controls",
        "playable",
        "playble",
        "not playable",
        "not playble",
        "fix",
        "fix it",
        "feature",
        "aluth",
        "level",
        "health",
        "ammo",
        "score",
        "karanna",
    )
    is_edit_verb = any(
        k in lower_unslashed
        for k in (
            "edit ",
            "modify ",
            "update ",
            "change ",
            "wenas",
            "hadanna",
            "wedi karanna",
            "adu karanna",
            "ekathu karanna",
            "danna",
            "add ",
            "make it",
            "put ",
            "texture",
            "missile",
            "bullet",
            "cctv",
            "shoot",
            "fire",
            "playable",
            "playble",
            "fix",
            "fix it",
            "aluth",
            "feature",
            "karanna",
        )
    )
    if not is_creation_intent and any(k in lower_unslashed for k in edit_keywords):
        try:
            tokens = tokenize_windows_line(stripped)
            for tok in tokens:
                resolved = resolve_target_file(tok)
                if resolved and resolved.is_file():
                    return "edit", [str(resolved), stripped]
        except Exception:
            _diagnostic_log.debug("Optional operation unavailable in parse_shell_line")

        # If no explicit file token, but there is an active project:
        active_p = get_active_project_dir()
        if (
            active_p
            and active_p.is_dir()
            and (
                is_edit_verb
                or any(
                    k in lower_unslashed
                    for k in (
                        "speed",
                        "sound",
                        "audio",
                        "faster",
                        "enemy",
                        "enemies",
                        "laser",
                        "score",
                        "game",
                        "drone",
                        "physics",
                        "missile",
                        "bullet",
                        "cctv",
                        "camera",
                        "tank",
                        "texture",
                        "textures",
                        "weapon",
                        "weapons",
                        "view",
                        "level",
                        "health",
                        "ammo",
                        "feature",
                        "hud",
                        "ui",
                    )
                )
            )
        ):
            target_f = None
            if any(
                k in lower_unslashed
                for k in ("style", "css", "color", "background", "theme")
            ) and not any(
                k in lower_unslashed
                for k in (
                    "speed",
                    "physics",
                    "shoot",
                    "laser",
                    "enemy",
                    "drone",
                    "missile",
                    "cctv",
                )
            ):
                if (active_p / "style.css").is_file():
                    target_f = active_p / "style.css"
            elif any(
                k in lower_unslashed
                for k in ("index", "html", "title", "button", "hud", "ui")
            ) and not any(
                k in lower_unslashed
                for k in (
                    "speed",
                    "physics",
                    "enemy",
                    "drone",
                    "sound",
                    "missile",
                    "cctv",
                )
            ):
                if (active_p / "index.html").is_file():
                    target_f = active_p / "index.html"
            else:
                if (active_p / "script.js").is_file():
                    target_f = active_p / "script.js"
                elif (active_p / "index.html").is_file():
                    target_f = active_p / "index.html"
                elif (active_p / "main.py").is_file():
                    target_f = active_p / "main.py"
            if target_f and target_f.is_file():
                return "edit", [str(target_f), stripped]

    # Conversational text without leading slash routes to canonical 'pai chat'
    # Use '--' sentinel so prompts beginning with a dash (e.g. '-5 is negative')
    # are never mistaken for CLI option flags (Finding DX)
    return "chat", ["chat", "--", stripped]
