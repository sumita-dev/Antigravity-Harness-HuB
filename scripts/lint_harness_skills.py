#!/usr/bin/env python3
"""Validate skill metadata, relative references, and router coverage."""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import defaultdict
from pathlib import Path

# Đảm bảo UTF-8 cho Windows console
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
if hasattr(sys.stderr, "reconfigure"):
    sys.stderr.reconfigure(encoding="utf-8")

import yaml

FRONTMATTER = re.compile(r"\A---\s*\n(.*?)\n---\s*(?:\n|\Z)", re.DOTALL)
LINK = re.compile(r"!?\[[^\]]*\]\(([^)]+)\)")
LOCAL_CHECKOUT = re.compile(r"(?i)(?:file:///|[A-Z]:[/\\])[^\s)]*(?:antigravity-harness-hub|antigravity-harness)")
OBSOLETE_TOOL_OR_BRAND = re.compile(r"(?:\bview_file\b|chat\s+Claude|Claude\s+dựng)", re.IGNORECASE)
MAX_DESCRIPTION_BYTES = 350
UTF8_BOM = b"\xef\xbb\xbf"


def _owned_plugin_names(root: Path) -> set[str] | None:
    """Return Harness-owned plugin names when `root` is an installed global config target with `.harness-hub-managed.json`."""
    manifest_path = root / ".harness-hub-managed.json"
    if not manifest_path.is_file():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        files = data.get("files", {}) if isinstance(data, dict) else {}
        owned = {
            k.split("/", 2)[1]
            for k in files
            if isinstance(k, str) and k.startswith("plugins/") and len(k.split("/", 2)) >= 2
        }
        owned.add("bla-shield")
        return owned if owned else None
    except Exception:
        return None


def _discover_skill_files(root: Path) -> list[Path]:
    found: list[Path] = []
    owned_plugins = _owned_plugin_names(root)
    plugins_root = root / "plugins"
    if plugins_root.is_dir():
        for plug_dir in sorted(p for p in plugins_root.iterdir() if p.is_dir()):
            if owned_plugins is not None and plug_dir.name not in owned_plugins:
                continue
            for p in plug_dir.rglob("SKILL.md"):
                if "node_modules" not in p.parts:
                    found.append(p)
    agents_skills = root / ".agents" / "skills"
    if agents_skills.is_dir():
        for p in agents_skills.rglob("SKILL.md"):
            if "node_modules" not in p.parts:
                found.append(p)
    return sorted(found)


def lint(root: Path) -> list[str]:
    errors: list[str] = []
    skills: dict[str, list[Path]] = defaultdict(list)
    skill_files = _discover_skill_files(root)
    for path in skill_files:
        relative = path.relative_to(root).as_posix()
        text = path.read_text(encoding="utf-8")
        match = FRONTMATTER.match(text)
        if not match:
            errors.append(f"{relative}: missing or invalid YAML frontmatter")
            continue
        try:
            metadata = yaml.safe_load(match.group(1))
        except yaml.YAMLError as exc:
            errors.append(f"{relative}: invalid YAML frontmatter: {exc}")
            continue
        if not isinstance(metadata, dict):
            errors.append(f"{relative}: frontmatter must be a mapping")
            continue
        name, description = metadata.get("name"), metadata.get("description")
        if not isinstance(name, str) or not name.strip():
            errors.append(f"{relative}: missing required name")
        else:
            skills[name].append(path)
        if not isinstance(description, str) or not description.strip():
            errors.append(f"{relative}: missing required description")
        else:
            desc_bytes = len(description.encode("utf-8"))
            if desc_bytes > MAX_DESCRIPTION_BYTES:
                errors.append(
                    f"{relative}: description exceeds budget ({desc_bytes} bytes > {MAX_DESCRIPTION_BYTES} bytes)"
                )
        if LOCAL_CHECKOUT.search(text):
            errors.append(f"{relative}: contains absolute local file reference")
        obsolete_match = OBSOLETE_TOOL_OR_BRAND.search(text)
        if obsolete_match:
            errors.append(
                f"{relative}: contains obsolete tool/brand reference '{obsolete_match.group(0)}'"
            )
        for target in LINK.findall(text):
            target = target.strip().split()[0].strip("<>") if target.strip() else ""
            if not target or target.lower() in ("url", "your-url") or target.startswith(("https://", "http://", "mailto:", "#")):
                continue
            if target.startswith("file:"):
                errors.append(f"{relative}: forbidden file:/// link: {target}")
                continue
            local_target = target.split("#", 1)[0].split("?", 1)[0]
            if local_target and not (path.parent / local_target).exists():
                errors.append(f"{relative}: missing link target {target}")

    for name, paths in sorted(skills.items()):
        if len(paths) > 1:
            display = ", ".join(p.relative_to(root).as_posix() for p in paths)
            errors.append(f"duplicate skill name {name}: {display}")

    config_path = root / "configs" / "harness_config.json"
    try:
        config = json.loads(config_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return errors + [f"configs/harness_config.json: cannot read router config: {exc}"]
    routes = config.get("skill_routing", {})
    direct_only = config.get("skill_direct_only", [])
    if not isinstance(routes, dict):
        errors.append("configs/harness_config.json: skill_routing must be an object")
        routes = {}
    if not isinstance(direct_only, list) or any(not isinstance(item, str) for item in direct_only):
        errors.append("configs/harness_config.json: skill_direct_only must be a list of names")
        direct_only = []
    for name, route in routes.items():
        if name not in skills:
            errors.append(f"router route {name}: skill does not exist")
        if not isinstance(route, dict) or route.get("branch") not in ("app", "marketing"):
            errors.append(f"router route {name}: branch must be app or marketing")
        elif not isinstance(route.get("keywords"), list) or not route["keywords"]:
            errors.append(f"router route {name}: keywords must be a non-empty list")
    for name in direct_only:
        if name not in skills:
            errors.append(f"direct-only skill {name}: skill does not exist")
        if name in routes:
            errors.append(f"skill {name}: cannot be both routed and direct-only")
    for name in sorted(skills):
        if name not in routes and name not in direct_only:
            errors.append(f"skill {name}: unclassified (add a route or skill_direct_only entry)")

    plugins_dir = root / "plugins"
    owned_plugins = _owned_plugin_names(root)
    if plugins_dir.is_dir():
        for json_name in ("plugin.json", "mcp_config.json"):
            for json_path in sorted(plugins_dir.rglob(json_name)):
                if "node_modules" in json_path.parts:
                    continue
                rel_parts = json_path.relative_to(plugins_dir).parts
                if owned_plugins is not None and rel_parts and rel_parts[0] not in owned_plugins:
                    continue
                try:
                    raw = json_path.read_bytes()
                except OSError as exc:
                    errors.append(f"{json_path.relative_to(root).as_posix()}: cannot read bytes: {exc}")
                    continue
                if raw.startswith(UTF8_BOM):
                    errors.append(
                        f"{json_path.relative_to(root).as_posix()}: forbidden UTF-8 BOM (EF BB BF) detected"
                    )
    return errors


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    args = parser.parse_args()
    errors = lint(args.root.resolve())
    if errors:
        print("\n".join(f"ERROR: {error}" for error in errors))
        return 1
    print(f"Skill integrity OK: {len(_discover_skill_files(args.root.resolve()))} skills checked.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
