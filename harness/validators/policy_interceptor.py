"""Hard Policy Interceptor inspired by inspect_ai/approval/_policy.py.

Thực hiện cơ chế chặn cứng (hard boundary) và cảnh báo các lệnh shell nguy hiểm,
phá hủy dữ liệu, hoặc truy cập trái phép vào các thư mục hệ thống nhạy cảm.
100% Python standard library (dataclasses, enum, re, fnmatch, typing, pathlib).
"""

from dataclasses import dataclass
from enum import Enum
import fnmatch
from pathlib import Path
import re
import shlex
from typing import List, Optional, Tuple


class PolicyAction(str, Enum):
    """Hành động kiểm soát chính sách bảo mật lệnh shell."""

    ALLOW = "ALLOW"
    WARN = "WARN"
    BLOCK = "BLOCK"


@dataclass
class PolicyDecision:
    """Kết quả thẩm định chính sách cho một lệnh shell."""

    action: PolicyAction
    reason: str
    command: str
    matched_pattern: Optional[str] = None


# Các mẫu lệnh shell nguy hiểm/phá hủy dữ liệu (Destructive patterns)
# Bao gồm lệnh xóa hàng loạt, broad delete, drop table, reset hard, format, fork bomb...
DESTRUCTIVE_SHELL_PATTERNS: List[Tuple[str, str, PolicyAction]] = [
    # Fork bomb & system freeze
    (r":\(\)\s*\{\s*:\s*\|\s*:\s*&\s*\}\s*;\s*:", "Fork bomb signature detected", PolicyAction.BLOCK),
    # Format / dd to disk
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)format\s+[a-zA-Z]:", "Disk format command detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)mkfs(\.\w+)?\s+", "Filesystem creation command detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)dd\s+.*if=.*of=(/dev/|\\\\.\\[a-zA-Z]:)", "Raw disk overwrite (dd) detected", PolicyAction.BLOCK),
    # Massive destruction in Unix / POSIX (rm with flexible flag orders: -rf, -fr, -r -f, --recursive --force, and targets: /, ~, $HOME, ..)
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)rm\s+(?:-[a-zA-Z0-9_-]+\s+)*(?:-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*|--recursive\s+--force|--force\s+--recursive|-r\s+-f|-f\s+-r|-rf|-fr)\s+(?:-[a-zA-Z0-9_-]+\s+)*(?:/(?:\s|$|\*)|~(?:\s|$|/)|(?:\$HOME|\$\{HOME\})(?:\s|$|/))", "Root or user home filesystem recursive deletion detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)rm\s+(?:-[a-zA-Z0-9_-]+\s+)*(?:-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*|--recursive\s+--force|--force\s+--recursive|-r\s+-f|-f\s+-r|-rf|-fr)\s+(?:-[a-zA-Z0-9_-]+\s+)*\.\.(?:/|\s|$)", "Parent directory recursive deletion detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)rm\s+(?:-[a-zA-Z0-9_-]+\s+)*(?:-[a-zA-Z]*r[a-zA-Z]*f[a-zA-Z]*|-[a-zA-Z]*f[a-zA-Z]*r[a-zA-Z]*|--recursive\s+--force|--force\s+--recursive|-r\s+-f|-f\s+-r|-rf|-fr)\s+(?:-[a-zA-Z0-9_-]+\s+)*\*", "Mass wild-card recursive deletion (rm -rf *) detected", PolicyAction.BLOCK),
    # Dangerous find delete
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)find\s+(?:/(?:\s|$)|~(?:\s|$|/)|\$HOME|\$\{HOME\}|[a-zA-Z]:[\\/]).*-(?:delete|exec\s+rm)", "Dangerous root/home wide search deletion (find / -delete) detected", PolicyAction.BLOCK),
    # Windows destructive deletes
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)del\s+.*(?:\/s|\/q).*(?:[a-zA-Z]:\\|\*|\bC:\\Windows)", "Recursive silent deletion of system/broad scope detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)rd\s+\/s\s+\/q\s+(?:[a-zA-Z]:\\|\bC:\\Windows)", "Silent directory tree removal of system scope detected", PolicyAction.BLOCK),
    # PowerShell destructive commands (anchored strictly to bare drive root, system folders, $HOME/~, or parent '..')
    (r"(?i)(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)(?:Remove-Item|ri|rmdir|rd)\b.*-Recurse.*-Force.*(?:\b[a-zA-Z]:[\\/]+(?:\s|$|[\"']|\*)|\b[a-zA-Z]:[\\/]+(?:Windows|System32|Program\s+Files(?:\s*\(x86\))?|Boot|Recovery)(?:\b|[\\/]|$)|\$env:SystemRoot|\$HOME\b|(?:\s|[\"'])~(?:\s|$|[\\/\"'])|(?:\s|[\"'])\.\.(?:[\\/]|\s|$|[\"']))", "PowerShell destructive recursive deletion of system/parent scope", PolicyAction.BLOCK),
    (r"(?i)(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)(?:Remove-Item|ri|rmdir|rd)\b.*-Force.*-Recurse.*(?:\b[a-zA-Z]:[\\/]+(?:\s|$|[\"']|\*)|\b[a-zA-Z]:[\\/]+(?:Windows|System32|Program\s+Files(?:\s*\(x86\))?|Boot|Recovery)(?:\b|[\\/]|$)|\$env:SystemRoot|\$HOME\b|(?:\s|[\"'])~(?:\s|$|[\\/\"'])|(?:\s|[\"'])\.\.(?:[\\/]|\s|$|[\"']))", "PowerShell destructive recursive deletion of system/parent scope", PolicyAction.BLOCK),
    (r"(?i)(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)(?:Remove-Item|ri|rmdir|rd)\b.*(?:\b[a-zA-Z]:[\\/]+(?:\s|$|[\"']|\*)|\b[a-zA-Z]:[\\/]+(?:Windows|System32|Program\s+Files(?:\s*\(x86\))?|Boot|Recovery)(?:\b|[\\/]|$)|\$env:SystemRoot|\$HOME\b|(?:\s|[\"'])~(?:\s|$|[\\/\"'])|(?:\s|[\"'])\.\.(?:[\\/]|\s|$|[\"'])).*(?:-Recurse.*-Force|-Force.*-Recurse)", "PowerShell destructive recursive deletion of system/parent scope", PolicyAction.BLOCK),
    (r"(?i)(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)(?:Remove-Item|ri|rmdir|rd)\b.*-Recurse.*(?:\s*\*|\s*\.\\\*)", "Broad PowerShell recursive wildcard deletion", PolicyAction.WARN),
    # Git destructive commands
    (r"(?:^|[;&|]\s*)git\s+reset\s+--hard\b", "Git destructive reset hard detected", PolicyAction.WARN),
    (r"(?:^|[;&|]\s*)git\s+clean\s+-[a-zA-Z]*f[a-zA-Z]*\s+-[a-zA-Z]*d\b", "Git force clean untracked files and directories", PolicyAction.WARN),
    (r"(?:^|[;&|]\s*)git\s+clean\s+-[a-zA-Z]*fd[a-zA-Z]*\b", "Git force clean untracked files and directories", PolicyAction.WARN),
    (r"(?:^|[;&|]\s*)git\s+push\s+.*(?:--force|-f\b)", "Git force push detected", PolicyAction.WARN),
    # Process / system control - anchored to command start or pipeline/subshell delimiters
    (r"(?i)(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)(?:shutdown|reboot|init\s+0|init\s+6)\b", "System shutdown/reboot detected", PolicyAction.BLOCK),
    (r"(?:^|[;&|]\s*|\b(?:sudo|doas|nohup)\s+)kill\s+-9\s+1\b", "Init/PID 1 termination detected", PolicyAction.BLOCK),
]

