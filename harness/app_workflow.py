"""Persistent native checkpoints and explicit signed-command execution; no agent/API execution.

Actor IDs and execution reports are supplied by the runtime, not authenticated.
Each task is one atomic JSON transaction containing state, events and evidence.
"""
import ast
import hashlib
import json
import os
import time
from pathlib import Path
import re
from urllib.parse import urlsplit
from contextlib import contextmanager
from datetime import datetime, timezone


class WorkflowError(ValueError):
    """Invalid, stale or incomplete workflow submission."""


def _hash(data):
    return hashlib.sha256(data).hexdigest()


def _text(value, name):
    if not isinstance(value, str) or not value.strip():
        raise WorkflowError(f"{name} must be a nonempty string")
    return value.strip()


def _canonical(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")


def _is_junction(path):
    if hasattr(path, "is_junction"):
        try:
            return path.is_junction()
        except OSError:
            pass
    if os.name == "nt" and path.exists():
        try:
            st = os.lstat(path)
            return bool(getattr(st, "st_file_attributes", 0) & 1024)
        except OSError:
            pass
    return False


def _is_link(path):
    return path.is_symlink() or _is_junction(path)


STAGE_GATES = {
    "INTAKE": {
        "stage": "INTAKE",
        "recommended_skills": ["interview-me"],
        "description": "Pre-Spec intent extraction and requirement clarification (/interview-me)",
        "slash_commands": ["/interview-me"],
    },
    "DESIGN": {
        "stage": "DESIGN",
        "recommended_skills": ["app", "domain-modeling"],
        "description": "Architecture specification and domain modeling",
        "slash_commands": ["/app", "/domain-modeling"],
    },
    "DESIGN_REVIEW": {
        "stage": "DESIGN_REVIEW",
        "recommended_skills": ["accessibility"],
        "description": "Independent design and accessibility audit",
        "slash_commands": ["/accessibility"],
    },
    "IMPLEMENTATION": {
        "stage": "IMPLEMENTATION",
        "recommended_skills": ["test-driven-development", "source-driven-development", "doubt-driven-development"],
        "description": "TDD build with official docs verification (/source-driven-development) and adversarial review (/doubt-driven-development)",
        "slash_commands": ["/test-driven-development", "/source-driven-development", "/doubt-driven-development"],
    },
    "BUILD": {
        "stage": "IMPLEMENTATION",
        "recommended_skills": ["test-driven-development", "source-driven-development", "doubt-driven-development"],
        "description": "TDD build with official docs verification (/source-driven-development) and adversarial review (/doubt-driven-development)",
        "slash_commands": ["/test-driven-development", "/source-driven-development", "/doubt-driven-development"],
    },
    "CRITIQUE": {
        "stage": "CRITIQUE",
        "recommended_skills": ["security-review", "ponytail-review"],
        "description": "Security audit and anti-overengineering review (/ponytail-review)",
        "slash_commands": ["/security-review", "/ponytail-review"],
    },
    "AUDIT": {
        "stage": "AUDIT",
        "recommended_skills": ["anti-hallucination-guard", "webperf", "verify-ui"],
        "description": "Deterministic test verification, performance budget (/webperf), and UI proof (/verify-ui)",
        "slash_commands": ["/anti-hallucination-guard", "/webperf", "/verify-ui"],
    },
}


def _has_ast_assertion(fn_node: ast.FunctionDef | ast.AsyncFunctionDef) -> bool:
    for child in ast.walk(fn_node):
        if isinstance(child, ast.Assert):
            return True
        if isinstance(child, ast.Call):
            if isinstance(child.func, ast.Name):
                name = child.func.id.lower()
                if name.startswith("assert") or name in {"raises", "approx", "warns"}:
                    return True
            elif isinstance(child.func, ast.Attribute):
                attr = child.func.attr.lower()
                if attr.startswith("assert") or attr in {"raises", "approx", "warns"}:
                    return True
    return False


def _verify_critique_test_assertions(report: str, project_root: str | Path | None) -> None:
    candidates = re.findall(r"\b(test_[a-zA-Z0-9_]+)\b", report)
    test_funcs = [fn for fn in dict.fromkeys(candidates)]
    if not test_funcs:
        return

    valid_test_functions: set[str] = set()
    empty_test_functions: set[str] = set()

    root_path = Path(project_root) if project_root else None
    if root_path and root_path.is_dir():
        test_files: list[Path] = []
        for p in root_path.rglob("*.py"):
            try:
                rel_parts = p.relative_to(root_path).parts
            except ValueError:
                rel_parts = p.parts
            if any(part.startswith(".") or part in {"node_modules", "venv", ".venv", "__pycache__"} for part in rel_parts[:-1]):
                continue
            if p.name.startswith("test_") or p.name.endswith("_test.py"):
                test_files.append(p)

        for tf in test_files:
            try:
                tree = ast.parse(tf.read_text(encoding="utf-8", errors="replace"), filename=str(tf))
            except Exception:
                continue
            for node in ast.walk(tree):
                if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    if _has_ast_assertion(node):
                        valid_test_functions.add(node.name)
                    else:
                        empty_test_functions.add(node.name)

    empty_test_functions -= valid_test_functions

    for fn in test_funcs:
        if fn in valid_test_functions:
            continue
        raise WorkflowError(f"Critique report references non-existent or empty test function: {fn}")


class AppWorkflowStore:
    STAGE_GATES = STAGE_GATES
    NEXT_AGENT = {"DESIGN": "architect", "DESIGN_REVIEW": "design_reviewer", "SIGN_OFF": "human",
                  "IMPLEMENTATION": "builder", "CRITIQUE": "code_critic", "AUDIT": "qa_auditor",
                  "AUDIT_PENDING_BROWSER": "human_browser_verification",
                  "APPROVED": None, "ESCALATED": None}
    EXCLUDED_DIRS = {".git", ".gitnexus", ".brain", "node_modules", ".venv", "venv", ".pytest_cache", ".cache"}
    DOWNSTREAM = {"execution_runs", "code_review", "manifest", "manifest_sha256", "implementation_report", "audit", "evidence",
                  "overall_verdict", "browser_status", "functional_status", "http_status", "qa_actor_id",
                  "browser_verification", "browser_verification_request", "hallucination_audit"}

    @classmethod
    def audit_handoff_text(cls, text: str, *, base_dir=None, execution_logs=None, check_paths: bool = True) -> dict:
        """Audit handoff/review/audit report text via hallucination_detector."""
        from harness.validators.hallucination_detector import audit_response
        res = audit_response(
            text or "",
            base_dir=base_dir,
            execution_logs=execution_logs,
            check_paths=check_paths,
        )
        return {
            "verdict": res.verdict,
            "score": res.score,
            "violations": list(res.violations),
            "speculative_phrases": list(res.speculative_phrases),
            "sycophancy_phrases": list(res.sycophancy_phrases),
            "unverified_claims": list(res.unverified_claims),
            "unverified_api_claims": list(res.unverified_api_claims),
            "verified_symbols": list(res.verified_symbols),
            "unverified_symbols": list(res.unverified_symbols),
            "missing_paths": list(res.missing_paths),
        }

    @classmethod
    def validate_structured_verdict(cls, payload, kind: str = "audit") -> dict:
        """Optional schema validation helper for structured verdict payloads."""
        from harness.triad_protocol import validate_audit_payload, validate_critique_payload

        data = payload
        if isinstance(payload, str):
            try:
                data = json.loads(payload)
            except Exception as exc:
                raise WorkflowError(f"Invalid structured verdict JSON: {exc}") from exc
        if kind == "critique":
            ok, errors = validate_critique_payload(data)
        else:
            ok, errors = validate_audit_payload(data)
        if not ok:
            raise WorkflowError(f"Structured {kind} verdict schema invalid: {'; '.join(errors)}")
        return data

    @classmethod
    def get_stage_gate(cls, stage: str) -> dict:
        return cls.STAGE_GATES.get(stage.upper(), {})

    @classmethod
    def validate_stage_skills(cls, stage: str, task_context: dict = None) -> dict:
        stage_key = stage.upper()
        gate = cls.STAGE_GATES.get(stage_key, {})
        suggestions = list(gate.get("recommended_skills", []))
        validation_flags = {}

        if stage_key == "INTAKE":
            desc = (task_context or {}).get("description", "")
            has_3d = any(k in desc.lower() for k in ("who:", "why:", "constraint:", "cho ai", "mục đích", "ràng buộc"))
            validation_flags["intent_clarified"] = has_3d
            if not has_3d and "interview-me" not in suggestions:
                suggestions.insert(0, "interview-me")

        elif stage_key in {"IMPLEMENTATION", "BUILD"}:
            validation_flags["requires_source_driven"] = True
            is_core = any(k in str(task_context or "").lower() for k in ("core", "harness", "runtime", "security", "engine"))
            if is_core and "doubt-driven-development" not in suggestions:
                suggestions.append("doubt-driven-development")
            validation_flags["is_core_module"] = is_core

        elif stage_key == "AUDIT":
            touches_ui = any(k in str(task_context or "").lower() for k in ("ui", "frontend", "plugin", "web", "html", "css", "component"))
            validation_flags["touches_ui"] = touches_ui
            if touches_ui and "webperf" not in suggestions:
                suggestions.append("webperf")

        return {
            "stage": stage_key,
            "recommended_skills": suggestions,
            "description": gate.get("description", ""),
            "flags": validation_flags,
        }

    def __init__(self, root=None):
        self.root = Path(root or os.environ.get("HARNESS_BRAIN_DIR", Path(__file__).resolve().parents[1] / ".brain")) / "app_workflows"
        self.root.mkdir(parents=True, exist_ok=True)

    def _path(self, task_id):
        if not isinstance(task_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", task_id):
            raise WorkflowError("Invalid task ID")
        if task_id.upper() in {"CON", "PRN", "AUX", "NUL", *(f"COM{i}" for i in range(1, 10)), *(f"LPT{i}" for i in range(1, 10))}:
            raise WorkflowError("Reserved task ID")
        return self.root / f"{task_id}.json"

    @contextmanager
    def _locked(self, task_id):
        path = self._path(task_id)
        lock = path.with_suffix(".lock")
        try:
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError as exc:
            raise WorkflowError("Task is locked; retry later. For abandoned locks verify no writer before removing lock.") from exc
        try:
            os.close(fd)
            yield path
        finally:
            lock.unlink()

    def _load(self, path, *, allow_legacy_revalidation=False):
        try:
            state = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise WorkflowError(f"Cannot read workflow: {exc}") from exc
        if not isinstance(state, dict):
            raise WorkflowError("Workflow must be an object")
        if (type(state.get("schema_version")) is not int or state["schema_version"] not in {1, 2, 3}
                or not isinstance(state.get("stage"), str) or state["stage"] not in self.NEXT_AGENT):
            raise WorkflowError("Unsupported or corrupt workflow schema/stage")
        if state.get("task_id") != path.stem or not isinstance(state.get("events"), list):
            raise WorkflowError("Corrupt task identity/events")
        if type(state.get("revision")) is not int or state["revision"] < 1 or not isinstance(state.get("actors"), dict):
            raise WorkflowError("Corrupt revision/actors")
        if any(not isinstance(actor, str) or not actor.strip() for actor in state["actors"].values()):
            raise WorkflowError("Corrupt actor identity")
        makers = {state["actors"][role] for role in ("architect", "builder") if role in state["actors"]}
        checkers = {state["actors"][role] for role in ("design_reviewer", "code_critic", "qa_auditor", "browser_verifier") if role in state["actors"]}
        if makers & checkers:
            raise WorkflowError("Maker and Checker actor must differ")
        counters = state.get("reject_counts")
        if not isinstance(counters, dict) or any(type(counters.get(p)) is not int or counters[p] < 0 for p in ("design", "code")):
            raise WorkflowError("Corrupt reject counters")
        if any(counters[phase] >= 2 for phase in ("design", "code")) and state["stage"] != "ESCALATED":
            raise WorkflowError("Exhausted reject counters require ESCALATED stage")
        if "next_agent" not in state or state["next_agent"] != self.NEXT_AGENT[state["stage"]]:
            raise WorkflowError("Corrupt next_agent route for workflow stage")
        _text(state.get("project_root"), "project_root")
        if not isinstance(state.get("evidence"), list):
            raise WorkflowError("Corrupt evidence")
        if any(not isinstance(item, dict) or not isinstance(item.get("path"), str)
               or not re.fullmatch(r"[0-9a-f]{64}", str(item.get("sha256", ""))) for item in state["evidence"]):
            raise WorkflowError("Corrupt evidence record")
        if state["schema_version"] < 3:
            if allow_legacy_revalidation:
                return state
            raise WorkflowError("Legacy checkpoint is read-only NOT_VERIFIED; migrate-legacy explicitly")
        if state["stage"] in {"DESIGN_REVIEW", "SIGN_OFF", "IMPLEMENTATION", "CRITIQUE", "AUDIT", "AUDIT_PENDING_BROWSER", "APPROVED"}:
            if not isinstance(state.get("spec"), dict) or _hash(_canonical(state["spec"])) != state.get("spec_sha256"):
                raise WorkflowError("Corrupt spec binding")
            self._validate_spec(state["spec"], Path(state["project_root"]))
        if state["stage"] in {"SIGN_OFF", "IMPLEMENTATION", "CRITIQUE", "AUDIT", "AUDIT_PENDING_BROWSER", "APPROVED"}:
            self._validate_design(state, signed=state["stage"] != "SIGN_OFF")
        if state["schema_version"] == 3:
            for name in ("critic_rounds", "qa_rounds", "total_cycles"):
                if type(state.get(name)) is not int or state[name] < 0:
                    raise WorkflowError("Corrupt round counters")
            if (state["critic_rounds"] >= 2 or state["qa_rounds"] >= 2 or state["total_cycles"] >= 3) and state["stage"] != "ESCALATED":
                raise WorkflowError("Exhausted round budget requires ESCALATED")
        if state["stage"] in {"CRITIQUE", "AUDIT", "AUDIT_PENDING_BROWSER", "APPROVED"}:
            if not isinstance(state.get("manifest"), dict) or _hash(_canonical(state["manifest"])) != state.get("manifest_sha256"):
                raise WorkflowError("Corrupt manifest binding")
        return state

    def _safe_path(self, value, name, *, absolute=True):
        path = Path(_text(value, name))
        if ".." in path.parts or (absolute and not path.is_absolute()):
            raise WorkflowError(f"{name} must be an absolute path without traversal")
        if any(_is_link(part) for part in (path, *path.parents)):
            raise WorkflowError(f"Symlink or Junction in {name}: {path}")
        return path.resolve()

    def _relative_path(self, value, name, *, allow_dot=False):
        value = _text(value, name)
        path = Path(value)
        if (path.is_absolute() or path.drive or ".." in path.parts or any(c in value for c in "*?[]")
                or (not path.parts and not allow_dot)):
            raise WorkflowError(f"{name} must be an exact root-relative path")
        return path

    def _validate_spec(self, spec, root):
        if not isinstance(spec, dict):
            raise WorkflowError("spec must be an object")
        for name in ("scope", "design", "contracts", "risks"):
            _text(spec.get(name), name)
        criteria = spec.get("acceptance_criteria")
        if not isinstance(criteria, list) or not criteria:
            raise WorkflowError("acceptance_criteria required")
        ids = set()
        for item in criteria:
            if (not isinstance(item, dict) or type(item.get("ui")) is not bool
                    or type(item.get("applicable", True)) is not bool):
                raise WorkflowError("AC must have id, description, ui/applicable booleans")
            ac_id = _text(item.get("id"), "AC id")
            if ac_id != item["id"] or ac_id in ids:
                raise WorkflowError("Duplicate or noncanonical AC id")
            _text(item.get("description"), "AC description")
            if not item.get("applicable", True):
                _text(item.get("na_reason"), "inapplicable AC na_reason")
            if "verification" in item and (item["verification"] != "manual_browser" or not item["ui"]):
                raise WorkflowError("manual_browser verification only applies to UI ACs")
            ids.add(ac_id)
        exclusions = spec.get("snapshot_exclusions", [])
        if not isinstance(exclusions, list):
            raise WorkflowError("snapshot_exclusions must be a list")
        paths = [self._relative_path(item, "snapshot exclusion").as_posix() for item in exclusions]
        if len(paths) != len(set(paths)):
            raise WorkflowError("Duplicate snapshot exclusion")
        if "evidence_root" in spec:
            evidence_root = self._safe_path(spec["evidence_root"], "evidence_root")
            if evidence_root.exists() and not evidence_root.is_dir():
                raise WorkflowError("evidence_root must be a directory")
        if "verification_commands" in spec:
            commands = spec["verification_commands"]
            if not isinstance(commands, list) or not commands:
                raise WorkflowError("verification_commands must be a nonempty list")
            command_ids = set()
            for command in commands:
                if not isinstance(command, dict):
                    raise WorkflowError("Spec command must be an object")
                command_id = _text(command.get("id"), "command id")
                argv = command.get("argv")
                if not isinstance(argv, list) or not argv or any(not isinstance(a, str) or not a for a in argv):
                    raise WorkflowError("Signed verification command argv list required")
                cwd = self._relative_path(command.get("cwd"), "command cwd", allow_dot=True)
                if not (root / cwd).resolve().is_relative_to(root.resolve()):
                    raise WorkflowError("Spec command cwd must be inside project")
                ac_ids = command.get("ac_ids")
                if (not isinstance(ac_ids, list) or not ac_ids or any(not isinstance(i, str) for i in ac_ids)
                        or len(ac_ids) != len(set(ac_ids)) or not set(ac_ids).issubset(ids)
                        or command_id in command_ids):
                    raise WorkflowError("Invalid Spec command IDs or AC coverage")
                command_ids.add(command_id)

    def _validate_design(self, state, *, signed=True):
        actors = state["actors"]
        architect = _text(actors.get("architect"), "architect actor")
        reviewer = _text(actors.get("design_reviewer"), "design reviewer actor")
        if reviewer in {architect, actors.get("builder")}:
            raise WorkflowError("Maker and Checker actor must differ")
        review = state.get("design_review")
        if not isinstance(review, dict) or review.get("verdict") != "APPROVE":
            raise WorkflowError("Current approved design review required")
        self._binding(state, review.get("spec_sha256"), "spec_sha256")
        _text(review.get("report"), "design review report")
        if signed:
            signoff = state.get("sign_off")
            if not isinstance(signoff, dict):
                raise WorkflowError("Current human signoff required")
            self._binding(state, signoff.get("spec_sha256"), "spec_sha256")
            grammar = r"(?:Sếp:\s*)?(?:Duyệt|Duyệt Spec này|Duyệt bản đặc tả này|SIGN_OFF:\s*approved|Bắt đầu code đi)"
            if not re.fullmatch(grammar, _text(signoff.get("human_message"), "human_message"), re.I):
                raise WorkflowError("Explicit whole approval phrase required")

    def _clear_downstream(self, state):
        for key in self.DOWNSTREAM:
            state.pop(key, None)
        state["evidence"] = []
        state["actors"].pop("browser_verifier", None)

    def _trigger_learning_hook(self, state):
        """Auto-hook an toàn: Ghi nhận trajectory và thu hoạch bài học khi app workflow kết thúc."""
        if state.get("stage") not in {"APPROVED", "ESCALATED"}:
            return
        try:
            from harness.memory.trajectory import TrajectoryStore
            from harness.memory.harvester import LearningHarvester

            brain_dir = self.root.parent
            t_store = TrajectoryStore(path=brain_dir / "trajectories" / "trajectories.jsonl")
            harvester = LearningHarvester(path=brain_dir / "learnings" / "patterns.json")

            task_id = state.get("task_id", "")
            branch = "app"
            spec = state.get("spec") or {}
            scope = spec.get("scope")
            if isinstance(scope, dict):
                task_desc = scope.get("description") or str(scope)
            elif isinstance(scope, str) and scope.strip():
                task_desc = scope.strip()
            else:
                task_desc = state.get("description") or "Unknown task"

            final_verdict = "APPROVE" if state.get("stage") == "APPROVED" else "ESCALATE"
            reject_counts = state.get("reject_counts") or {}
            critique_rounds = sum(v for v in reject_counts.values() if isinstance(v, (int, float)))

            steps = []
            for e in state.get("events", []):
                if isinstance(e, dict):
                    steps.append({
                        "step": e.get("action") or e.get("stage", "UNKNOWN"),
                        "data": {
                            "actor": e.get("actor"),
                            "stage": e.get("stage"),
                            "revision": e.get("revision"),
                        }
                    })

            metadata = {
                "spec_sha256": state.get("spec_sha256"),
                "manifest_sha256": state.get("manifest_sha256"),
                "evidence_count": len(state.get("evidence", [])),
                "actors": state.get("actors", {}),
            }
            if state.get("evidence"):
                metadata["evidence"] = state.get("evidence")
            if spec.get("verification_commands"):
                metadata["verification_commands"] = spec.get("verification_commands")
            if spec.get("acceptance_criteria"):
                metadata["acceptance_criteria"] = spec.get("acceptance_criteria")

            trajectory = t_store.save_trajectory(
                task_id=task_id,
                branch=branch,
                task_description=str(task_desc),
                steps=steps,
                final_verdict=final_verdict,
                critique_rounds=critique_rounds,
                metadata=metadata,
            )
            harvester.harvest(trajectory)
        except Exception:
            # Hook an toàn, tuyệt đối không làm gián đoạn workflow cốt lõi
            pass

    def _save(self, path, state, action, actor):
        state["revision"] += 1
        state["next_agent"] = self.NEXT_AGENT[state["stage"]]
        state["events"].append({"revision": state["revision"], "action": action, "actor": actor,
                                "stage": state["stage"], "timestamp": datetime.now(timezone.utc).isoformat()})
        temporary = path.with_suffix(".tmp")
        try:
            with temporary.open("w", encoding="utf-8") as stream:
                json.dump(state, stream, ensure_ascii=False, indent=2)
                stream.flush()
                os.fsync(stream.fileno())
            try:
                os.replace(temporary, path)
            except PermissionError:
                time.sleep(0.02)
                os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)
        if state.get("stage") in {"APPROVED", "ESCALATED"}:
            self._trigger_learning_hook(state)
        return state

    def _stage(self, state, expected):
        if state["stage"] != expected:
            raise WorkflowError(f"Expected {expected}, got {state['stage']}")

    def _binding(self, state, supplied, key):
        if supplied != state.get(key):
            raise WorkflowError(f"Stale or invalid {key}")

    def _manifest(self, state):
        root = self._safe_path(state["project_root"], "project_root")
        if not root.is_dir():
            raise WorkflowError("Project directory missing")
        entries = {}
        excluded = set(self.EXCLUDED_DIRS) | {
            self._relative_path(item, "snapshot exclusion").as_posix()
            for item in state.get("spec", {}).get("snapshot_exclusions", [])}
        for current, dirs, files in os.walk(root, followlinks=False):
            included_dirs = []
            for directory in sorted(dirs):
                directory_path = Path(current) / directory
                if directory == "__pycache__" or directory_path.relative_to(root).as_posix() in excluded:
                    continue
                if _is_link(directory_path):
                    raise WorkflowError(f"Symlink or Junction directory in manifest: {directory}")
                included_dirs.append(directory)
            dirs[:] = included_dirs
            for name in sorted(files):
                file = Path(current) / name
                if file.suffix.lower() == ".pyc" or file.relative_to(root).as_posix() in excluded:
                    continue
                if _is_link(file) or any(_is_link(parent) for parent in file.parents if parent != root.parent):
                    raise WorkflowError(f"Symlink or Junction in manifest: {file}")
                try:
                    entries[file.relative_to(root).as_posix()] = _hash(file.read_bytes())
                except OSError as exc:
                    raise WorkflowError(f"Cannot hash manifest file {file}") from exc
        if not entries:
            raise WorkflowError("Empty implementation manifest")
        return entries, _hash(_canonical(entries))

    def _safe_manifest_entries(self, state):
        try:
            entries, _ = self._manifest(state)
            return entries
        except WorkflowError:
            return {}

    def _test_manifest(self, state, spec=None):
        root = self._safe_path(state["project_root"], "project_root")
        spec = spec or state.get("spec", {})
        entries = {}
        if not root.is_dir():
            return entries

        tests_dir = root / "tests"
        if tests_dir.is_dir():
            for current, dirs, files in os.walk(tests_dir, followlinks=False):
                dirs[:] = [d for d in sorted(dirs) if d != "__pycache__"]
                for name in sorted(files):
                    if name.endswith(".pyc"):
                        continue
                    file_path = Path(current) / name
                    if file_path.is_file() and not _is_link(file_path):
                        rel = file_path.relative_to(root).as_posix()
                        entries[rel] = _hash(file_path.read_bytes())

        for cmd in spec.get("verification_commands", []):
            cmd_cwd = (root / cmd.get("cwd", ".")).resolve()
            for arg in cmd.get("argv", []):
                if isinstance(arg, str):
                    for cand in (cmd_cwd / arg, root / arg):
                        if cand.is_file() and not _is_link(cand):
                            try:
                                rel = cand.resolve().relative_to(root.resolve()).as_posix()
                                if rel.endswith(".py") or "test" in rel.lower():
                                    entries[rel] = _hash(cand.read_bytes())
                            except ValueError:
                                pass
        return entries


    def _evidence(self, value, purpose=None, *, state):
        file = self._safe_path(value, "evidence path")
        roots = [self._safe_path(state["project_root"], "project_root"), self.root.parent.resolve() / "artifacts"]
        if "evidence_root" in state["spec"]:
            roots.append(self._safe_path(state["spec"]["evidence_root"], "evidence_root"))
        if not any(file.is_relative_to(root) for root in roots):
            raise WorkflowError("Evidence must stay inside project or approved artifact/evidence roots")
        if not file.is_file() or file.stat().st_size == 0:
            raise WorkflowError("Missing or empty evidence file")
        res = {"path": str(file), "sha256": _hash(file.read_bytes())}
        if purpose:
            res["purpose"] = purpose
        return res

    def _add_evidence(self, evidence_map, value, purpose=None, *, state):
        rec = self._evidence(value, purpose=purpose, state=state)
        norm = os.path.normcase(os.path.abspath(rec["path"]))
        if norm in evidence_map:
            existing = evidence_map[norm]
            if purpose:
                existing_purposes = [p.strip() for p in existing.get("purpose", "").split(",") if p.strip()]
                if purpose not in existing_purposes:
                    existing_purposes.append(purpose)
                    existing["purpose"] = ", ".join(existing_purposes)
        else:
            if "purpose" not in rec and purpose:
                rec["purpose"] = purpose
            evidence_map[norm] = rec
        return evidence_map[norm]

    def create(self, task_id, description, project_root):
        project = self._safe_path(str(Path(project_root).absolute()), "project_root")
        if not project.is_dir():
            raise WorkflowError("project_root must be an existing directory")
        with self._locked(task_id) as path:
            if path.exists():
                raise WorkflowError("Task already exists")
            state = {"schema_version": 3, "task_id": task_id, "description": _text(description, "description"),
                     "project_root": str(project), "stage": "DESIGN", "revision": 0, "events": [],
                     "critic_rounds": 0, "qa_rounds": 0, "total_cycles": 0,
                     "reject_counts": {"design": 0, "code": 0}, "actors": {}, "evidence": []}
            return self._save(path, state, "init", "orchestrator")

    def submit_spec(self, task_id, spec, actor):
        actor = _text(actor, "actor")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "DESIGN")
            self._validate_spec(spec, Path(state["project_root"]))
            if not spec.get("verification_commands"):
                raise WorkflowError("Signed verification_commands plan required")
            from harness.traceability import validate_traceability
            try:
                validate_traceability(spec)
            except ValueError as exc:
                raise WorkflowError(str(exc)) from exc
            coverage = {i for c in spec["verification_commands"] for i in c["ac_ids"]}
            if any(ac["id"] not in coverage for ac in spec["acceptance_criteria"] if ac.get("applicable", True) and ac.get("verification") != "manual_browser"):
                raise WorkflowError("Verification plan must cover every automated AC")
            policy = spec.get("fast_track")
            if policy is not None and (not isinstance(policy, dict) or policy.get("tier") != "minor" or policy.get("skip_critique") is not True or not isinstance(policy.get("reason"), str) or not policy["reason"].strip()):
                raise WorkflowError("Fast-track requires explicit minor tier, skip_critique and reason")
            if actor in {state["actors"].get("design_reviewer"), state["actors"].get("qa_auditor"), state["actors"].get("code_critic")}:
                raise WorkflowError("Maker and Checker actor must differ")
            self._clear_downstream(state)
            state.pop("design_review", None)
            state.pop("sign_off", None)
            test_manifest = self._test_manifest(state, spec)
            test_manifest_sha256 = _hash(_canonical(test_manifest))
            spec_manifest = self._safe_manifest_entries(state)
            state.update(
                spec=spec,
                spec_sha256=_hash(_canonical(spec)),
                test_manifest=test_manifest,
                test_manifest_sha256=test_manifest_sha256,
                spec_manifest=spec_manifest,
                stage="DESIGN_REVIEW",
            )
            state["actors"]["architect"] = actor
            return self._save(path, state, "spec", actor)

    def _verdict(self, value):
        if value not in {"APPROVE", "PARTIAL_APPROVE", "REJECT", "ESCALATE"}:
            raise WorkflowError("verdict must be APPROVE, PARTIAL_APPROVE, REJECT or ESCALATE")

    def _decision(self, state, phase, verdict, approved, rejected):
        if verdict == "REJECT":
            state["reject_counts"][phase] += 1
            state["stage"] = "ESCALATED" if state["reject_counts"][phase] >= 2 else rejected
        elif verdict in {"APPROVE", "PARTIAL_APPROVE"}:
            state["stage"] = approved
        else:
            state["stage"] = "ESCALATED"

    def review_design(self, task_id, verdict, actor, spec_sha256, report):
        self._verdict(verdict)
        if verdict == "PARTIAL_APPROVE":
            raise WorkflowError("Design review requires full APPROVE, REJECT or ESCALATE")
        actor = _text(actor, "actor")
        if isinstance(report, dict):
            self.validate_structured_verdict(report, kind="critique")
            report = json.dumps(report, ensure_ascii=False)
        else:
            report = _text(report, "report")
            if report.lstrip().startswith("{"):
                try:
                    parsed_report = json.loads(report)
                except Exception:
                    parsed_report = None
                if isinstance(parsed_report, dict) and "verdict" in parsed_report:
                    self.validate_structured_verdict(parsed_report, kind="critique")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "DESIGN_REVIEW")
            self._binding(state, spec_sha256, "spec_sha256")
            if actor in {state["actors"].get("architect"), state["actors"].get("builder")}:
                raise WorkflowError("Maker and Checker actor must differ")
            state["actors"]["design_reviewer"] = actor
            state["design_review"] = {"verdict": verdict, "report": report, "spec_sha256": spec_sha256}
            self._decision(state, "design", verdict, "SIGN_OFF", "DESIGN")
            return self._save(path, state, "design-review", actor)

    def sign_off(self, task_id, spec_sha256, human_message):
        message = _text(human_message, "human_message")
        # Fail closed: never infer approval from a request, refusal or condition.
        grammar = r"(?:Sếp:\s*)?(?:Duyệt|Duyệt Spec này|Duyệt bản đặc tả này|SIGN_OFF:\s*approved|Bắt đầu code đi)"
        if not re.fullmatch(grammar, message, re.I):
            raise WorkflowError("Explicit whole approval phrase required: Duyệt / Duyệt Spec này / Duyệt bản đặc tả này / SIGN_OFF: approved / Bắt đầu code đi")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "SIGN_OFF")
            self._binding(state, spec_sha256, "spec_sha256")
            from harness.validators.clean_state_verifier import CleanStateVerifier, DimensionStatus
            cs_verifier = CleanStateVerifier(project_root=Path(state["project_root"]))
            cs_report = cs_verifier.audit()
            if cs_report.overall_status != DimensionStatus.PASS:
                raise WorkflowError(f"Clean state verification failed before sign-off:\n{cs_report.summary()}")
            state["sign_off"] = {"spec_sha256": spec_sha256, "human_message": human_message,
                                 "identity_verification": "runtime supplied; not authenticated"}
            state["stage"] = "IMPLEMENTATION"
            return self._save(path, state, "sign-off", "human")

    def _verified_passing_execution_logs(
        self,
        state: dict,
        *,
        manifest_sha256: str | None = None,
    ) -> list[dict] | None:
        """Collect only verified exit_code == 0 execution receipts matching the active manifest_sha256."""
        runs = state.get("execution_runs")
        if not isinstance(runs, dict) or not runs:
            return None
        expected_manifest = (
            manifest_sha256 if manifest_sha256 is not None else state.get("manifest_sha256")
        )
        expected_spec = state.get("spec_sha256")
        passing: list[dict] = []
        evidence_root = self.root.parent / "execution_evidence"
        for rid, run in runs.items():
            if not isinstance(run, dict):
                continue
            if run.get("verified") is False:
                continue
            if expected_manifest and run.get("manifest_sha256") != expected_manifest:
                continue
            if expected_spec and run.get("spec_sha256") and run.get("spec_sha256") != expected_spec:
                continue
            ec = run.get("exit_code")
            if ec is not None:
                if isinstance(ec, int) and not isinstance(ec, bool) and ec == 0 and run.get("status") != "FAIL":
                    passing.append({"receipt_id": rid, "command_id": run.get("command_id"), "exit_code": 0})
                continue
            # Legacy state entry without cached exit_code: verify physical receipt on disk
            receipt_file = evidence_root / str(rid) / "receipt.json"
            if receipt_file.is_file():
                try:
                    rec = json.loads(receipt_file.read_text(encoding="utf-8", errors="replace"))
                    if (
                        isinstance(rec, dict)
                        and rec.get("exit_code") == 0
                        and rec.get("status") == "PASS"
                        and not rec.get("timed_out")
                        and (not expected_manifest or rec.get("manifest_sha256") == expected_manifest)
                    ):
                        passing.append({"receipt_id": rid, "command_id": run.get("command_id"), "exit_code": 0})
                except Exception:
                    continue
        return passing if passing else None

    def submit_implementation(self, task_id, actor, report, execution_logs=None):
        actor = _text(actor, "actor")
        if isinstance(report, dict):
            self.validate_structured_verdict(report, kind="critique")
            report = json.dumps(report, ensure_ascii=False)
        else:
            report = _text(report, "report")
            if report.lstrip().startswith("{"):
                try:
                    parsed_report = json.loads(report)
                except Exception:
                    parsed_report = None
                if isinstance(parsed_report, dict) and "verdict" in parsed_report:
                    self.validate_structured_verdict(parsed_report, kind="critique")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "IMPLEMENTATION")
            if actor in {state["actors"].get("design_reviewer"), state["actors"].get("qa_auditor"), state["actors"].get("code_critic")}:
                raise WorkflowError("Maker and Checker actor must differ")
            self._binding(state, state.get("sign_off", {}).get("spec_sha256"), "spec_sha256")
            approved_tests = state.get("test_manifest", {})
            if approved_tests:
                current_test_entries = self._test_manifest(state, state.get("spec"))
                for rel_path, orig_hash in approved_tests.items():
                    if current_test_entries.get(rel_path) != orig_hash:
                        raise WorkflowError("Unauthorized test tampering detected: Maker cannot modify approved acceptance tests")
            manifest, digest = self._manifest(state)
            effective_logs = (
                execution_logs
                if execution_logs is not None
                else self._verified_passing_execution_logs(state, manifest_sha256=digest)
            )
            h_audit = self.audit_handoff_text(
                report,
                base_dir=Path(state["project_root"]),
                execution_logs=effective_logs,
            )
            if h_audit["verdict"] == "REJECT":
                raise WorkflowError(f"Anti-Hallucination Guard rejected implementation report: {'; '.join(h_audit['violations'])}")
            self._clear_downstream(state)
            state.update(manifest=manifest, manifest_sha256=digest, implementation_report=report, hallucination_audit=h_audit, stage="AUDIT" if state["spec"].get("fast_track") else "CRITIQUE", evidence=[])
            state["actors"]["builder"] = actor
            return self._save(path, state, "implementation", actor)

    def _round_decision(self, state, phase, verdict, approved):
        if verdict == "REJECT":
            state[phase + "_rounds"] += 1
            state["total_cycles"] += 1
            state["stage"] = "ESCALATED" if state[phase + "_rounds"] >= 2 or state["total_cycles"] >= 3 else "IMPLEMENTATION"
        elif verdict == "ESCALATE":
            state["stage"] = "ESCALATED"
        else:
            state["stage"] = approved

    def _current_review(self, state):
        if self._manifest(state)[1] != state.get("manifest_sha256"):
            raise WorkflowError("Implementation changed since submission; return to Builder explicitly")
        if state["spec"].get("fast_track"):
            self._validate_design(state)
            return
        review = state.get("code_review", {})
        if review.get("verdict") != "APPROVE":
            raise WorkflowError("Current approved code review required")
        for key in ("spec_sha256", "manifest_sha256"):
            self._binding(state, review.get(key), key)
        actor = _text(review.get("actor"), "code critic actor")
        if actor != state["actors"].get("code_critic") or actor in {state["actors"].get("builder"), state["actors"].get("architect")}:
            raise WorkflowError("Independent code critic required")
        _text(review.get("report"), "code review report")

    def review_code(self, task_id, verdict, actor, spec_sha256, manifest_sha256, report):
        self._verdict(verdict)
        if verdict == "PARTIAL_APPROVE":
            raise WorkflowError("Code review requires full verdict")
        actor = _text(actor, "actor")
        if isinstance(report, dict):
            self.validate_structured_verdict(report, kind="critique")
            report = json.dumps(report, ensure_ascii=False)
        else:
            report = _text(report, "report")
            if report.lstrip().startswith("{"):
                try:
                    parsed_report = json.loads(report)
                except Exception:
                    parsed_report = None
                if isinstance(parsed_report, dict) and "verdict" in parsed_report:
                    self.validate_structured_verdict(parsed_report, kind="critique")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "CRITIQUE")
            for key, value in (("spec_sha256", spec_sha256), ("manifest_sha256", manifest_sha256)):
                self._binding(state, value, key)
            if self._manifest(state)[1] != manifest_sha256:
                raise WorkflowError("Implementation changed since submission")
            if actor in {state["actors"].get("architect"), state["actors"].get("builder")}:
                raise WorkflowError("Maker and Checker actor must differ")
            h_audit = self.audit_handoff_text(report, base_dir=Path(state["project_root"]))
            if verdict == "APPROVE" and h_audit["verdict"] == "REJECT":
                raise WorkflowError(f"Anti-Hallucination Guard rejected code review report: {'; '.join(h_audit['violations'])}")
            if verdict == "APPROVE":
                has_ac = bool(re.search(r"\b(?:ac\d*|acceptance\s+criteria)\b", report, re.IGNORECASE))
                has_assertion = bool(re.search(r"\b(?:test_\w*|assertion\w*)\b", report, re.IGNORECASE))
                if not (has_ac and has_assertion):
                    raise WorkflowError("Critique report must contain AC-to-Assertion mapping")
                _verify_critique_test_assertions(report, state.get("project_root"))
            state["actors"]["code_critic"] = actor
            state["code_review"] = dict(verdict=verdict, actor=actor, report=report, spec_sha256=spec_sha256, manifest_sha256=manifest_sha256, hallucination_audit=h_audit, provenance="DECLARED native actor; identity not authenticated")
            state["hallucination_audit"] = h_audit
            self._round_decision(state, "critic", verdict, "AUDIT")
            return self._save(path, state, "code-review", actor)

    def _verify_receipt(self, state, receipt_id, actor, contract):
        actor = _text(actor, "execution actor")
        if actor in {state["actors"].get("architect"), state["actors"].get("builder")}:
            raise WorkflowError("Independent execution actor required")
        if not receipt_id:
            raise WorkflowError("Execution receipt required; caller logs/exit codes are not execution evidence")
        run = state.get("execution_runs", {}).get(receipt_id)
        if not isinstance(run, dict) or run.get("actor") != actor or run.get("spec_sha256") != state["spec_sha256"] or run.get("manifest_sha256") != state["manifest_sha256"]:
            raise WorkflowError("Receipt must be recorded by workflow execute after source snapshot verification")
        from harness.execution_evidence import ExecutionEvidenceStore, EvidenceError
        if contract is not None:
            contract = dict(contract, cwd=str((Path(state["project_root"]) / contract["cwd"]).resolve()))
        try:
            store = ExecutionEvidenceStore(self.root.parent / "execution_evidence")
            receipt = store.verify(receipt_id, task_id=state["task_id"], actor=actor, spec_sha256=state["spec_sha256"], manifest_sha256=state["manifest_sha256"], command=contract)
            if contract is None:
                signed = next((c for c in state["spec"]["verification_commands"] if c["id"] == receipt["command"].get("id")), None)
                if signed is None:
                    raise WorkflowError("Browser receipt must match a signed command")
                return self._verify_receipt(state, receipt_id, actor, signed)
            return receipt
        except EvidenceError as exc:
            raise WorkflowError(str(exc)) from exc

    def execute(self, task_id, actor, command_id):
        actor = _text(actor, "actor")
        with self._locked(task_id) as path:
            state = self._load(path)
            if state["stage"] not in {"AUDIT", "AUDIT_PENDING_BROWSER"}:
                raise WorkflowError("Expected AUDIT or AUDIT_PENDING_BROWSER")
            self._current_review(state)
            if actor in {state["actors"].get("architect"), state["actors"].get("builder")}:
                raise WorkflowError("Independent QA actor required")
            contract = next((c for c in state["spec"]["verification_commands"] if c["id"] == command_id), None)
            if contract is None:
                raise WorkflowError("Unknown signed command ID")
            if state["stage"] == "AUDIT_PENDING_BROWSER":
                _, pending = self._current_audit(state, "PARTIAL_APPROVE")
                if not contract.get("browser") or not set(contract["ac_ids"]).issubset(pending):
                    raise WorkflowError("Pending stage only permits signed browser commands for pending UI ACs")
            from harness.execution_evidence import ExecutionEvidenceStore
            receipt = ExecutionEvidenceStore(self.root.parent / "execution_evidence").run(task_id=task_id, actor=actor, spec_sha256=state["spec_sha256"], manifest_sha256=state["manifest_sha256"], argv=contract["argv"], cwd=str((Path(state["project_root"]) / contract["cwd"]).resolve()), ac_ids=contract["ac_ids"], timeout=contract.get("timeout", 60), command_id=command_id, report=contract.get("report"), browser=contract.get("browser"))
            self._current_review(state)
            state.setdefault("execution_runs", {})[receipt["receipt_id"]] = dict(
                actor=actor,
                command_id=command_id,
                spec_sha256=state["spec_sha256"],
                manifest_sha256=state["manifest_sha256"],
                exit_code=receipt.get("exit_code"),
                status=receipt.get("status"),
                verified=bool(
                    receipt.get("status") == "PASS"
                    and receipt.get("exit_code") == 0
                    and not receipt.get("timed_out")
                ),
            )
            saved = self._save(path, state, "execute", actor)
            return dict(saved, execution_receipt=receipt)

    def _checks(self, checks, expected, name):
        if not isinstance(checks, list) or any(
                not isinstance(c, dict) or not isinstance(c.get("id"), str) for c in checks):
            raise WorkflowError(f"{name} require string AC IDs")
        by_id = {c["id"]: c for c in checks}
        if len(by_id) != len(checks) or set(by_id) != set(expected):
            raise WorkflowError(f"{name} must cover every required AC exactly once")
        return by_id

    def _preview_url(self, value):
        if not isinstance(value, str) or not re.fullmatch(
                r"http://(?:localhost|127\.0\.0\.1|\[::1\])(?::\d{1,5})?(?:/[^\s]*)?", value):
            raise WorkflowError("Local preview URL required")
        try:
            port = urlsplit(value).port
        except ValueError as exc:
            raise WorkflowError("Invalid preview port") from exc
        if port == 0:
            raise WorkflowError("Invalid preview port")
        return value

    def _validate_approval(self, state, payload, verdict):
        """Validate the current design, source and submitted QA evidence together."""
        if verdict not in {"APPROVE", "PARTIAL_APPROVE"} or not isinstance(payload, dict):
            raise WorkflowError("Current approved or partial QA audit required")
        self._validate_design(state)
        self._current_review(state)
        self._binding(state, payload.get("spec_sha256"), "spec_sha256")
        self._binding(state, payload.get("manifest_sha256"), "manifest_sha256")
        if self._manifest(state)[1] != state["manifest_sha256"]:
            raise WorkflowError("Implementation changed since submission; return to Builder explicitly")
        _text(payload.get("report"), "report")
        evidence_map = {}
        commands = payload.get("commands")
        if not isinstance(commands, list) or not commands:
            raise WorkflowError("Independent QA command evidence required")
        declared = state["spec"].get("verification_commands")
        if declared is not None:
            declared_by_id = {command["id"]: command for command in declared}
            required = dict(declared_by_id)
            if verdict == "PARTIAL_APPROVE":
                ui_ids = {ac["id"] for ac in state["spec"]["acceptance_criteria"] if ac["ui"]}
                required = {key: contract for key, contract in required.items() if not (contract.get("browser") and set(contract["ac_ids"]).issubset(ui_ids))}
            supplied_ids = {c.get("id") for c in commands if isinstance(c, dict)}
            if not set(required).issubset(supplied_ids) or not supplied_ids.issubset(declared_by_id) or len(supplied_ids) != len(commands):
                raise WorkflowError("QA commands must cover every required signed command exactly once")
        else:
            supplied = None
        project = self._safe_path(state["project_root"], "project_root")
        for command in commands:
            if not isinstance(command, dict):
                raise WorkflowError("Command must be an object")
            receipt = self._verify_receipt(state, command.get("receipt_id"), command.get("actor") or payload.get("actor") or state["actors"].get("qa_auditor"), declared_by_id.get(command.get("id")))
            # Receipt artifact hashes are revalidated by the execution store on every status/audit.
        preview = payload.get("preview")
        if not isinstance(preview, dict):
            raise WorkflowError("Preview checks required")
        criteria = state["spec"]["acceptance_criteria"]
        checks = self._checks(preview.get("checks"), [ac["id"] for ac in criteria], "Preview checks")
        pending = set()
        applicable_ui = False
        for ac in criteria:
            check = checks[ac["id"]]
            status = check.get("status")
            if not ac.get("applicable", True):
                if status != "N/A" or _text(check.get("reason"), "N/A reason") != ac["na_reason"].strip():
                    raise WorkflowError("Only explicitly inapplicable ACs may use signed N/A reason")
                continue
            applicable_ui |= ac["ui"]
            if status == "PASS":
                if ac["ui"]:
                    receipt = self._verify_receipt(state, check.get("receipt_id"), check.get("actor") or payload.get("actor"), None)
                    browser = receipt.get("command", {}).get("browser")
                    if not browser or not browser.get("assertions") or ac["id"] not in receipt["command"].get("ac_ids", []) or browser.get("url") != preview.get("url"):
                        raise WorkflowError("UI PASS requires recorded browser execution assertions and matching AC/URL")
                    check["provenance"] = "EXECUTED_BROWSER; actor identity DECLARED"
                self._add_evidence(evidence_map, check.get("evidence"),
                                   purpose=f"ac_check: {ac['id']}", state=state)
            elif status == "NOT_VERIFIED" and ac["ui"]:
                _text(check.get("reason"), "NOT_VERIFIED reason")
                pending.add(ac["id"])
            else:
                raise WorkflowError("Every applicable non-UI AC requires PASS evidence; UI requires PASS or NOT_VERIFIED")
        if verdict == "PARTIAL_APPROVE" and not pending:
            raise WorkflowError("PARTIAL_APPROVE requires at least one applicable UI AC NOT_VERIFIED")
        if verdict == "APPROVE" and pending:
            raise WorkflowError("Full APPROVE requires PASS evidence for all UI ACs")
        if applicable_ui:
            self._preview_url(preview.get("url"))
        component_status = {}
        functional_verified = bool(commands) and all(
            checks[ac["id"]].get("status") == "PASS"
            for ac in criteria if not ac["ui"] and ac.get("applicable", True))
        for key in ("functional", "http_smoke", "browser"):
            component = payload.get(key)
            if component is None:
                component_status[key] = "PASS" if key == "functional" and functional_verified else "NOT_VERIFIED"
                continue
            if (not isinstance(component, dict) or not isinstance(component.get("status"), str)
                    or component["status"] not in {"PASS", "NOT_VERIFIED"}):
                raise WorkflowError(f"Invalid {key} evidence status")
            if component["status"] == "PASS":
                self._add_evidence(evidence_map, component.get("evidence") or component.get("log"),
                                   purpose=key, state=state)
            else:
                _text(component.get("reason"), f"{key} NOT_VERIFIED reason")
                if key == "functional":
                    raise WorkflowError("Approval requires verified functional QA")
            component_status[key] = component["status"]
        return evidence_map, pending, component_status

    def _current_audit(self, state, verdict):
        audit = state.get("audit")
        if not isinstance(audit, dict) or audit.get("verdict") != verdict:
            raise WorkflowError("Current QA audit required")
        qa = _text(state["actors"].get("qa_auditor"), "QA actor")
        if qa in {state["actors"].get("architect"), state["actors"].get("builder")}:
            raise WorkflowError("Maker and Checker actor must differ")
        if state.get("qa_actor_id") != qa or audit.get("actor") != qa:
            raise WorkflowError("Corrupt QA actor binding")
        for record in state["evidence"]:
            if self._evidence(record["path"], state=state)["sha256"] != record["sha256"]:
                raise WorkflowError("Approved evidence changed")
        evidence_map, pending, statuses = self._validate_approval(state, audit, verdict)
        frozen = {os.path.normcase(os.path.abspath(item["path"])): item["sha256"] for item in state["evidence"]}
        if any(frozen.get(key) != record["sha256"] for key, record in evidence_map.items()):
            raise WorkflowError("Audit evidence has no current frozen binding")
        if state.get("overall_verdict") != verdict or state.get("functional_status") != statuses["functional"]:
            raise WorkflowError("Corrupt aggregate QA verdict/status")
        expected_browser = "NOT_VERIFIED" if pending else (
            "PASS" if any(ac["ui"] and ac.get("applicable", True)
                          for ac in state["spec"]["acceptance_criteria"]) else "NOT_VERIFIED")
        if state.get("browser_status") != expected_browser or state.get("http_status") != statuses["http_smoke"]:
            raise WorkflowError("Corrupt aggregate browser/HTTP status")
        return evidence_map, pending

    def audit(self, task_id, verdict, actor, payload):
        self._verdict(verdict)
        actor = _text(actor, "actor")
        if not isinstance(payload, dict):
            raise WorkflowError("audit payload must be object")
        if "structured_verdict" in payload and payload["structured_verdict"] is not None:
            self.validate_structured_verdict(payload["structured_verdict"], kind="audit")
        _text(payload.get("report"), "report")
        with self._locked(task_id) as path:
            state = self._load(path)
            if state["stage"] not in {"AUDIT", "AUDIT_PENDING_BROWSER"}:
                raise WorkflowError(f"Expected AUDIT or AUDIT_PENDING_BROWSER, got {state['stage']}")
            self._binding(state, payload.get("spec_sha256"), "spec_sha256")
            self._binding(state, payload.get("manifest_sha256"), "manifest_sha256")
            if actor in {state["actors"].get("builder"), state["actors"].get("architect")}:
                raise WorkflowError("Maker and Checker actor must differ")
            evidence_map, pending, statuses = {}, set(), {}
            verified_exec_logs = self._verified_passing_execution_logs(state)
            h_audit = self.audit_handoff_text(
                payload.get("report", ""),
                base_dir=Path(state["project_root"]),
                execution_logs=verified_exec_logs,
            )
            if verdict in {"APPROVE", "PARTIAL_APPROVE"} and h_audit["verdict"] == "REJECT":
                verdict = "REJECT"
                payload = dict(
                    payload,
                    report=(
                        (payload.get("report") or "")
                        + f"\n[Anti-Hallucination Guard Rejected: {'; '.join(h_audit['violations'])}]"
                    ),
                )
            if verdict in {"APPROVE", "PARTIAL_APPROVE"}:
                from harness.validators.clean_state_verifier import CleanStateVerifier, DimensionStatus
                cs_verifier = CleanStateVerifier(project_root=Path(state["project_root"]))
                cs_report = cs_verifier.audit()
                if cs_report.overall_status != DimensionStatus.PASS:
                    verdict = "REJECT"
                    payload = dict(payload, report=((payload.get("report") or "") + f"\n[CleanStateVerifier Rejected: dirty workspace]\n{cs_report.summary()}"))
            if verdict in {"APPROVE", "PARTIAL_APPROVE"}:
                payload = dict(payload, actor=actor)
                evidence_map, pending, statuses = self._validate_approval(state, payload, verdict)
            if verdict == "APPROVE":
                executed_cmds = payload.get("commands", [])
                skip_mutation = payload.get("skip_mutation_check", False)
                if skip_mutation:
                    is_fast_track_or_hotfix = bool(
                        state.get("spec", {}).get("fast_track")
                        or payload.get("fast_track")
                        or payload.get("hotfix")
                        or state.get("spec", {}).get("hotfix")
                        or (isinstance(state.get("spec", {}).get("fast_track"), dict) and state["spec"]["fast_track"].get("tier") == "minor")
                    )
                    if not is_fast_track_or_hotfix:
                        raise WorkflowError("skip_mutation_check is only allowed for hotfix or fast-track")
                elif executed_cmds:
                    root = Path(state["project_root"])
                    manifest = state.get("manifest", {})
                    spec_manifest = state.get("spec_manifest", {})
                    test_manifest = state.get("test_manifest", {})

                    modified_sources = []
                    for rel_path, digest in manifest.items():
                        if not rel_path.endswith(".py"):
                            continue
                        path_obj = Path(rel_path)
                        if (
                            rel_path.startswith("tests/")
                            or rel_path.startswith("test/")
                            or path_obj.name.startswith("test_")
                            or path_obj.stem.endswith("_test")
                            or rel_path in test_manifest
                        ):
                            continue
                        full_path = root / rel_path
                        if not full_path.is_file():
                            continue
                        if spec_manifest:
                            if spec_manifest.get(rel_path) != digest:
                                modified_sources.append(full_path)
                        else:
                            modified_sources.append(full_path)

                    if modified_sources:
                        from harness.validators.mutation_verifier import verify_test_lethality
                        import subprocess
                        executed_ids = {c.get("id") for c in executed_cmds if isinstance(c, dict)}
                        matching_specs = [
                            c for c in state.get("spec", {}).get("verification_commands", [])
                            if c.get("id") in executed_ids
                        ]
                        pytest_specs = [
                            c for c in matching_specs
                            if any("pytest" in str(a) or "test" in str(a).lower() for a in c.get("argv", []))
                        ]
                        chosen_spec = pytest_specs[0] if pytest_specs else (matching_specs[0] if matching_specs else None)

                        if chosen_spec and chosen_spec.get("argv"):
                            test_cmd_str = subprocess.list2cmdline(chosen_spec["argv"])
                            for src_file in modified_sources:
                                report = verify_test_lethality(str(src_file), test_cmd_str, max_mutants=3)
                                if report.total_mutants > 0:
                                    if report.score < 0.80 or not report.is_lethal:
                                        raise WorkflowError(
                                            f"Mutation testing failed: score {report.score} < 0.80 or test not lethal. Survived mutants: {report.survived}"
                                        )
            state.pop("browser_verification", None)
            state.pop("browser_verification_request", None)
            state["actors"].pop("browser_verifier", None)
            state["actors"]["qa_auditor"] = actor
            state["qa_actor_id"] = actor
            state["audit"] = json.loads(json.dumps(payload))
            state["audit"].update(verdict=verdict, actor=actor, hallucination_audit=h_audit)
            state["hallucination_audit"] = h_audit
            state["evidence"] = list(evidence_map.values())
            state["overall_verdict"] = verdict
            state["functional_status"] = statuses.get("functional", "NOT_VERIFIED")
            state["http_status"] = statuses.get("http_smoke", "NOT_VERIFIED")
            state["browser_status"] = "PASS" if verdict == "APPROVE" and any(
                ac["ui"] and ac.get("applicable", True) for ac in state["spec"]["acceptance_criteria"]) else "NOT_VERIFIED"
            approved_stage = "AUDIT_PENDING_BROWSER" if verdict == "PARTIAL_APPROVE" else "APPROVED"
            self._round_decision(state, "qa", verdict, approved_stage)
            if verdict == "REJECT":
                state["reject_counts"]["code"] += 1
            return self._save(path, state, "audit", actor)

    def verify_browser(self, task_id, actor, payload):
        """Promote a current partial audit using evidence for exactly its pending UI ACs."""
        actor = _text(actor, "actor")
        if not isinstance(payload, dict):
            raise WorkflowError("verify_browser payload must be object")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "AUDIT_PENDING_BROWSER")
            self._binding(state, payload.get("spec_sha256"), "spec_sha256")
            self._binding(state, payload.get("manifest_sha256"), "manifest_sha256")
            if actor in {state["actors"].get("builder"), state["actors"].get("architect")}:
                raise WorkflowError("Maker and Checker actor must differ")
            _, pending = self._current_audit(state, "PARTIAL_APPROVE")
            preview = payload.get("preview")
            url = payload.get("url") if "url" in payload else (
                preview.get("url") if isinstance(preview, dict) else None)
            if self._preview_url(url) != state["audit"]["preview"]["url"]:
                raise WorkflowError("Browser verification must use the same local preview URL")
            checks = payload.get("checks") if "checks" in payload else (
                preview.get("checks") if isinstance(preview, dict) else None)
            checks_by_id = self._checks(checks, pending, "Browser checks")
            for ac_id, check in checks_by_id.items():
                if check.get("status") != "PASS":
                    raise WorkflowError(f"Browser check for UI AC {ac_id} must have status PASS")
                ev_file = check.get("evidence") or check.get("screenshot") or check.get("log")
                self._evidence(ev_file, state=state)
                checks_by_id[ac_id] = dict(check, evidence=ev_file, actor=actor)
            updated = json.loads(json.dumps(state["audit"]))
            for check in updated["preview"]["checks"]:
                if check["id"] in checks_by_id:
                    check.update(checks_by_id[check["id"]])
                    check.pop("reason", None)
            # A browser result supplies only the UI evidence; independent functional QA is retained.
            updated.pop("browser", None)
            by_command = {c["id"]: c for c in updated["commands"]}
            for check in checks_by_id.values():
                receipt = self._verify_receipt(state, check.get("receipt_id"), actor, None)
                by_command[receipt["command"]["id"]] = {"id": receipt["command"]["id"], "receipt_id": check["receipt_id"], "actor": actor}
            updated["commands"] = list(by_command.values())
            evidence_map, _, statuses = self._validate_approval(state, updated, "APPROVE")
            for item in state["evidence"]:
                norm = os.path.normcase(os.path.abspath(item["path"]))
                if norm not in evidence_map:
                    evidence_map[norm] = dict(item)
            for key in ("screenshots", "logs"):
                if key in payload:
                    if not isinstance(payload[key], list):
                        raise WorkflowError(f"Browser {key} must be a list")
                    for value in payload[key]:
                        self._add_evidence(evidence_map, value, purpose=f"browser_{key}", state=state)
            updated["verdict"] = "APPROVE"
            state["audit"] = updated
            state["actors"]["browser_verifier"] = actor
            state.update(overall_verdict="APPROVE", browser_status="PASS", stage="APPROVED",
                         functional_status=statuses["functional"], http_status=statuses["http_smoke"],
                         evidence=list(evidence_map.values()), browser_verification=json.loads(json.dumps(payload)))
            if "browser_verification_request" in state:
                state["browser_verification_request"]["status"] = "COMPLETED"
            return self._save(path, state, "verify_browser", actor)

    def request_browser_verification(self, task_id, actor, report):
        """Record a request only after current independent partial QA exists."""
        actor = _text(actor, "actor")
        if isinstance(report, dict):
            self.validate_structured_verdict(report, kind="critique")
            report = json.dumps(report, ensure_ascii=False)
        else:
            report = _text(report, "report")
            if report.lstrip().startswith("{"):
                try:
                    parsed_report = json.loads(report)
                except Exception:
                    parsed_report = None
                if isinstance(parsed_report, dict) and "verdict" in parsed_report:
                    self.validate_structured_verdict(parsed_report, kind="critique")
        with self._locked(task_id) as path:
            state = self._load(path)
            self._stage(state, "AUDIT_PENDING_BROWSER")
            if actor in {state["actors"].get("builder"), state["actors"].get("architect")}:
                raise WorkflowError("Maker and Checker actor must differ")
            self._current_audit(state, "PARTIAL_APPROVE")
            state["browser_verification_request"] = {
                "report": report, "actor": actor, "status": "PENDING",
                "spec_sha256": state["spec_sha256"], "manifest_sha256": state["manifest_sha256"]}
            return self._save(path, state, "audit_pending_browser", actor)

    def revise(self, task_id, reason):
        """Invalidate design approval after an explicit architecture change request."""
        reason = _text(reason, "reason")
        with self._locked(task_id) as path:
            state = self._load(path)
            if state["stage"] == "ESCALATED":
                raise WorkflowError("Escalated task requires a new task and human direction")
            self._clear_downstream(state)
            for key in ["spec", "spec_sha256", "design_review", "sign_off"]:
                state.pop(key, None)
            state.update(stage="DESIGN", evidence=[], revision_reason=reason)
            return self._save(path, state, "revise", "orchestrator")

    def migrate_legacy(self, task_id, reason):
        """Invalidate legacy audit authority without discarding the task's provenance or counters."""
        reason = _text(reason, "reason")
        with self._locked(task_id) as path:
            state = self._load(path, allow_legacy_revalidation=True)
            if state["schema_version"] not in {1, 2}:
                raise WorkflowError("Only schema1/2 checkpoints may request explicit revalidation")
            authority_keys = self.DOWNSTREAM | {"spec", "spec_sha256", "design_review", "sign_off"}
            actors = dict(state["actors"])
            state["legacy_revalidation"] = {"previous_stage": state["stage"], "reason": reason,
                "actors": actors, "authority": {key: state[key] for key in authority_keys if key in state}}
            self._clear_downstream(state)
            state["actors"] = actors
            for key in ("spec", "spec_sha256", "design_review", "sign_off"):
                state.pop(key, None)
            state.update(schema_version=3, stage="DESIGN", revision_reason=reason, critic_rounds=state.get("critic_rounds", 0), qa_rounds=state.get("qa_rounds", state["reject_counts"]["code"]), total_cycles=state.get("total_cycles", state["reject_counts"]["code"]))
            if state["legacy_revalidation"]["previous_stage"] == "ESCALATED" or any(n >= 2 for n in state["reject_counts"].values()) or state["critic_rounds"] >= 2 or state["qa_rounds"] >= 2 or state["total_cycles"] >= 3:
                state["stage"] = "ESCALATED"
            return self._save(path, state, "migrate-legacy", "orchestrator")

    def status(self, task_id):
        with self._locked(task_id) as path:
            state = self._load(path, allow_legacy_revalidation=True)
            if state["schema_version"] < 3:
                return dict(state, verification_status="NOT_VERIFIED", read_only=True)
            if state["stage"] in {"AUDIT", "AUDIT_PENDING_BROWSER", "APPROVED"}:
                self._current_review(state)
            if state["stage"] in {"APPROVED", "AUDIT_PENDING_BROWSER"}:
                self._current_audit(state, "APPROVE" if state["stage"] == "APPROVED" else "PARTIAL_APPROVE")
            return state
