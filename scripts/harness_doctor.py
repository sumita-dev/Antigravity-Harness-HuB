#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scripts/harness_doctor.py

Hệ thống Bác Sĩ Nội Trú tự chẩn đoán & tự động đề xuất hướng fix
(Harness Doctor & Self-Healing Engine) cho Antigravity Harness Hub.

Vận hành 5 Trụ Cột Tự Chẩn Đoán & Tự Chữa Lành:
1. Rules & Context Budget:
   - Kiểm tra dung lượng GEMINI.md (trần 24KB) và configs/global_gemini.md (trần 8KB).
   - Kiểm tra .agents/skills.json (bắt buộc rỗng {"entries": []} chống double loading).
   - Mã lỗi: ERR_CTX_OVERBUDGET, ERR_DOUBLE_LOADING.
2. Skills & Composition Integrity:
   - Chạy kiểm định lint từ scripts/lint_harness_skills.py.
   - Kiểm tra chu trình phụ thuộc lặp (cyclic dependencies).
   - Kiểm tra trần ngân sách phối hợp kỹ năng (skill_composition trong configs/harness_config.json).
   - Mã lỗi: ERR_SKILL_LINT, ERR_SKILL_CYCLE.
3. Anti-Hallucination & Evidence Watchdog:
   - Tích hợp trực tiếp module harness/validators/hallucination_detector.py.
   - Quét đường dẫn file vật lý (verify_file_paths), từ ngữ võ đoán (detect_speculative_language),
     và chứng thực log thực thi exit code 0 (verify_execution_claims).
   - Mã lỗi: ERR_HALLUCINATION_PATH, ERR_HALLUCINATION_SPECULATION.
4. Workflow Checkpoint & Circuit Breaker State:
   - Quét .brain/app_workflows và .brain/marketing_workflows.
   - Phát hiện task bị bế tắc / reject_counts chạm trần (>= 2) mà chưa ESCALATED.
   - Phát hiện và dọn dẹp các file khóa mồ côi (*.lock).
   - Mã lỗi: ERR_WORKFLOW_STUCK, ERR_ORPHAN_LOCK.
5. Process & Storage Hygiene:
   - Kiểm tra dung lượng thư mục .sessions/ (cảnh báo > 500MB).
   - Quét tiến trình mồ côi (WINWORD.EXE, EXCEL.EXE treo modal, headless test shells).
   - Mã lỗi: WARN_STORAGE_SESSIONS, WARN_ORPHAN_PROCESS.

Cơ chế Tự Sửa Lỗi (--fix):
   - Tự động xóa file .lock mồ côi.
   - Tự động reset .agents/skills.json về {"entries": []}.
   - Tự động dọn dẹp tiến trình COM mồ côi qua safe_com_runner.cleanup_com_processes().
   - Xuất đơn thuốc khuyến nghị chạy các lệnh tương ứng (switch-profile.ps1, cắt tỉa văn bản...).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Set, Tuple

# Đảm bảo UTF-8 cho Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

# Thêm repo root vào sys.path nếu cần
REPO_ROOT = Path(__file__).resolve().parent.parent
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from harness.validators.hallucination_detector import (
    detect_speculative_language,
    verify_execution_claims,
    verify_file_paths,
)

# Giới hạn dung lượng theo quy chuẩn kiến trúc
MAX_GEMINI_BYTES = 24_000          # 24,000 bytes (Google Antigravity 2.0 per-file cap)
MAX_GLOBAL_GEMINI_BYTES = 8 * 1024  # 8,192 bytes
MAX_LEARNED_RULES_BYTES = 24_000    # 24,000 bytes (trần learned_code_rules.md toàn cục)
MAX_SESSIONS_BYTES = 500 * 1024 * 1024  # 524,288,000 bytes (~500MB)
WARN_SESSIONS_BYTES = 400 * 1024 * 1024  # 419,430,400 bytes (~400MB = 80% ngưỡng)
UTF8_BOM = b"\xef\xbb\xbf"
GROUPED_HOOK_EVENTS = frozenset({"PreToolUse", "PostToolUse"})

DEFAULT_ALWAYS_ON_WARN_CHARS = 48_000
DEFAULT_ALWAYS_ON_ERROR_CHARS = 100_000
ANTIGRAVITY_HOOK_EVENTS = frozenset({
    "PreInvocation",
    "PostInvocation",
    "Stop",
    "PreToolUse",
    "PostToolUse",
    "UserPromptSubmit",
})
SKILL_SCRIPT_REF_PATTERN = re.compile(
    r"(?:plugins/[A-Za-z0-9_.\-]+/skills/[A-Za-z0-9_.\-]+/|skills/[A-Za-z0-9_.\-]+/|\./)?scripts/[A-Za-z0-9_.\-/]+\.py"
)
HOOK_PYTHON_CMD_PATTERN = re.compile(
    r"^\s*(?:python3?|py)\s+(?:-[A-Za-z0-9_]+\s+)*['\"]?([A-Za-z0-9_.\-/\\]+\.py)['\"]?(?:\s|$)"
)
SKILL_SCRIPT_PLACEHOLDERS = ("<", ">", "{", "}", "path/to/", "foo.py", "bar.py", "example.py")

FRONTMATTER_PATTERN = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)


@dataclass
class DoctorIssue:
    """Đại diện cho một vấn đề được phát hiện bởi Bác Sĩ Nội Trú."""
    code: str
    severity: str  # "ERROR" hoặc "WARN"
    pillar: str
    message: str
    remediation: str
    auto_fixable: bool = False
    fixed: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class DoctorReport:
    """Báo cáo tổng hợp từ Bác Sĩ Nội Trú."""
    healthy: bool
    issues: List[DoctorIssue] = field(default_factory=list)
    fixed_count: int = 0
    checks_run: int = 0
    repo_root: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "healthy": self.healthy,
            "checks_run": self.checks_run,
            "fixed_count": self.fixed_count,
            "issue_count": len(self.issues),
            "errors": sum(1 for i in self.issues if i.severity == "ERROR" and not i.fixed),
            "warnings": sum(1 for i in self.issues if i.severity == "WARN" and not i.fixed),
            "repo_root": self.repo_root,
            "issues": [i.to_dict() for i in self.issues],
        }