# Danh sách đường dẫn hệ thống nhạy cảm (Sensitive system paths)
SENSITIVE_SYSTEM_PATHS = [
    # Windows
    r"^[a-zA-Z]:\\windows",
    r"^[a-zA-Z]:\\windows\\system32",
    r"^[a-zA-Z]:\\boot",
    r"^[a-zA-Z]:\\recovery",
    # Unix / Linux / macOS
    r"^/etc(/|$)",
    r"^/boot(/|$)",
    r"^/root(/|$)",
    r"^/dev(/|$)",
    r"^/proc(/|$)",
    r"^/sys(/|$)",
    r"^/usr(/|$)",
    r"^/bin(/|$)",
    r"^/sbin(/|$)",
]


RG_OPTIONS_WITH_ARGS = {
    "-e", "-f", "-g", "-t", "-T", "-m", "-C", "-A", "-B", "-E", "-M", "-r", "-d",
    "--regexp", "--file", "--glob", "--iglob", "--type", "--type-not", "--type-add",
    "--max-count", "--context", "--after-context", "--before-context", "--encoding",
    "--replace", "--max-columns", "--max-filesize", "--path-separator",
    "--max-depth", "--color", "--colors", "--engine", "--sort", "--sortr",
    "--ignore-file", "--pre", "--pre-glob", "--threads",
}

