import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts._hook_common import (  # noqa: E402
    _should_defer_global_hook_to_workspace,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

IGNORED_MD_SEGMENTS = frozenset({"brain", ".brain", "scratch", "wiki", "memory"})


def _is_ignored_md_path(fpath: str) -> bool:
    norm = fpath.replace("\\", "/").lower()
    if norm.endswith("skill.md"):
        return True
    parts = [p for p in norm.split("/") if p]
    return any(part in IGNORED_MD_SEGMENTS for part in parts)


def _resolve_payload_cwd(payload: dict) -> Path:
    ws_paths = payload.get("workspacePaths")
    raw_base = payload.get("cwd") or (
        ws_paths[0] if isinstance(ws_paths, list) and ws_paths and ws_paths[0] else "."
    )
    try:
        return Path(str(raw_base)).resolve()
    except OSError:
        return Path(".").resolve()


def get_state_path(payload: dict) -> Path:
    art_dir = payload.get("artifactDirectoryPath") or ""
    if art_dir:
        base = Path(art_dir)
    else:
        base = _resolve_payload_cwd(payload) / ".agents" / ".state"
    base.mkdir(parents=True, exist_ok=True)
    conv_id = payload.get("conversationId") or "default"
    safe_id = "".join(c for c in conv_id if c.isalnum() or c in "-_")[:40] or "default"
    return base / f"gate_state_{safe_id}.json"


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8-sig"))
        except Exception:
            pass
    return {
        "dirty_code_files": [],
        "dirty_md_files": [],
        "needs_crawl_audit": False,
        "crawl_dirs": [],
        "gate_retries": 0,
    }


def main():
    raw = sys.stdin.read().strip()
    if not raw:
        print("{}")
        return

    try:
        payload = json.loads(raw)
    except Exception:
        print("{}")
        return

    if not isinstance(payload, dict) or _should_defer_global_hook_to_workspace(payload, __file__):
        print("{}")
        return

    tool_call = payload.get("toolCall") or {}
    name = (tool_call.get("name") or "").lower()
    args = tool_call.get("args") or {}

    base_cwd = _resolve_payload_cwd(payload)
    state_path = get_state_path(payload)
    state = load_state(state_path)

    if name in ("write_file", "edit_file"):
        fpath = args.get("Path") or args.get("path") or ""
        if fpath:
            p_obj = Path(str(fpath))
            resolved_fpath = str((p_obj if p_obj.is_absolute() else (base_cwd / p_obj)).resolve())
            low = resolved_fpath.lower()
            if low.endswith((".py", ".json")):
                if resolved_fpath not in state["dirty_code_files"]:
                    state["dirty_code_files"].append(resolved_fpath)
            elif low.endswith(".md") and not _is_ignored_md_path(resolved_fpath):
                if resolved_fpath not in state["dirty_md_files"]:
                    state["dirty_md_files"].append(resolved_fpath)

    elif name == "run_command":
        cmd = (args.get("CommandLine") or args.get("commandLine") or "").lower()
        if "crawl" in cmd and "verify_crawl_audit" not in cmd and "audit_crawl" not in cmd:
            state["needs_crawl_audit"] = True
            for d in base_cwd.glob("*_crawled"):
                resolved_d = str(d.resolve())
                if d.is_dir() and resolved_d not in state["crawl_dirs"]:
                    state["crawl_dirs"].append(resolved_d)

    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print("{}")


if __name__ == "__main__":
    main()