class HarnessDoctor:
    """Lớp điều phối Bác Sĩ Nội Trú và Cỗ Máy Tự Sửa Lỗi (Self-Healing Engine)."""

    def __init__(
        self,
        repo_root: Optional[Union[str, Path]] = None,
        auto_fix: bool = False,
        verbose: bool = False,
        target_file: Optional[Union[str, Path]] = None,
        global_config_dir: Optional[Union[str, Path]] = None,
    ):
        self.repo_root = Path(repo_root or REPO_ROOT).resolve()
        self.auto_fix = auto_fix
        self.verbose = verbose
        self.target_file = Path(target_file).resolve() if target_file else None
        if global_config_dir is not None:
            self.global_config_dir: Optional[Path] = Path(global_config_dir).resolve()
        elif os.environ.get("ANTIGRAVITY_GLOBAL_CONFIG_DIR"):
            self.global_config_dir = Path(os.environ["ANTIGRAVITY_GLOBAL_CONFIG_DIR"]).resolve()
        elif self.repo_root == REPO_ROOT.resolve():
            self.global_config_dir = Path.home() / ".gemini" / "config"
        else:
            self.global_config_dir = None

    def get_directory_size(self, path: Path) -> int:
        """Tính tổng dung lượng (bytes) của một thư mục."""
        try:
            return sum(f.stat().st_size for f in path.rglob("*") if f.is_file())
        except Exception:
            return 0

    def run(self) -> DoctorReport:
        """Thực thi toàn bộ 5 trụ cột chẩn đoán và tự sửa lỗi nếu được bật."""
        issues: List[DoctorIssue] = []
        checks_run = 0

        # Trụ cột 1: Rules & Context Budget
        p1_issues = self.check_pillar_1_rules()
        issues.extend(p1_issues)
        checks_run += 1

        # Trụ cột 2: Skills & Composition Integrity
        p2_issues = self.check_pillar_2_skills()
        issues.extend(p2_issues)
        checks_run += 1

        # Trụ cột 3: Anti-Hallucination & Evidence Watchdog
        p3_issues = self.check_pillar_3_hallucination()
        issues.extend(p3_issues)
        checks_run += 1

        # Trụ cột 4: Workflow Checkpoint & Circuit Breaker State
        p4_issues = self.check_pillar_4_workflows()
        issues.extend(p4_issues)
        checks_run += 1

        # Trụ cột 5: Process & Storage Hygiene
        p5_issues = self.check_pillar_5_hygiene()
        issues.extend(p5_issues)
        checks_run += 1

        fixed_count = 0
        if self.auto_fix:
            fixed_count = self.apply_fixes(issues)

        # Trạng thái healthy nếu không còn lỗi ERROR chưa sửa
        unresolved_errors = [i for i in issues if i.severity == "ERROR" and not i.fixed]
        healthy = len(unresolved_errors) == 0

        return DoctorReport(
            healthy=healthy,
            issues=issues,
            fixed_count=fixed_count,
            checks_run=checks_run,
            repo_root=str(self.repo_root),
        )

    # =========================================================================
    # TRỤ CỘT 1: RULES & CONTEXT BUDGET
    # =========================================================================
    def check_pillar_1_rules(self) -> List[DoctorIssue]:
        """Kiểm tra trần ngân sách context và chống double loading skills."""
        issues: List[DoctorIssue] = []
        pillar = "Pillar 1: Rules & Context Budget"

        # 1.1 Kiểm tra GEMINI.md
        gemini_path = self.repo_root / "GEMINI.md"
        if gemini_path.exists():
            size = gemini_path.stat().st_size
            if size > MAX_GEMINI_BYTES:
                issues.append(
                    DoctorIssue(
                        code="ERR_CTX_OVERBUDGET",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Dung lượng GEMINI.md ({size} bytes) vượt trần ngân sách {MAX_GEMINI_BYTES} bytes (24KB).",
                        remediation="Cắt gọt Always-on context trong GEMINI.md; chuyển bớt chi tiết sang Skills hoặc SubAgents.",
                        auto_fixable=False,
                    )
                )

        # 1.2 Kiểm tra configs/global_gemini.md
        global_gemini_path = self.repo_root / "configs" / "global_gemini.md"
        if global_gemini_path.exists():
            size = global_gemini_path.stat().st_size
            if size > MAX_GLOBAL_GEMINI_BYTES:
                issues.append(
                    DoctorIssue(
                        code="ERR_CTX_OVERBUDGET",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Dung lượng configs/global_gemini.md ({size} bytes) vượt trần {MAX_GLOBAL_GEMINI_BYTES} bytes (8KB).",
                        remediation="Cắt tỉa configs/global_gemini.md về dưới ngưỡng 8KB.",
                        auto_fixable=False,
                    )
                )

        # 1.3 Kiểm tra .agents/skills.json (chống double loading)
        skills_json_path = self.repo_root / ".agents" / "skills.json"
        if skills_json_path.exists():
            try:
                content = skills_json_path.read_text(encoding="utf-8")
                data = json.loads(content)
                entries = data.get("entries") if isinstance(data, dict) else None
                if entries != []:
                    issues.append(
                        DoctorIssue(
                            code="ERR_DOUBLE_LOADING",
                            severity="ERROR",
                            pillar=pillar,
                            message=".agents/skills.json không rỗng, gây nguy cơ double loading kỹ năng khi đã nạp qua plugins.json.",
                            remediation="Reset .agents/skills.json về rỗng: {\"entries\": []}.",
                            auto_fixable=True,
                        )
                    )
            except Exception as exc:
                issues.append(
                    DoctorIssue(
                        code="ERR_DOUBLE_LOADING",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Không thể đọc hoặc parse .agents/skills.json: {exc}",
                        remediation="Khôi phục .agents/skills.json về chuẩn: {\"entries\": []}.",
                        auto_fixable=True,
                    )
                )

        # 1.4 Kiểm tra tổng dung lượng always_on (GEMINI.md + global_gemini.md + rules/*.md)
        total_always_on, breakdown = self._measure_always_on_chars()
        warn_max, err_max = self._load_always_on_thresholds()
        if total_always_on > err_max:
            issues.append(
                DoctorIssue(
                    code="ERR_ALWAYS_ON_OVERBUDGET",
                    severity="ERROR",
                    pillar=pillar,
                    message=(
                        f"Tổng dung lượng always_on ({total_always_on:,} chars) vượt ngưỡng lỗi cứng "
                        f"{err_max:,} chars ({len(breakdown)} files)."
                    ),
                    remediation="Cắt gọt GEMINI.md, configs/global_gemini.md hoặc rules/*.md; chuyển bớt sang Skills.",
                    auto_fixable=False,
                )
            )
        elif total_always_on > warn_max:
            issues.append(
                DoctorIssue(
                    code="WARN_ALWAYS_ON_OVERBUDGET",
                    severity="WARN",
                    pillar=pillar,
                    message=(
                        f"Tổng dung lượng always_on ({total_always_on:,} chars) vượt ngưỡng cảnh báo "
                        f"{warn_max:,} chars ({len(breakdown)} files)."
                    ),
                    remediation="Cân nhắc cắt tỉa bớt rules/*.md hoặc chuyển sang Skills on-demand.",
                    auto_fixable=False,
                )
            )

        # 1.5 Validate JSON schema của hooks.json & .agents/hooks.json
        issues.extend(self._validate_hooks_file(self.repo_root / "hooks.json", pillar))
        issues.extend(self._validate_hooks_file(self.repo_root / ".agents" / "hooks.json", pillar))

        # 1.6 Cảnh báo/lỗi nếu thư mục legacy .agent/ vẫn còn tồn tại (nguy cơ nhân đôi hooks)
        legacy_agent_dir = self.repo_root / ".agent"
        if legacy_agent_dir.is_dir():
            issues.append(
                DoctorIssue(
                    code="ERR_LEGACY_AGENT_DIR",
                    severity="ERROR",
                    pillar=pillar,
                    message="Thư mục legacy '.agent/' vẫn còn tồn tại song song với '.agents/', gây nguy cơ nhân đôi hooks/skills.",
                    remediation="Xóa hoàn toàn thư mục '.agent/' và chỉ giữ '.agents/' làm nguồn sự thật duy nhất.",
                    auto_fixable=False,
                )
            )

        # 1.7 Kiểm tra global learned_code_rules.md chống context poisoning & overbudget
        if self.global_config_dir is not None:
            learned_rules = self.global_config_dir / "rules" / "learned_code_rules.md"
            if learned_rules.is_file():
                try:
                    raw_bytes = learned_rules.stat().st_size
                    if raw_bytes > MAX_LEARNED_RULES_BYTES:
                        issues.append(
                            DoctorIssue(
                                code="WARN_GLOBAL_RULES_OVERBUDGET",
                                severity="WARN",
                                pillar=pillar,
                                message=(
                                    f"Tệp toàn cục learned_code_rules.md ({raw_bytes:,} bytes) vượt trần "
                                    f"{MAX_LEARNED_RULES_BYTES:,} bytes."
                                ),
                                remediation="Dọn dẹp/archive learned_code_rules.md và chỉ promote các rule tinh gọn qua --promote.",
                                auto_fixable=False,
                            )
                        )
                    rule_text = learned_rules.read_text(encoding="utf-8", errors="ignore")
                    if "<SYSTEM_MESSAGE>" in rule_text:
                        issues.append(
                            DoctorIssue(
                                code="ERR_GLOBAL_RULES_POISONED",
                                severity="ERROR",
                                pillar=pillar,
                                message="Phát hiện thẻ '<SYSTEM_MESSAGE>' bị nhiễm độc trong learned_code_rules.md toàn cục.",
                                remediation="Xóa/backup learned_code_rules.md và chạy lại install-global.ps1 để làm sạch.",
                                auto_fixable=False,
                            )
                        )
                except OSError:
                    pass

        return issues

    def _measure_always_on_chars(self) -> Tuple[int, Dict[str, int]]:
        """Đo tổng số ký tự always-on (GEMINI.md + configs/global_gemini.md + rules/*.md)."""
        targets: List[Path] = [
            self.repo_root / "GEMINI.md",
            self.repo_root / "configs" / "global_gemini.md",
        ]
        rules_dir = self.repo_root / "rules"
        if rules_dir.is_dir():
            targets.extend(sorted(rules_dir.glob("*.md")))

        parts: List[str] = []
        breakdown: Dict[str, int] = {}
        for path in targets:
            if not path.is_file():
                continue
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            rel = path.relative_to(self.repo_root).as_posix()
            parts.append(text)
            breakdown[rel] = len(text)

        total = len("\n\n".join(parts)) if parts else 0
        return total, breakdown

    def _load_always_on_thresholds(self) -> Tuple[int, int]:
        """Đọc ngưỡng always_on_warn_max / always_on_max từ configs/harness_config.json."""
        warn_max = DEFAULT_ALWAYS_ON_WARN_CHARS
        err_max = DEFAULT_ALWAYS_ON_ERROR_CHARS
        config_path = self.repo_root / "configs" / "harness_config.json"
        if not config_path.is_file():
            return warn_max, err_max
        try:
            cfg = json.loads(config_path.read_text(encoding="utf-8-sig"))
        except Exception:
            return warn_max, err_max
        if not isinstance(cfg, dict):
            return warn_max, err_max

        raw_warn = cfg.get("always_on_warn_max")
        if not isinstance(raw_warn, bool) and isinstance(raw_warn, int) and raw_warn > 0:
            warn_max = raw_warn

        raw_err = cfg.get("always_on_max")
        if not isinstance(raw_err, bool) and isinstance(raw_err, int) and raw_err > 0:
            err_max = raw_err

        return warn_max, err_max

    def _validate_hooks_file(self, hooks_path: Path, pillar: str) -> List[DoctorIssue]:
        """Validate schema Antigravity 2.0 cho hooks.json / .agents/hooks.json (read-only)."""
        if not hooks_path.exists():
            return []

        issues: List[DoctorIssue] = []
        rel = hooks_path.relative_to(self.repo_root).as_posix()
        try:
            data = json.loads(hooks_path.read_text(encoding="utf-8-sig"))
        except Exception as exc:
            issues.append(
                DoctorIssue(
                    code="ERR_HOOK_SCHEMA",
                    severity="ERROR",
                    pillar=pillar,
                    message=f"Không thể parse JSON trong {rel}: {exc}",
                    remediation=f"Sửa cú pháp JSON hợp lệ cho {rel}.",
                    auto_fixable=False,
                )
            )
            return issues

        if not isinstance(data, dict) or not data:
            issues.append(
                DoctorIssue(
                    code="ERR_HOOK_SCHEMA",
                    severity="ERROR",
                    pillar=pillar,
                    message=f"{rel} phải là JSON object không rỗng theo schema <namespace>.<Event>[].",
                    remediation=f"Cập nhật {rel} về object chứa ít nhất một namespace hook.",
                    auto_fixable=False,
                )
            )
            return issues

        for ns, events in data.items():
            if not isinstance(events, dict):
                issues.append(
                    DoctorIssue(
                        code="ERR_HOOK_SCHEMA",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"{rel}: namespace '{ns}' phải là object ánh xạ <Event> -> list.",
                        remediation=f"Sửa '{ns}' trong {rel} thành object chứa các event hook.",
                        auto_fixable=False,
                    )
                )
                continue

            for event_name, entries in events.items():
                if event_name not in ANTIGRAVITY_HOOK_EVENTS:
                    issues.append(
                        DoctorIssue(
                            code="WARN_HOOK_EVENT",
                            severity="WARN",
                            pillar=pillar,
                            message=(
                                f"{rel}: event '{ns}.{event_name}' nằm ngoài tập chuẩn "
                                f"{sorted(ANTIGRAVITY_HOOK_EVENTS)}."
                            ),
                            remediation=f"Kiểm tra lại tên event '{event_name}' trong {rel}.",
                            auto_fixable=False,
                        )
                    )

                if not isinstance(entries, list):
                    issues.append(
                        DoctorIssue(
                            code="ERR_HOOK_SCHEMA",
                            severity="ERROR",
                            pillar=pillar,
                            message=f"{rel}: '{ns}.{event_name}' phải là danh sách (list) các hook object.",
                            remediation=f"Đổi '{ns}.{event_name}' trong {rel} thành mảng [].",
                            auto_fixable=False,
                        )
                    )
                    continue

                def _validate_command_item(item: Any, loc: str) -> None:
                    if not isinstance(item, dict):
                        issues.append(
                            DoctorIssue(
                                code="ERR_HOOK_SCHEMA",
                                severity="ERROR",
                                pillar=pillar,
                                message=f"{loc}: phần tử hook phải là object.",
                                remediation=f"Sửa phần tử hook tại {loc} thành object hợp lệ.",
                                auto_fixable=False,
                            )
                        )
                        return

                    if item.get("type") != "command":
                        issues.append(
                            DoctorIssue(
                                code="ERR_HOOK_SCHEMA",
                                severity="ERROR",
                                pillar=pillar,
                                message=f"{loc}: trường 'type' phải là 'command' (nhận được {item.get('type')!r}).",
                                remediation=f"Đặt \"type\": \"command\" tại {loc}.",
                                auto_fixable=False,
                            )
                        )

                    cmd = item.get("command")
                    if not isinstance(cmd, str) or not cmd.strip():
                        issues.append(
                            DoctorIssue(
                                code="ERR_HOOK_SCHEMA",
                                severity="ERROR",
                                pillar=pillar,
                                message=f"{loc}: thiếu hoặc rỗng trường 'command'.",
                                remediation=f"Bổ sung lệnh thực thi hợp lệ cho 'command' tại {loc}.",
                                auto_fixable=False,
                            )
                        )
                    else:
                        match = HOOK_PYTHON_CMD_PATTERN.match(cmd.strip())
                        if match:
                            script_rel = match.group(1).replace("\\", "/")
                            if script_rel.startswith("./"):
                                script_rel = script_rel[2:]
                            candidate_from_cwd = (hooks_path.parent / script_rel).resolve()
                            if not candidate_from_cwd.is_file():
                                issues.append(
                                    DoctorIssue(
                                        code="ERR_HOOK_SCHEMA",
                                        severity="ERROR",
                                        pillar=pillar,
                                        message=(
                                            f"{loc}: hook command tham chiếu script không tồn tại từ CWD "
                                            f"'{hooks_path.parent.relative_to(self.repo_root).as_posix() or '.'}': {script_rel}."
                                        ),
                                        remediation=f"Sửa đường dẫn tương đối theo thư mục chứa {rel} (vd: '../scripts/...') hoặc tạo script tương ứng.",
                                        auto_fixable=False,
                                    )
                                )

                    if "timeout" in item:
                        timeout = item["timeout"]
                        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                            issues.append(
                                DoctorIssue(
                                    code="ERR_HOOK_SCHEMA",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=f"{loc}: trường 'timeout' phải là số > 0 (nhận được {timeout!r}).",
                                    remediation=f"Đặt 'timeout' thành số dương (giây) tại {loc}.",
                                    auto_fixable=False,
                                )
                            )

                for idx, item in enumerate(entries):
                    loc = f"{rel} ({ns}.{event_name}[{idx}])"
                    if event_name in GROUPED_HOOK_EVENTS:
                        if not isinstance(item, dict) or not isinstance(item.get("hooks"), list):
                            issues.append(
                                DoctorIssue(
                                    code="ERR_HOOK_SCHEMA",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=(
                                        f"{loc}: event '{event_name}' bắt buộc dùng schema nhóm "
                                        "{'matcher': '...', 'hooks': [...]} (không dùng cấu trúc phẳng)."
                                    ),
                                    remediation=f"Bọc hook của {event_name} trong object có khóa 'matcher' và mảng 'hooks'.",
                                    auto_fixable=False,
                                )
                            )
                            continue
                        for h_idx, sub_item in enumerate(item["hooks"]):
                            _validate_command_item(sub_item, f"{loc}.hooks[{h_idx}]")
                    elif isinstance(item, dict) and isinstance(item.get("hooks"), list):
                        for h_idx, sub_item in enumerate(item["hooks"]):
                            _validate_command_item(sub_item, f"{loc}.hooks[{h_idx}]")
                    else:
                        _validate_command_item(item, loc)

        return issues

    # =========================================================================
    # TRỤ CỘT 2: SKILLS & COMPOSITION INTEGRITY
    # =========================================================================
    def check_pillar_2_skills(self) -> List[DoctorIssue]:
        """Kiểm định lint kỹ năng, chu trình phụ thuộc và composition budget."""
        issues: List[DoctorIssue] = []
        pillar = "Pillar 2: Skills & Composition Integrity"

        # 2.1 Chạy lint từ scripts/lint_harness_skills.py
        try:
            from scripts.lint_harness_skills import lint
            lint_errors = lint(self.repo_root)
            for err in lint_errors:
                issues.append(
                    DoctorIssue(
                        code="ERR_SKILL_LINT",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Lỗi kiểm định kỹ năng: {err}",
                        remediation="Sửa lỗi frontmatter, đường dẫn tham chiếu hoặc routing trong configs/harness_config.json.",
                        auto_fixable=False,
                    )
                )
        except Exception as exc:
            issues.append(
                DoctorIssue(
                    code="ERR_SKILL_LINT",
                    severity="ERROR",
                    pillar=pillar,
                    message=f"Không thể chạy lint_harness_skills: {exc}",
                    remediation="Kiểm tra script scripts/lint_harness_skills.py và môi trường Python.",
                    auto_fixable=False,
                )
            )

        # 2.2 Đọc toàn bộ skills và kiểm tra Cyclic Dependencies
        import yaml
        skill_files = sorted((self.repo_root / "plugins").rglob("SKILL.md"))
        skills_deps: Dict[str, List[str]] = {}
        skill_char_sizes: Dict[str, int] = {}

        for sf in skill_files:
            try:
                txt = sf.read_text(encoding="utf-8")
                m = FRONTMATTER_PATTERN.match(txt)
                if not m:
                    continue
                meta = yaml.safe_load(m.group(1)) or {}
                name = meta.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                deps = meta.get("dependencies", [])
                if isinstance(deps, list):
                    skills_deps[name] = [d for d in deps if isinstance(d, str)]
                else:
                    skills_deps[name] = []
                skill_char_sizes[name] = len(txt)
            except Exception:
                continue

        # Phát hiện cycle bằng DFS
        visited: Dict[str, int] = {}  # 0: unvisited, 1: visiting, 2: visited
        cycle_detected: Optional[List[str]] = None

        def dfs(node: str, path: List[str]) -> Optional[List[str]]:
            visited[node] = 1
            for neighbor in skills_deps.get(node, []):
                if neighbor not in skills_deps:
                    continue
                if visited.get(neighbor) == 1:
                    idx = path.index(neighbor) if neighbor in path else 0
                    return path[idx:] + [neighbor]
                elif visited.get(neighbor) != 2:
                    c = dfs(neighbor, path + [neighbor])
                    if c:
                        return c
            visited[node] = 2
            return None

        for s_name in skills_deps:
            if visited.get(s_name) != 2:
                cycle_detected = dfs(s_name, [s_name])
                if cycle_detected:
                    break

        if cycle_detected:
            cycle_str = " -> ".join(cycle_detected)
            issues.append(
                DoctorIssue(
                    code="ERR_SKILL_CYCLE",
                    severity="ERROR",
                    pillar=pillar,
                    message=f"Phát hiện chu trình phụ thuộc lặp giữa các kỹ năng: {cycle_str}",
                    remediation=f"Cắt đứt phụ thuộc vòng lặp giữa {cycle_str}.",
                    auto_fixable=False,
                )
            )

        # 2.3 Kiểm tra composition budget trong configs/harness_config.json
        config_path = self.repo_root / "configs" / "harness_config.json"
        if config_path.exists():
            try:
                cfg = json.loads(config_path.read_text(encoding="utf-8"))
                comp = cfg.get("skill_composition", {})
                max_skills = comp.get("max_skills", 8)
                max_chars = comp.get("max_chars", 72000)

                for category, groups in comp.items():
                    if not isinstance(groups, dict):
                        continue
                    for group_name, skill_list in groups.items():
                        if not isinstance(skill_list, list):
                            continue
                        if len(skill_list) > max_skills:
                            issues.append(
                                DoctorIssue(
                                    code="ERR_SKILL_LINT",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=(
                                        f"Nhóm cấu thành kỹ năng '{category}.{group_name}' có {len(skill_list)} skills, "
                                        f"vượt ngưỡng max_skills={max_skills}."
                                    ),
                                    remediation=f"Giảm số lượng kỹ năng nạp đồng thời trong '{category}.{group_name}'.",
                                    auto_fixable=False,
                                )
                            )
                        # Tính tổng số ký tự
                        total_chars = sum(skill_char_sizes.get(sk, 0) for sk in skill_list)
                        if total_chars > max_chars:
                            issues.append(
                                DoctorIssue(
                                    code="ERR_SKILL_LINT",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=(
                                        f"Tổng dung lượng ký tự nhóm '{category}.{group_name}' là {total_chars} chars, "
                                        f"vượt ngưỡng max_chars={max_chars}."
                                    ),
                                    remediation=f"Cắt tỉa nội dung hoặc giảm bớt skills trong '{category}.{group_name}'.",
                                    auto_fixable=False,
                                )
                            )
            except Exception as exc:
                issues.append(
                    DoctorIssue(
                        code="ERR_SKILL_LINT",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Lỗi đọc skill_composition trong harness_config.json: {exc}",
                        remediation="Đảm bảo configs/harness_config.json có định dạng JSON hợp lệ.",
                        auto_fixable=False,
                    )
                )

        # 2.4 Kiểm tra tham chiếu scripts/*.py trong SKILL.md
        issues.extend(self._check_skill_script_refs(pillar))

        # 2.5 Kiểm tra cú pháp Python (compile) cho các script
        issues.extend(self._check_python_scripts_compile(pillar))

        # 2.6 Kiểm tra UTF-8 BOM trên plugins/**/plugin.json và mcp_config.json
        plugins_dir = self.repo_root / "plugins"
        if plugins_dir.is_dir():
            for json_name in ("plugin.json", "mcp_config.json"):
                for jp in sorted(plugins_dir.rglob(json_name)):
                    if "node_modules" in jp.parts:
                        continue
                    try:
                        if jp.read_bytes().startswith(UTF8_BOM):
                            rel_jp = jp.relative_to(self.repo_root).as_posix()
                            issues.append(
                                DoctorIssue(
                                    code="ERR_JSON_BOM",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=f"Tệp JSON cấu hình {rel_jp} chứa UTF-8 BOM (EF BB BF) gây lỗi parser.",
                                    remediation=f"Ghi lại {rel_jp} chuẩn UTF-8 không BOM.",
                                    auto_fixable=False,
                                )
                            )
                    except OSError:
                        continue

        return issues

    def _check_skill_script_refs(self, pillar: str) -> List[DoctorIssue]:
        """Quét SKILL.md trong plugins/ và skills/ kiểm tra tham chiếu scripts/*.py tồn tại."""
        issues: List[DoctorIssue] = []
        skill_files: List[Path] = []
        for root_name in ("plugins", "skills"):
            root_dir = self.repo_root / root_name
            if not root_dir.is_dir():
                continue
            for sf in root_dir.rglob("SKILL.md"):
                if "node_modules" in sf.parts:
                    continue
                skill_files.append(sf)

        for sf in sorted(skill_files):
            try:
                text = sf.read_text(encoding="utf-8-sig", errors="replace")
            except OSError:
                continue

            seen_refs: Set[str] = set()
            skill_rel = sf.relative_to(self.repo_root).as_posix()
            for match in SKILL_SCRIPT_REF_PATTERN.finditer(text):
                raw_ref = match.group(0)
                if any(ph in raw_ref for ph in SKILL_SCRIPT_PLACEHOLDERS):
                    continue
                norm_ref = raw_ref[2:] if raw_ref.startswith("./") else raw_ref
                if norm_ref in seen_refs:
                    continue
                seen_refs.add(norm_ref)

                if not ((sf.parent / norm_ref).is_file() or (self.repo_root / norm_ref).is_file()):
                    issues.append(
                        DoctorIssue(
                            code="ERR_SKILL_SCRIPT_MISSING",
                            severity="ERROR",
                            pillar=pillar,
                            message=f"{skill_rel} tham chiếu script không tồn tại: {raw_ref}",
                            remediation=f"Kiểm tra lại đường dẫn '{raw_ref}' hoặc tạo file script tương ứng.",
                            auto_fixable=False,
                        )
                    )

        return issues

    def _check_python_scripts_compile(self, pillar: str) -> List[DoctorIssue]:
        """Kiểm tra compile() cho toàn bộ .py thuộc scripts/, plugins/**/scripts/, skills/**/scripts/."""
        issues: List[DoctorIssue] = []
        py_files: Set[Path] = set()

        root_scripts = self.repo_root / "scripts"
        if root_scripts.is_dir():
            for pf in root_scripts.rglob("*.py"):
                if "__pycache__" not in pf.parts and "node_modules" not in pf.parts:
                    py_files.add(pf)

        for root_name in ("plugins", "skills"):
            root_dir = self.repo_root / root_name
            if not root_dir.is_dir():
                continue
            for pf in root_dir.rglob("*.py"):
                if "__pycache__" in pf.parts or "node_modules" in pf.parts:
                    continue
                rel_parts = pf.relative_to(root_dir).parts
                if "scripts" in rel_parts:
                    py_files.add(pf)

        for pf in sorted(py_files):
            rel = pf.relative_to(self.repo_root).as_posix()
            try:
                src = pf.read_text(encoding="utf-8-sig")
                compile(src, rel, "exec")
            except (SyntaxError, ValueError, UnicodeDecodeError) as exc:
                issues.append(
                    DoctorIssue(
                        code="ERR_SCRIPT_SYNTAX",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Lỗi cú pháp Python trong {rel}: {exc}",
                        remediation=f"Sửa lỗi cú pháp trong {rel} và kiểm tra lại bằng py_compile.",
                        auto_fixable=False,
                    )
                )

        return issues

    # =========================================================================
    # TRỤ CỘT 3: ANTI-HALLUCINATION & EVIDENCE WATCHDOG
    # =========================================================================
    def check_pillar_3_hallucination(self) -> List[DoctorIssue]:
        """Tích hợp module hallucination_detector để quét báo cáo / log thực chứng."""
        issues: List[DoctorIssue] = []
        pillar = "Pillar 3: Anti-Hallucination & Evidence Watchdog"

        files_to_scan: List[Path] = []
        if self.target_file:
            if self.target_file.exists():
                files_to_scan.append(self.target_file)
            else:
                issues.append(
                    DoctorIssue(
                        code="ERR_HALLUCINATION_PATH",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"File mục tiêu được chỉ định không tồn tại: {self.target_file}",
                        remediation="Cung cấp đường dẫn file vật lý có thật.",
                        auto_fixable=False,
                    )
                )
                return issues
        else:
            # Quét các file báo cáo markdown gần nhất trong reports/
            reports_dir = self.repo_root / "reports"
            if reports_dir.exists():
                md_reports = sorted(
                    reports_dir.glob("*.md"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                files_to_scan.extend(md_reports[:3])

        # Cache các file trong repo để đối soát nhanh
        common_lookup_dirs = [".", "setup", "configs", "plugins", "harness", "scripts"]

        for fpath in files_to_scan:
            try:
                content = fpath.read_text(encoding="utf-8")
            except Exception:
                continue

            rel_file = fpath.relative_to(self.repo_root).as_posix() if fpath.is_relative_to(self.repo_root) else fpath.name

            # 3.1 Kiểm tra file paths
            res_paths = verify_file_paths(content, base_dir=self.repo_root)
            missing = res_paths.get("missing_paths", [])
            truly_missing: List[str] = []

            for p_str in missing:
                cleaned = p_str.replace("file:///", "").strip()
                # Kiểm tra tồn tại tương đối với repo_root hoặc file cha
                if (self.repo_root / cleaned).exists() or (fpath.parent / cleaned).exists():
                    continue
                # Kiểm tra trong các thư mục chính
                exists_in_subdirs = any(
                    (self.repo_root / d / cleaned).exists() for d in common_lookup_dirs
                )
                if exists_in_subdirs:
                    continue
                # Kiểm tra rglob trong plugins cho các file SKILL.md/tài liệu tham chiếu
                if cleaned.startswith("references/") or cleaned.endswith(".md"):
                    if any((self.repo_root / "plugins").glob(f"**/{cleaned}")):
                        continue
                truly_missing.append(p_str)

            if truly_missing:
                issues.append(
                    DoctorIssue(
                        code="ERR_HALLUCINATION_PATH",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Phát hiện đường dẫn ảo / không tồn tại trong {rel_file}: {', '.join(truly_missing)}",
                        remediation=f"Đảm bảo mọi đường dẫn trích dẫn trong {rel_file} đều tồn tại trên filesystem.",
                        auto_fixable=False,
                    )
                )

            # 3.2 Kiểm tra từ ngữ võ đoán (Red Flag Phrases)
            spec_violations = detect_speculative_language(content)
            if spec_violations:
                issues.append(
                    DoctorIssue(
                        code="ERR_HALLUCINATION_SPECULATION",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Phát hiện ngôn ngữ võ đoán trong {rel_file}: {', '.join(spec_violations)}",
                        remediation="Loại bỏ các từ ngữ 'should work', 'chắc là'..., thay bằng bằng chứng đo đạc thực nghiệm.",
                        auto_fixable=False,
                    )
                )

            # 3.3 Kiểm tra tuyên bố hoàn thành cần có log thực thi exit code 0 riêng biệt (không tự chứng thực từ văn bản)
            evidence_log_lines = [
                line.strip()
                for line in content.splitlines()
                if re.search(
                    r"(?:Command\s+exited\s+with\s+code\s+0\b"
                    r"|\b(?:pytest|py\.test|unittest|ruff|mypy|npm|pnpm|yarn|vitest|jest|cargo|go\s+test|"
                    r"run_pytest_windows|lint_harness_skills)\b[^\r\n]*"
                    r"(?:exited\s+with\s+code\s+0\b|\bexit[\s_-]*code\s*(?:[:=]|==)\s*0\b|\breturncode\s*(?:[:=]|==)\s*0\b|\b[1-9]\d*\s+passed\s+in\s+[\d\.]+s)"
                    r"|\bRan\s+[1-9]\d*\s+tests?\s+in\s+[\d\.]+s)",
                    line,
                    re.IGNORECASE,
                )
            ]
            extracted_exec_logs = "\n".join(evidence_log_lines) if evidence_log_lines else None
            claims_check = verify_execution_claims(content, execution_logs=extracted_exec_logs)
            unverified = claims_check.get("unverified_claims", [])
            if unverified:
                issues.append(
                    DoctorIssue(
                        code="ERR_HALLUCINATION_SPECULATION",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Tuyên bố thành công nhưng thiếu log thực thi exit code 0 trong {rel_file}: {', '.join(unverified)}",
                        remediation="Bổ sung lệnh chạy thực tế kèm exit code 0 chứng minh kết quả.",
                        auto_fixable=False,
                    )
                )

        return issues

    # =========================================================================
    # TRỤ CỘT 4: WORKFLOW CHECKPOINT & CIRCUIT BREAKER STATE
    # =========================================================================
    def check_pillar_4_workflows(self) -> List[DoctorIssue]:
        """Quét các workflow checkpoint, phát hiện bế tắc và lock mồ côi."""
        issues: List[DoctorIssue] = []
        pillar = "Pillar 4: Workflow Checkpoint & Circuit Breaker State"

        workflow_dirs = [
            self.repo_root / ".brain" / "app_workflows",
            self.repo_root / ".brain" / "marketing_workflows",
        ]

        for wdir in workflow_dirs:
            if not wdir.exists():
                continue

            # 4.1 Quét các file .lock
            for lock_file in wdir.glob("*.lock"):
                issues.append(
                    DoctorIssue(
                        code="ERR_ORPHAN_LOCK",
                        severity="ERROR",
                        pillar=pillar,
                        message=f"Phát hiện file khóa mồ côi: {lock_file.relative_to(self.repo_root).as_posix()}",
                        remediation=f"Xóa file khóa mồ côi {lock_file.name} (chạy với --fix để tự động xóa).",
                        auto_fixable=True,
                    )
                )

            # 4.2 Quét các file checkpoint .json
            for json_file in wdir.glob("*.json"):
                rel_path = json_file.relative_to(self.repo_root).as_posix()
                try:
                    state = json.loads(json_file.read_text(encoding="utf-8"))
                    if not isinstance(state, dict):
                        continue

                    stage = state.get("stage")
                    reject_counts = state.get("reject_counts")

                    # Kiểm tra trần reject_counts chưa chuyển ESCALATED
                    if isinstance(reject_counts, dict):
                        # App workflow: {"design": int, "code": int}
                        reached_ceiling = any(
                            isinstance(cnt, int) and cnt >= 2 for cnt in reject_counts.values()
                        )
                        if reached_ceiling and stage != "ESCALATED":
                            issues.append(
                                DoctorIssue(
                                    code="ERR_WORKFLOW_STUCK",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=(
                                        f"Task {state.get('task_id', json_file.stem)} trong {rel_path} "
                                        f"đã chạm trần reject ({reject_counts}) nhưng stage='{stage}' (chưa ESCALATED)."
                                    ),
                                    remediation=f"Chuyển trạng thái task {state.get('task_id')} sang ESCALATED để kích hoạt cầu dao ngắt mạch.",
                                    auto_fixable=False,
                                )
                            )
                    elif isinstance(reject_counts, int) and reject_counts >= 2:
                        # Dạng integer reject counter
                        if stage != "ESCALATED":
                            issues.append(
                                DoctorIssue(
                                    code="ERR_WORKFLOW_STUCK",
                                    severity="ERROR",
                                    pillar=pillar,
                                    message=(
                                        f"Task {state.get('task_id', json_file.stem)} trong {rel_path} "
                                        f"đã có reject_counts={reject_counts} nhưng chưa chuyển sang ESCALATED."
                                    ),
                                    remediation=f"Chuyển task {state.get('task_id')} sang ESCALATED.",
                                    auto_fixable=False,
                                )
                            )
                except Exception as exc:
                    issues.append(
                        DoctorIssue(
                            code="ERR_WORKFLOW_STUCK",
                            severity="ERROR",
                            pillar=pillar,
                            message=f"File checkpoint {rel_path} bị hỏng hoặc không thể đọc: {exc}",
                            remediation=f"Kiểm tra hoặc lưu trữ checkpoint {json_file.name}.",
                            auto_fixable=False,
                        )
                    )

        return issues

    # =========================================================================
    # TRỤ CỘT 5: PROCESS & STORAGE HYGIENE
    # =========================================================================
    def check_pillar_5_hygiene(self) -> List[DoctorIssue]:
        """Kiểm tra dung lượng lưu trữ phiên và tiến trình mồ côi."""
        issues: List[DoctorIssue] = []
        pillar = "Pillar 5: Process & Storage Hygiene"

        # 5.1 Kiểm tra dung lượng thư mục .sessions/ (cảnh báo sớm >= 400 MB = 80% ngưỡng 500 MB)
        sessions_dir = self.repo_root / ".sessions"
        if sessions_dir.exists():
            try:
                total_bytes = self.get_directory_size(sessions_dir)
                if total_bytes > MAX_SESSIONS_BYTES:
                    size_mb = total_bytes / (1024 * 1024)
                    issues.append(
                        DoctorIssue(
                            code="WARN_STORAGE_SESSIONS",
                            severity="WARN",
                            pillar=pillar,
                            message=f"Dung lượng thư mục .sessions ({size_mb:.1f} MB) vượt ngưỡng cảnh báo 500 MB.",
                            remediation="Lưu trữ hoặc dọn bớt các phiên cũ bằng python scripts/session_manager.py.",
                            auto_fixable=False,
                        )
                    )
                elif total_bytes > WARN_SESSIONS_BYTES:
                    size_mb = total_bytes / (1024 * 1024)
                    issues.append(
                        DoctorIssue(
                            code="WARN_STORAGE_SESSIONS",
                            severity="WARN",
                            pillar=pillar,
                            message=(
                                f"Dung lượng thư mục .sessions ({size_mb:.1f} MB) vượt ngưỡng cảnh báo sớm 400 MB "
                                "(>= 80% trần 500 MB)."
                            ),
                            remediation="Cân nhắc lưu trữ hoặc dọn bớt các phiên cũ bằng python scripts/session_manager.py.",
                            auto_fixable=False,
                        )
                    )
            except Exception as exc:
                if self.verbose:
                    print(f"[VERBOSE] Không thể tính dung lượng .sessions: {exc}")

        # 5.2 Kiểm tra tiến trình mồ côi tiềm ẩn (WINWORD, EXCEL, headless browsers)
        try:
            import psutil
            current_pid = os.getpid()
            ignored_pids = {current_pid}
            try:
                ignored_pids.add(psutil.Process().parent().pid)
            except Exception:
                pass

            for proc in psutil.process_iter(["pid", "name", "cmdline"]):
                try:
                    pid = proc.info.get("pid")
                    if pid in ignored_pids:
                        continue
                    pname = (proc.info.get("name") or "").upper()

                    # COM processes
                    if pname in ("WINWORD.EXE", "EXCEL.EXE"):
                        issues.append(
                            DoctorIssue(
                                code="WARN_ORPHAN_PROCESS",
                                severity="WARN",
                                pillar=pillar,
                                message=f"Phát hiện tiến trình Office COM tiềm ẩn nguy cơ treo modal ngầm: {pname} (PID: {pid}).",
                                remediation="Chạy 'python scripts/safe_com_runner.py cleanup' để giải phóng tiến trình Office.",
                                auto_fixable=True,
                            )
                        )

                    # Headless test browser shells
                    elif pname in ("CHROME.EXE", "CHROMIUM.EXE", "MSEDGE.EXE", "CHROMEDRIVER.EXE"):
                        cmdline_str = " ".join(proc.info.get("cmdline") or []).lower()
                        if "--headless" in cmdline_str or "--test-type" in cmdline_str:
                            issues.append(
                                DoctorIssue(
                                    code="WARN_ORPHAN_PROCESS",
                                    severity="WARN",
                                    pillar=pillar,
                                    message=f"Phát hiện headless test browser shell chạy ngầm: {pname} (PID: {pid}).",
                                    remediation="Dọn dẹp tiến trình qua kỹ năng /browser-hygiene hoặc taskkill.",
                                    auto_fixable=False,
                                )
                            )
                except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
                    continue
        except ImportError:
            if self.verbose:
                print("[VERBOSE] Thư viện psutil chưa cài đặt, bỏ qua quét tiến trình hệ thống.")
        except Exception as exc:
            if self.verbose:
                print(f"[VERBOSE] Lỗi khi quét tiến trình: {exc}")

        # 5.3 Kiểm tra sức khỏe phiên hội thoại (Session Health & Transcript Rollover)
        try:
            from scripts.session_guard import check_session
            session_health = check_session(repo_root=self.repo_root)
            status = session_health.get("status")
            if status in ("YELLOW", "RED"):
                kb = session_health.get("size_bytes", 0) / 1024.0
                turns = session_health.get("turns", 0)
                issues.append(
                    DoctorIssue(
                        code="WARN_SESSION_ROLLOVER",
                        severity="WARN",
                        pillar=pillar,
                        message=(
                            f"Transcript phiên làm việc chạm ngưỡng {status} "
                            f"({kb:.1f} KB, {turns} turns): {session_health.get('message')}"
                        ),
                        remediation=(
                            "Khuyến nghị chạy 'python scripts/session_guard.py --auto-handoff' "
                            "và mở phiên làm việc mới để giải phóng context window."
                        ),
                        auto_fixable=False,
                    )
                )
        except Exception as exc:
            if self.verbose:
                print(f"[VERBOSE] Không thể kiểm tra session health: {exc}")

        # 5.4 Kiểm tra áp lực Disk I/O từ Host Watch
        try:
            from harness.host_watch import audit_dev_caches, read_host_status

            host_status = read_host_status()
            if str(host_status.get("level", "GREEN")).upper() == "RED":
                ema_mb = float(host_status.get("ema_bytes_per_sec", 0.0) or 0.0) / (1024 * 1024)
                ema_lat = float(host_status.get("ema_avg_latency_ms", 0.0) or 0.0)
                issues.append(
                    DoctorIssue(
                        code="WARN_HOST_DISK_IO",
                        severity="WARN",
                        pillar=pillar,
                        message=(
                            f"Host Watch ghi nhận áp lực Disk I/O mức RED "
                            f"(EMA={ema_mb:.1f} MB/s, latency={ema_lat:.1f} ms)."
                        ),
                        remediation="Giảm fan-out concurrency và bọc lệnh build/install/test qua 'python scripts/host_gate.py -- <cmd>'.",
                        auto_fixable=False,
                    )
                )

            # 5.5 Kiểm tra phình dev cache (antigravity-pytest-* & GOCACHE > 30GB)
            cache_audit = audit_dev_caches()
            stale_cnt = int(cache_audit.get("pytest_stale_count", 0) or 0)
            pytest_bytes = int(cache_audit.get("pytest_temp_bytes", 0) or 0)
            if stale_cnt > 20 or pytest_bytes > 500 * 1024 * 1024:
                pytest_mb = pytest_bytes / (1024 * 1024)
                issues.append(
                    DoctorIssue(
                        code="WARN_DEV_CACHE_BLOAT",
                        severity="WARN",
                        pillar=pillar,
                        message=(
                            f"Thư mục tạm antigravity-pytest-* tồn đọng ({stale_cnt} thư mục cũ, "
                            f"{pytest_mb:.1f} MB)."
                        ),
                        remediation="Chạy 'python scripts/host_gate.py --prune-caches' hoặc 'python run_harness.py --doctor-fix' để dọn các thư mục pytest > 1 giờ.",
                        auto_fixable=True,
                    )
                )

            if cache_audit.get("go_cache_over_budget"):
                go_gb = float(cache_audit.get("go_cache_bytes", 0) or 0) / (1024**3)
                issues.append(
                    DoctorIssue(
                        code="WARN_DEV_CACHE_BLOAT",
                        severity="WARN",
                        pillar=pillar,
                        message=f"Dung lượng GOCACHE ({go_gb:.2f} GB) vượt ngưỡng 30 GB.",
                        remediation="Chạy 'python scripts/host_gate.py --prune-caches --dry-run' rồi '--prune-caches' để tỉa GOCACHE theo LRU.",
                        auto_fixable=False,
                    )
                )
        except Exception as exc:
            if self.verbose:
                print(f"[VERBOSE] Không thể kiểm tra Host Watch / dev cache: {exc}")

        return issues

    # =========================================================================
    # CƠ CHẾ TỰ SỬA LỖI (SELF-HEALING ENGINE --fix)
    # =========================================================================
    def apply_fixes(self, issues: List[DoctorIssue]) -> int:
        """Tự động sửa chữa các lỗi có cờ auto_fixable=True."""
        fixed_count = 0

        for issue in issues:
            if not issue.auto_fixable or issue.fixed:
                continue

            # Fix 1: Reset .agents/skills.json về {"entries": []}
            if issue.code == "ERR_DOUBLE_LOADING":
                skills_json = self.repo_root / ".agents" / "skills.json"
                try:
                    skills_json.parent.mkdir(parents=True, exist_ok=True)
                    skills_json.write_text('{\n  "entries": []\n}\n', encoding="utf-8")
                    issue.fixed = True
                    fixed_count += 1
                except Exception as exc:
                    issue.message += f" (Tự sửa thất bại: {exc})"

            # Fix 2: Xóa lock file mồ côi
            elif issue.code == "ERR_ORPHAN_LOCK":
                match = re.search(r"file khóa mồ côi: ([^\s]+)", issue.message)
                if match:
                    lock_rel = match.group(1).strip()
                    lock_path = self.repo_root / lock_rel
                    try:
                        if lock_path.exists():
                            lock_path.unlink()
                        issue.fixed = True
                        fixed_count += 1
                    except Exception as exc:
                        issue.message += f" (Xóa lock thất bại: {exc})"

            # Fix 3: Dọn dẹp tiến trình COM qua safe_com_runner
            elif issue.code == "WARN_ORPHAN_PROCESS" and ("WINWORD" in issue.message or "EXCEL" in issue.message):
                try:
                    from scripts.safe_com_runner import cleanup_com_processes
                    cleanup_com_processes("all")
                    issue.fixed = True
                    fixed_count += 1
                except Exception as exc:
                    issue.message += f" (Dọn tiến trình COM thất bại: {exc})"

            # Fix 4: Dọn dẹp thư mục antigravity-pytest-* cũ hơn 1 giờ
            elif issue.code == "WARN_DEV_CACHE_BLOAT":
                try:
                    from harness.host_watch import prune_stale_pytest_temps
                    prune_res = prune_stale_pytest_temps(max_age_sec=3600.0, dry_run=False)
                    if not prune_res.get("errors"):
                        issue.fixed = True
                        fixed_count += 1
                    else:
                        issue.message += f" (Dọn pytest temp còn lỗi: {'; '.join(prune_res['errors'])})"
                except Exception as exc:
                    issue.message += f" (Dọn pytest temp thất bại: {exc})"

        return fixed_count

    # =========================================================================
    # ĐỊNH DẠNG BÁO CÁO HIỂN THỊ
    # =========================================================================
    def format_report(self, report: DoctorReport) -> str:
        """Định dạng báo cáo chẩn đoán dễ đọc cho người dùng."""
        lines: List[str] = []
        lines.append("=" * 70)
        lines.append("🏥  BÁC SĨ NỘI TRÚ HARNESS (HARNESS DOCTOR & SELF-HEALING ENGINE)")
        lines.append("=" * 70)
        lines.append(f"Thư mục làm việc: {report.repo_root}")
        lines.append(f"Số trụ cột đã kiểm tra: {report.checks_run}/5")

        unresolved_errors = [i for i in report.issues if i.severity == "ERROR" and not i.fixed]
        unresolved_warns = [i for i in report.issues if i.severity == "WARN" and not i.fixed]
        fixed_issues = [i for i in report.issues if i.fixed]

        lines.append(
            f"Trạng thái tổng thể: {'🟢 HOÀN TOÀN KHỎE MẠNH (HEALTHY)' if report.healthy else '🔴 CẦN XỬ LÝ (UNHEALTHY)'}"
        )
        lines.append(
            f"Tổng số vấn đề: {len(report.issues)} "
            f"(Lỗi: {len(unresolved_errors)}, Cảnh báo: {len(unresolved_warns)}, Đã sửa tự động: {len(fixed_issues)})"
        )
        lines.append("-" * 70)

        if not report.issues:
            lines.append("✨ Toàn bộ 5 trụ cột đều đạt chuẩn hoàn hảo. Không phát hiện bất thường.")
            lines.append("=" * 70)
            return "\n".join(lines)

        # Phân nhóm theo Trụ Cột
        by_pillar: Dict[str, List[DoctorIssue]] = {}
        for issue in report.issues:
            by_pillar.setdefault(issue.pillar, []).append(issue)

        for pillar_name, p_issues in by_pillar.items():
            lines.append(f"\n📌 {pillar_name}:")
            for issue in p_issues:
                if issue.fixed:
                    tag = "✅ [ĐÃ TỰ SỬA]"
                elif issue.severity == "ERROR":
                    tag = "❌ [LỖI NGHIÊM TRỌNG]"
                else:
                    tag = "⚠️  [CẢNH BÁO]"

                lines.append(f"  {tag} [{issue.code}] {issue.message}")
                if not issue.fixed:
                    lines.append(f"     💊 Đơn thuốc: {issue.remediation}")

        # Mục đơn thuốc tổng hợp nếu có lỗi cần người dùng quyết định
        actionable_issues = [i for i in report.issues if not i.fixed]
        if actionable_issues:
            lines.append("\n" + "=" * 70)
            lines.append("📋  DANH SÁCH ĐƠN THUỐC ĐỀ XUẤT (REMEDIATION PRESCRIPTIONS):")
            lines.append("=" * 70)
            for idx, issue in enumerate(actionable_issues, 1):
                lines.append(f"{idx}. [{issue.code}] {issue.remediation}")

        lines.append("=" * 70)
        return "\n".join(lines)


# =============================================================================
# CLI ENTRYPOINT
# =============================================================================
def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        description="Harness Doctor & Self-Healing Engine: Bác sĩ nội trú tự chẩn đoán & tự sửa lỗi"
    )
    parser.add_argument(
        "--root", "--app-dir",
        dest="repo_root",
        default=str(REPO_ROOT),
        help="Đường dẫn thư mục repository gốc của Harness",
    )
    parser.add_argument(
        "--fix",
        action="store_true",
        help="Bật cỗ máy tự động sửa chữa các lỗi mồ côi / cấu hình an toàn",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        help="Xuất báo cáo dưới định dạng JSON",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="In chi tiết quá trình quét nội bộ",
    )
    parser.add_argument(
        "--target-file",
        default=None,
        help="Chỉ định file văn bản/báo cáo cụ thể để kiểm toán chống ảo giác (Trụ cột 3)",
    )

    args = parser.parse_args(argv)

    doctor = HarnessDoctor(
        repo_root=args.repo_root,
        auto_fix=args.fix,
        verbose=args.verbose,
        target_file=args.target_file,
    )

    report = doctor.run()

    if args.json:
        print(json.dumps(report.to_dict(), ensure_ascii=False, indent=2))
    else:
        print(doctor.format_report(report))

    # Thoát với mã 0 nếu hoàn toàn khỏe mạnh hoặc đã sửa hết lỗi nghiêm trọng
    unresolved_errors = [i for i in report.issues if i.severity == "ERROR" and not i.fixed]
    return 0 if len(unresolved_errors) == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