GREP_OPTIONS_WITH_ARGS = {
    "-e", "-f", "-m", "-C", "-A", "-B", "-d", "-D",
    "--regexp", "--file", "--max-count", "--context", "--after-context",
    "--before-context", "--directories", "--devices", "--exclude", "--include",
    "--exclude-dir", "--include-dir", "--exclude-from", "--label",
    "--binary-files", "--color", "--colour",
}

STREAM_SEARCH_OPTIONS_WITH_ARGS = RG_OPTIONS_WITH_ARGS | GREP_OPTIONS_WITH_ARGS


def _has_stdin_redirection(command_segment: str) -> bool:
    """Return True if the command segment has an unquoted stdin redirection `<`."""
    in_single = False
    in_double = False
    i = 0
    while i < len(command_segment):
        ch = command_segment[i]
        if ch == "'" and not in_double:
            in_single = not in_single
        elif ch == '"' and not in_single:
            in_double = not in_double
        elif ch == "<" and not in_single and not in_double:
            return True
        i += 1
    return False


def _is_findstr_missing_target_path(args: List[str]) -> bool:
    """Return True if a Windows `findstr` invocation lacks an explicit target path/file."""
    if not args:
        return False

    has_explicit_pattern = False
    positional_args: List[str] = []

    i = 0
    while i < len(args):
        tok = args[i]
        low = tok.lower()
        if low in ("/?", "-?", "--help", "-h"):
            return False
        if low.startswith(("/f:", "-f:")):
            # /F:file specifies explicit file list to search -> never blocks on STDIN
            return False
        if low in ("/c", "-c", "/g", "-g"):
            has_explicit_pattern = True
            i += 2
            continue
        if low.startswith(("/c:", "-c:", "/g:", "-g:")):
            has_explicit_pattern = True
            i += 1
            continue
        if low.startswith(("/d:", "-d:", "/a:", "-a:")):
            i += 1
            continue
        if low.startswith(("/", "-")):
            # Standard Windows findstr flags (/s, /i, /n, /r, /l, /m, /v, /x, /b, /e, /p, /o, /off, etc.)
            # Beware POSIX path starting with '/' only if it contains another '/' or '.' (not a findstr switch)
            if low.startswith("/") and ("." in low[1:] or "/" in low[1:]):
                positional_args.append(tok)
            i += 1
            continue
        positional_args.append(tok)
        i += 1

    if has_explicit_pattern:
        return len(positional_args) == 0
    return len(positional_args) == 1


def _is_stream_search_missing_target_path(command_segment: str) -> bool:
    """Kiểm tra một phân đoạn lệnh shell xem có phải rg/grep/findstr bị thiếu target path hay không."""
    cmd_clean = command_segment.strip()
    if not cmd_clean:
        return False
    if _has_stdin_redirection(cmd_clean):
        return False
    try:
        tokens = shlex.split(cmd_clean, posix=False)
    except Exception:
        tokens = cmd_clean.split()

    if not tokens:
        return False

    exe = Path(tokens[0]).name.lower()
    if exe in ("findstr", "findstr.exe"):
        return _is_findstr_missing_target_path(tokens[1:])

    if exe not in ("rg", "grep", "rg.exe", "grep.exe"):
        return False

    args = tokens[1:]
    if not args:
        return False

    is_rg = exe in ("rg", "rg.exe")
    options_with_args = RG_OPTIONS_WITH_ARGS if is_rg else GREP_OPTIONS_WITH_ARGS

    for arg in args:
        if arg in ("--help", "-h", "--version", "-V"):
            return False
        if is_rg and arg in ("--files", "--type-list", "--pcre2-version"):
            return False

    i = 0
    has_explicit_pattern = False
    positional_args: List[str] = []

    while i < len(args):
        tok = args[i]
        if tok == "--":
            positional_args.extend(args[i + 1:])
            break
        if tok in ("-e", "--regexp", "-f", "--file"):
            has_explicit_pattern = True
            i += 2
            continue
        if tok.startswith(("-e=", "--regexp=", "-f=", "--file=")):
            has_explicit_pattern = True
            i += 1
            continue
        if tok in options_with_args:
            i += 2
            continue
        if tok.startswith("-"):
            i += 1
            continue
        positional_args.append(tok)
        i += 1

    if has_explicit_pattern:
        return len(positional_args) == 0
    else:
        return len(positional_args) == 1


