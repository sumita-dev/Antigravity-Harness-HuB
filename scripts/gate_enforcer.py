import hashlib
import json
import sys
from pathlib import Path

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from audit_code import audit_code_files  # noqa: E402
from audit_crawl import audit_crawl_dir  # noqa: E402
from audit_markdown import audit_markdown_files  # noqa: E402
from gate_tracker import get_state_path, load_state  # noqa: E402
from scripts._hook_common import (  # noqa: E402
    _should_defer_global_hook_to_workspace,
    reconfigure_utf8_stdio,
)

reconfigure_utf8_stdio()

MAX_GATE_RETRIES = 2
ALLOW_JSON = json.dumps({"decision": "allow"})


def _compute_dirty_files_sig(state: dict) -> str:
    items: list[str] = []
    tracked = list(state.get("dirty_code_files") or []) + list(state.get("dirty_md_files") or [])
    for raw_p in sorted(set(tracked)):
        p = Path(raw_p)
        if p.is_file():
            try:
                st = p.stat()
                digest = hashlib.sha256(p.read_bytes()).hexdigest()[:16]
                items.append(f"{p}:{st.st_mtime_ns}:{st.st_size}:{digest}")
            except OSError:
                items.append(f"{p}:unreadable")
        else:
            items.append(f"{p}:missing")
    if state.get("needs_crawl_audit"):
        for d in sorted(set(state.get("crawl_dirs") or [])):
            items.append(f"crawl:{d}")
    return "|".join(items)


def _run_enforcer() -> None:
    raw = sys.stdin.read().strip()
    if not raw:
        print(ALLOW_JSON)
        return

    try:
        payload = json.loads(raw)
    except Exception:
        print(ALLOW_JSON)
        return

    if not isinstance(payload, dict) or _should_defer_global_hook_to_workspace(payload, __file__):
        print(ALLOW_JSON)
        return

    if payload.get("fullyIdle") is False:
        print(ALLOW_JSON)
        return

    reason_stop = payload.get("terminationReason") or "NO_TOOL_CALL"
    if reason_stop != "NO_TOOL_CALL":
        print(ALLOW_JSON)
        return

    has_explicit_exec_num = "executionNum" in payload and payload.get("executionNum") is not None
    try:
        execution_num = int(payload.get("executionNum") or 0)
    except (TypeError, ValueError):
        execution_num = 0

    if payload.get("continuationActive") is True and execution_num >= MAX_GATE_RETRIES:
        print(ALLOW_JSON)
        return

    state_path = get_state_path(payload)
    if not state_path.exists():
        print(ALLOW_JSON)
        return

    state = load_state(state_path)
    dirty_sig = _compute_dirty_files_sig(state)
    stop_event_sig = f"exec={execution_num}|dirty={dirty_sig}" if has_explicit_exec_num else ""

    # Idempotent Stop-event deduplication when two Stop hooks run back-to-back on the exact same Stop event
    if (
        stop_event_sig
        and state.get("last_stop_event_sig") == stop_event_sig
        and isinstance(state.get("last_stop_decision"), dict)
    ):
        print(json.dumps(state["last_stop_decision"], ensure_ascii=False))
        return

    if state.get("gate_retries", 0) >= MAX_GATE_RETRIES:
        # Circuit breaker: prevent infinite loop AND clear stale dirty flags so next turn is not blocked
        allow_out = {"decision": "allow"}
        state["dirty_code_files"] = []
        state["dirty_md_files"] = []
        state["needs_crawl_audit"] = False
        state["crawl_dirs"] = []
        state["gate_retries"] = 0
        state["last_stop_event_sig"] = stop_event_sig
        state["last_stop_decision"] = allow_out
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(ALLOW_JSON)
        return

    all_errors: list[str] = []

    if state.get("dirty_code_files"):
        all_errors.extend(audit_code_files(state["dirty_code_files"]))

    if state.get("dirty_md_files"):
        all_errors.extend(audit_markdown_files(state["dirty_md_files"]))

    if state.get("needs_crawl_audit"):
        for d in state.get("crawl_dirs", []):
            all_errors.extend(audit_crawl_dir(Path(d)))

    if all_errors:
        state["gate_retries"] = state.get("gate_retries", 0) + 1
        summary = "\n".join(all_errors[:10])
        out = {
            "decision": "continue",
            "reason": (
                f"[UNIVERSAL HARD GATE BLOCKED - Attempt {state['gate_retries']}/{MAX_GATE_RETRIES}]\n"
                f"Phát hiện lỗi chưa đạt chuẩn trước khi hoàn tất:\n{summary}\n"
                "Hãy sửa triệt để các lỗi trên rồi mới kết thúc."
            ),
        }
        state["last_stop_event_sig"] = stop_event_sig
        state["last_stop_decision"] = out
        state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps(out, ensure_ascii=False))
        return

    # Clear dirty flags when all gates pass
    allow_out = {"decision": "allow"}
    state["dirty_code_files"] = []
    state["dirty_md_files"] = []
    state["needs_crawl_audit"] = False
    state["crawl_dirs"] = []
    state["gate_retries"] = 0
    state["last_stop_event_sig"] = stop_event_sig
    state["last_stop_decision"] = allow_out
    state_path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
    print(ALLOW_JSON)


def main():
    try:
        _run_enforcer()
    except Exception:
        print(ALLOW_JSON)


if __name__ == "__main__":
    main()