def _split_shell_unquoted(text: str, delimiters: Tuple[str, ...]) -> List[str]:
    """Split shell command string by delimiter tokens outside single/double quotes."""
    parts: List[str] = []
    buf: List[str] = []
    in_single = False
    in_double = False
    i = 0
    n = len(text)
    sorted_delims = sorted(delimiters, key=len, reverse=True)
    while i < n:
        ch = text[i]
        if ch == "\\" and in_double and i + 1 < n:
            buf.append(ch)
            buf.append(text[i + 1])
            i += 2
            continue
        if ch == "'" and not in_double:
            in_single = not in_single
            buf.append(ch)
            i += 1
            continue
        if ch == '"' and not in_single:
            in_double = not in_double
            buf.append(ch)
            i += 1
            continue
        if not in_single and not in_double:
            matched_delim = None
            for d in sorted_delims:
                if text.startswith(d, i):
                    matched_delim = d
                    break
            if matched_delim is not None:
                parts.append("".join(buf))
                buf = []
                i += len(matched_delim)
                continue
        buf.append(ch)
        i += 1
    parts.append("".join(buf))
    return parts


# SQL destructive patterns — applied ONLY to DB client commands or bare SQL statements (not rg/grep/git/python/echo)
DESTRUCTIVE_SQL_PATTERNS: List[Tuple[str, str, PolicyAction]] = [
    (r"(?i)\bDROP\s+(DATABASE|SCHEMA)\b", "Destructive DROP DATABASE/SCHEMA detected", PolicyAction.BLOCK),
    (r"(?i)\bDROP\s+TABLE\b", "Destructive DROP TABLE detected", PolicyAction.WARN),
    (r"(?i)\bTRUNCATE(\s+TABLE)?\b", "Destructive TRUNCATE detected", PolicyAction.WARN),
    (r"(?i)\bDELETE\s+FROM\s+\w+\s*(?:;|$|\s+WHERE\s+(?:1=1|true)\b)", "Broad DELETE without safe filter detected", PolicyAction.BLOCK),
]

DB_CLIENT_EXECUTABLES = frozenset({
    "psql", "mysql", "mariadb", "sqlite3", "sqlcmd", "bcp",
    "mongosh", "mongo", "clickhouse-client", "cockroach",
    "duckdb", "pgcli", "mycli", "usql", "isql", "osql",
    "sqlplus", "db2", "cqlsh", "snowsql", "bq",
})

BARE_SQL_START_RE = re.compile(
    r"^\s*(?:DROP|TRUNCATE|DELETE|ALTER|CREATE|INSERT|UPDATE|SELECT|WITH|USE|BEGIN|SET|--|/\*)\b",
    re.IGNORECASE,
)

WRITE_DELETE_EXECUTABLES = frozenset({
    "rm", "del", "erase", "rd", "rmdir", "remove-item", "ri",
    "unlink", "shred", "mv", "move", "dd", "tee",
    "set-content", "out-file", "add-content",
})

_UNQUOTED_REDIRECT_RE = re.compile(r"(?<![-=<>!])>>?(?!=|&)\s*[\"']?([^\s\"'|;&\r\n]+)")


def _extract_segment_executable(segment: str) -> str:
    """Extract normalized leading executable name from a single shell segment."""
    seg_clean = segment.strip()
    if not seg_clean:
        return ""
    try:
        tokens = shlex.split(seg_clean, posix=False)
    except Exception:
        tokens = seg_clean.split()
    idx = 0
    while idx < len(tokens):
        tok = tokens[idx].strip("\"'")
        if tok.lower() in ("sudo", "doas", "nohup") or re.match(r"^[A-Za-z_][A-Za-z0-9_]*=", tok):
            idx += 1
            continue
        name = Path(tok).name.lower()
        if name.endswith(".exe"):
            name = name[:-4]
        return name
    return ""


def _extract_unquoted_redirect_targets(segment: str) -> set[str]:
    """Extract target file paths following unquoted `>` / `>>` redirections in a shell segment."""
    out: set[str] = set()
    in_single = False
    in_double = False
    unquoted_chars: List[str] = []
    i = 0
    while i < len(segment):
        ch = segment[i]
        if ch == "'" and not in_double:
            in_single = not in_single
            unquoted_chars.append(" ")
        elif ch == '"' and not in_single:
            in_double = not in_double
            unquoted_chars.append(" ")
        elif in_single or in_double:
            unquoted_chars.append(" ")
        else:
            unquoted_chars.append(ch)
        i += 1
    masked = "".join(unquoted_chars)
    for m in _UNQUOTED_REDIRECT_RE.finditer(masked):
        target = m.group(1).strip().strip("\"'")
        if target:
            out.add(target)
    return out


def _is_path_sensitive(path_str: str) -> bool:
    """Kiểm tra đường dẫn có rơi vào thư mục hệ thống nhạy cảm hay không (loại trừ /dev/null & NUL)."""
    cleaned = path_str.strip().strip("\"'").rstrip(")]},;")
    if not cleaned:
        return False
    posix_low = cleaned.replace("\\", "/").lower()
    if posix_low in ("/dev/null", "nul", "nul:"):
        return False

    normalized = cleaned.replace("/", "\\").lower() if "\\" in cleaned or ":" in cleaned else cleaned.lower()

    # Check Windows sensitive paths
    for pattern in SENSITIVE_SYSTEM_PATHS:
        if pattern.startswith("^[a-zA-Z]:\\\\"):
            clean_p = pattern[1:].replace("\\\\", "\\").lower()
            if normalized.startswith(clean_p) or re.search(pattern, cleaned, re.IGNORECASE):
                return True
        else:
            # POSIX sensitive paths
            posix_norm = cleaned.replace("\\", "/")
            if re.search(pattern, posix_norm):
                return True
    return False


def evaluate_command_policy(
    command: str,
    cwd: Optional[str] = None,
    workspace_root: Optional[str] = None,
) -> PolicyDecision:
    """Thẩm định chính sách an toàn cho lệnh shell.

    Args:
        command: Chuỗi lệnh shell cần kiểm tra.
        cwd: Thư mục thực thi hiện tại (nếu có).
        workspace_root: Thư mục gốc của workspace (nếu có).

    Returns:
        PolicyDecision gồm action (ALLOW/WARN/BLOCK), reason, command và matched_pattern.
    """
    cmd_clean = command.strip()
    if not cmd_clean:
        return PolicyDecision(action=PolicyAction.ALLOW, reason="Empty command", command=command)

    # 1. Thẩm định qua danh sách DESTRUCTIVE_SHELL_PATTERNS
    for pattern, reason, action in DESTRUCTIVE_SHELL_PATTERNS:
        match = re.search(pattern, cmd_clean)
        if match:
            return PolicyDecision(
                action=action,
                reason=reason,
                command=command,
                matched_pattern=pattern,
            )

    # 1b. Thẩm định SQL phá hoại CHỈ khi lệnh thuộc client CSDL (psql/mysql/sqlite3/...) hoặc câu SQL trần
    sub_commands = _split_shell_unquoted(cmd_clean, ("&&", "||", ";", "\n"))
    for sub_cmd in sub_commands:
        sub_clean = sub_cmd.strip()
        if not sub_clean:
            continue
        pipe_stages = _split_shell_unquoted(sub_clean, ("|",))
        stage_exes = [_extract_segment_executable(st) for st in pipe_stages if st.strip()]
        is_db_context = any(ex in DB_CLIENT_EXECUTABLES for ex in stage_exes) or bool(
            BARE_SQL_START_RE.match(sub_clean)
        )
        if is_db_context:
            for pattern, reason, action in DESTRUCTIVE_SQL_PATTERNS:
                if re.search(pattern, sub_clean):
                    return PolicyDecision(
                        action=action,
                        reason=reason,
                        command=command,
                        matched_pattern=pattern,
                    )

    # 2. Thẩm định lệnh tìm kiếm stream thiếu target path (nguy cơ treo STDIN)
    for sub_cmd in sub_commands:
        sub_clean = sub_cmd.strip()
        if not sub_clean:
            continue
        pipe_stages = _split_shell_unquoted(sub_clean, ("|",))
        first_stage = pipe_stages[0].strip() if pipe_stages else ""
        if _is_stream_search_missing_target_path(first_stage):
            return PolicyDecision(
                action=PolicyAction.WARN,
                reason="Lệnh tìm kiếm stream (rg/grep/findstr) thiếu đối số đường dẫn mục tiêu (cần thêm '.' hoặc đường dẫn cụ thể), có nguy cơ block trên STDIN.",
                command=command,
                matched_pattern="stream_search_missing_path",
            )

    # 3. Thẩm định truy cập hoặc phá hoại đường dẫn nhạy cảm theo từng phân đoạn lệnh (không dùng substring 'del '/'rm ')
    for sub_cmd in sub_commands:
        sub_clean = sub_cmd.strip()
        if not sub_clean:
            continue
        for stage in _split_shell_unquoted(sub_clean, ("|",)):
            stage_s = stage.strip()
            if not stage_s:
                continue
            seg_exe = _extract_segment_executable(stage_s)
            redir_targets = _extract_unquoted_redirect_targets(stage_s)
            stage_tokens = re.split(r"[\s\"'|;&=<>]+", stage_s)
            for token in stage_tokens:
                if not token:
                    continue
                if token.startswith("/") or re.match(r"^[a-zA-Z]:[\\/]", token):
                    if _is_path_sensitive(token):
                        is_write_or_delete = (seg_exe in WRITE_DELETE_EXECUTABLES) or (token in redir_targets)
                        if is_write_or_delete:
                            return PolicyDecision(
                                action=PolicyAction.BLOCK,
                                reason=f"Thao tác xóa/ghi trên đường dẫn hệ thống nhạy cảm: {token}",
                                command=command,
                                matched_pattern=token,
                            )
                        return PolicyDecision(
                            action=PolicyAction.WARN,
                            reason=f"Tham chiếu đường dẫn hệ thống nhạy cảm: {token}",
                            command=command,
                            matched_pattern=token,
                        )

    # 4. Kiểm tra cwd có nằm trong sensitive system path không
    if cwd and _is_path_sensitive(cwd):
        return PolicyDecision(
            action=PolicyAction.BLOCK,
            reason=f"Thực thi lệnh từ thư mục hệ thống nhạy cảm: {cwd}",
            command=command,
            matched_pattern=cwd,
        )

    return PolicyDecision(
        action=PolicyAction.ALLOW,
        reason="Lệnh nằm trong giới hạn an toàn",
        command=command,
    )


def is_command_safe(command: str) -> bool:
    """Hàm tiện ích nhanh kiểm tra lệnh có được phép thực thi (không bị BLOCK) hay không.

    Lệnh trả về True nếu là ALLOW hoặc WARN, trả về False nếu là BLOCK.
    """
    decision = evaluate_command_policy(command)
    return decision.action != PolicyAction.BLOCK


class PolicyInterceptor:
    """Stateful/OO facade wrapping hard command policy validation for hooks and runners."""

    def __init__(self, workspace_root: Optional[str] = None) -> None:
        self.workspace_root = workspace_root

    def evaluate(
        self,
        command: str,
        cwd: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> PolicyDecision:
        """Evaluate shell command against destructive, stream-STDIN, and sensitive-path policies."""
        return evaluate_command_policy(
            command,
            cwd=cwd,
            workspace_root=workspace_root or self.workspace_root,
        )

    def is_safe(
        self,
        command: str,
        cwd: Optional[str] = None,
        workspace_root: Optional[str] = None,
    ) -> bool:
        """Return True iff command is not BLOCKED by policy."""
        return self.evaluate(command, cwd=cwd, workspace_root=workspace_root).action != PolicyAction.BLOCK
