"""Exercise the portable installer without touching the user's global profile."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

import pytest

REPO = Path(__file__).resolve().parents[1]
POWERSHELL = shutil.which("pwsh") or shutil.which("powershell")
pytestmark = [
    pytest.mark.skipif(not POWERSHELL, reason="PowerShell is unavailable"),
    pytest.mark.skipif(not (REPO / "setup/setup.ps1").is_file(), reason="setup/setup.ps1 only present in source repository"),
]


def install(target, extra_args=None, extra_env=None):
    # Fail closed before invoking legacy installers that ignore destination flags.
    script = (REPO / "setup/setup.ps1").read_text(encoding="utf-8")
    assert "[string]$TargetDirectory" in script, "Portable target parameter is missing"
    assert "[switch]$SkipWatcher" in script, "SkipWatcher parameter is missing"
    cmd = [
        POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
        str(REPO / "setup/setup.ps1"), "-TargetDirectory", str(target),
        "-SkipSessionRestore"
    ]
    if extra_args:
        cmd.extend(extra_args)
    env = os.environ.copy()
    if extra_env:
        env.update(extra_env)
    return subprocess.run(
        cmd, capture_output=True, text=True, timeout=120,
        env=env,
    )


def test_portable_install_twice_preserves_config_and_runs_cli(tmp_path):
    target = tmp_path / "portable"
    target.mkdir()
    config = {"userSettings": {"themeMode": "CUSTOM", "enableTerminalSandbox": True},
              "plugins": {"private-plugin": {"enabled": True}}, "privateSetting": 42}
    (target / "config.json").write_text(json.dumps(config), encoding="utf-8")
    for _ in range(2):
        result = install(target)
        assert result.returncode == 0, result.stdout + result.stderr
    actual = json.loads((target / "config.json").read_text(encoding="utf-8-sig"))
    assert actual["userSettings"]["themeMode"] == "CUSTOM"
    assert actual["userSettings"]["enableTerminalSandbox"] is True
    assert actual["privateSetting"] == 42
    assert actual["plugins"]["private-plugin"]["enabled"] is True
    for path in ("run_harness.py", "docs/app-workflow-guide.md", "docs/marketing-workflow-guide.md",
                 "harness/app_workflow.py", "harness/marketing_workflow.py", "workflows/app_triad.py",
                 "workflows/marketing_triad.py", "tests/test_harness_core.py"):
        assert (target / path).is_file(), path
    assert "GEMINI.md" in (target / "AGENTS.md").read_text(encoding="utf-8")
    assert (target / "hooks.json").is_file()
    assert not (target / ".agents" / "hooks.json").exists()
    assert not any((path / path.name).is_dir() for path in (target / "plugins").glob("*/skills/*"))
    env = dict(os.environ, HARNESS_BRAIN_DIR=str(tmp_path / "brain"), PYTHONDONTWRITEBYTECODE="1")
    cli = subprocess.run([sys.executable, str(target / "run_harness.py"), "--help"],
                         cwd=target, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert cli.returncode == 0, cli.stderr
    assert "--marketing-workflow" in cli.stdout


def test_install_preserves_unrelated_user_plugin(tmp_path):
    target = tmp_path / "portable-with-user-plugin"
    user_plugin = target / "plugins" / "user-plugin" / "plugin.json"
    user_plugin.parent.mkdir(parents=True)
    original = b'{"name":"user-plugin","keep":true}\n'
    user_plugin.write_bytes(original)

    result = install(target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert user_plugin.read_bytes() == original
    assert (target / "plugins" / "code" / "plugin.json").is_file()


def test_install_rejects_unowned_plugin_name_conflict_without_mutation(tmp_path):
    target = tmp_path / "portable-plugin-conflict"
    conflicting = target / "plugins" / "code" / "plugin.json"
    conflicting.parent.mkdir(parents=True)
    original = b'{"name":"private-code-plugin","private":true}\n'
    conflicting.write_bytes(original)
    config = target / "config.json"
    config.write_text('{"keep":true}', encoding="utf-8")

    result = install(target)

    assert result.returncode != 0
    assert "conflict" in (result.stdout + result.stderr).lower()
    assert conflicting.read_bytes() == original
    assert config.read_text(encoding="utf-8") == '{"keep":true}'


def test_second_install_updates_only_owned_files_and_preserves_user_files(tmp_path):
    target = tmp_path / "portable-update"
    assert install(target).returncode == 0
    managed = target / "plugins" / "code" / "plugin.json"
    managed.write_text('{"locally-edited":true}', encoding="utf-8")
    user_file = target / "plugins" / "code" / "user-data.txt"
    user_file.write_text("keep me", encoding="utf-8")
    unrelated = target / "plugins" / "user-plugin" / "plugin.json"
    unrelated.parent.mkdir(parents=True)
    unrelated.write_text('{"name":"user-plugin"}', encoding="utf-8")
    obsolete = target / "plugins" / "code" / "old-managed.txt"
    obsolete.write_text("harness old", encoding="utf-8")
    manifest = json.loads((target / ".harness-hub-managed.json").read_text(encoding="utf-8"))
    manifest["files"]["plugins/code/old-managed.txt"] = __import__("hashlib").sha256(b"harness old").hexdigest()
    (target / ".harness-hub-managed.json").write_text(json.dumps(manifest), encoding="utf-8")

    result = install(target)

    assert result.returncode == 0, result.stdout + result.stderr
    assert json.loads(managed.read_text(encoding="utf-8")) == json.loads((REPO / "plugins/code/plugin.json").read_text(encoding="utf-8"))
    assert user_file.read_text(encoding="utf-8") == "keep me"
    assert unrelated.read_text(encoding="utf-8") == '{"name":"user-plugin"}'
    assert not obsolete.exists()


def test_install_failure_during_commit_rolls_back_existing_files(tmp_path):
    target = tmp_path / "portable-rollback"
    assert install(target).returncode == 0
    managed = target / "plugins" / "code" / "plugin.json"
    managed.write_text('{"updated":true}', encoding="utf-8")
    prior = managed.read_bytes()
    config = target / "config.json"
    config_before = config.read_bytes()
    manifest_before = (target / ".harness-hub-managed.json").read_bytes()

    result = install(target, extra_env={"HARNESS_SETUP_TEST_FAIL_AFTER_COPY": "1"})

    assert result.returncode != 0
    assert managed.read_bytes() == prior
    assert config.read_bytes() == config_before
    assert (target / ".harness-hub-managed.json").read_bytes() == manifest_before


@pytest.mark.parametrize("target", [REPO, REPO.parent])
def test_install_rejects_repository_and_ancestor(target):
    result = install(target)
    assert result.returncode != 0
    assert "repository" in result.stderr.lower()


@pytest.mark.parametrize("directory", ["harness", "docs", "plugins", "tests"])
@pytest.mark.parametrize("nested", [False, True])
def test_install_rejects_target_inside_packaged_source(tmp_path, directory, nested):
    fixture = tmp_path / "repo"
    (fixture / "setup").mkdir(parents=True)
    for name in ("setup.ps1", "config.json"):
        shutil.copy2(REPO / "setup" / name, fixture / "setup" / name)
    source = fixture / directory
    source.mkdir()
    (source / "keep.txt").write_text("source", encoding="utf-8")
    target = source / "installer-probe" if nested else source
    result = subprocess.run(
        [POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
         str(fixture / "setup/setup.ps1"), "-TargetDirectory", str(target), "-SkipSessionRestore"],
        capture_output=True, text=True, timeout=120,
    )
    assert result.returncode != 0
    assert "packaged source directory" in result.stderr.lower()
    assert not (target / "config.json").exists()
    assert (source / "keep.txt").read_text(encoding="utf-8") == "source"


def test_install_rejects_symlink_cleanup_target(tmp_path):
    target = tmp_path / "portable"
    outside = tmp_path / "outside"
    target.mkdir()
    outside.mkdir()
    sentinel = outside / "keep.txt"
    sentinel.write_text("keep", encoding="utf-8")
    try:
        (target / "harness").symlink_to(outside, target_is_directory=True)
    except OSError:
        pytest.skip("Creating symlinks requires an available OS privilege")
    result = install(target)
    assert result.returncode != 0
    assert sentinel.read_text(encoding="utf-8") == "keep"


def test_setup_accepts_skip_watcher_flag(tmp_path):
    target = tmp_path / "portable_skip_watcher"
    target.mkdir()
    result = install(target, extra_args=["-SkipWatcher"])
    assert result.returncode == 0, result.stderr


def test_install_preserves_vietnamese_unicode_in_custom_instructions(tmp_path):
    target = tmp_path / "portable_unicode"
    target.mkdir()

    # 1. Fresh install inherits default customInstructions with intact Vietnamese Unicode
    res = install(target, extra_args=["-SkipWatcher"])
    assert res.returncode == 0, res.stdout + res.stderr

    default_config = json.loads((REPO / "setup/config.json").read_text(encoding="utf-8"))
    expected_default_instructions = default_config["userSettings"]["customInstructions"]

    target_config_path = target / "config.json"
    assert not target_config_path.read_bytes().startswith(b"\xef\xbb\xbf"), "Config file should not have UTF-8 BOM"

    installed_config = json.loads(target_config_path.read_text(encoding="utf-8-sig"))
    actual_instructions = installed_config["userSettings"]["customInstructions"]
    assert actual_instructions == expected_default_instructions
    assert "Sếp" in actual_instructions
    assert "tiếng Việt" in actual_instructions
    assert "Xưng hô" in actual_instructions
    assert "XÆ°ng" not in actual_instructions
    assert "Sáº¿p" not in actual_instructions

    # 2. Existing custom Vietnamese instructions are preserved without Mojibake on subsequent install
    custom_vietnamese = "1/ Chỉ thị tuỳ biến: Luôn gọi Sếp là Anh, báo cáo trung thực và chính xác."
    installed_config["userSettings"]["customInstructions"] = custom_vietnamese
    target_config_path.write_text(json.dumps(installed_config, ensure_ascii=False, indent=2), encoding="utf-8")

    res2 = install(target, extra_args=["-SkipWatcher"])
    assert res2.returncode == 0, res2.stdout + res2.stderr

    assert not target_config_path.read_bytes().startswith(b"\xef\xbb\xbf"), "Config file should not have UTF-8 BOM after update"
    updated_config = json.loads(target_config_path.read_text(encoding="utf-8-sig"))
    assert updated_config["userSettings"]["customInstructions"] == custom_vietnamese



def test_install_adopts_legacy_hooks_json_matching_agent_manifest_and_rejects_foreign_hooks(tmp_path):
    """VULN-06 regression: Adopt legacy top-level hooks.json when SHA256 matches .agent/hooks.json in manifest."""
    import hashlib

    # 1. Legacy install where hooks.json was copied from an older .agent/hooks.json without manifest entry
    target = tmp_path / "portable_legacy_hooks"
    assert install(target, extra_args=["-SkipWatcher"]).returncode == 0

    legacy_bytes = b'{"auto-code-harvester":{"Stop":[{"type":"command","command":"python scripts/auto_harvest_global.py","timeout":30}]}}\n'
    legacy_hash = hashlib.sha256(legacy_bytes).hexdigest()

    (target / "hooks.json").write_bytes(legacy_bytes)
    (target / ".agents" / "hooks.json").write_bytes(legacy_bytes)

    manifest_path = target / ".harness-hub-managed.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    manifest["files"].pop("hooks.json", None)
    manifest["files"][".agents/hooks.json"] = legacy_hash
    manifest_path.write_text(json.dumps(manifest), encoding="utf-8")

    res_adopt = install(target, extra_args=["-SkipWatcher"])
    assert res_adopt.returncode == 0, res_adopt.stdout + res_adopt.stderr

    updated_manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert "hooks.json" in updated_manifest["files"]
    hooks_text = (target / "hooks.json").read_text(encoding="utf-8")
    assert "../scripts/" not in hooks_text
    assert (target / "scripts").resolve().as_posix() in hooks_text
    parsed_hooks = json.loads(hooks_text)
    assert "auto-code-harvester" in parsed_hooks
    assert not (target / ".agent").exists()
    # P0-6: Global install must NOT duplicate .agents/hooks.json alongside top-level hooks.json
    assert not (target / ".agents" / "hooks.json").exists()
    assert ".agents/hooks.json" not in updated_manifest["files"]

    # 2. Genuinely foreign/unowned hooks.json with mismatching hash still fails closed
    target_foreign = tmp_path / "portable_foreign_hooks"
    target_foreign.mkdir()
    foreign_bytes = b'{"custom-user-hook": true}\n'
    (target_foreign / "hooks.json").write_bytes(foreign_bytes)

    res_foreign = install(target_foreign, extra_args=["-SkipWatcher"])
    assert res_foreign.returncode != 0
    assert "unowned file conflict: hooks.json" in (res_foreign.stdout + res_foreign.stderr).lower()
    assert (target_foreign / "hooks.json").read_bytes() == foreign_bytes


def test_install_global_and_setup_ps1_share_ssot_manifest_without_conflict(tmp_path):
    """SSOT Sync: install-global.ps1 and setup/setup.ps1 interoperate cleanly in either order."""
    import hashlib

    install_global = REPO / "install-global.ps1"
    assert install_global.is_file()

    def run_install_global(dest):
        return subprocess.run(
            [
                POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                str(install_global), "-TargetDirectory", str(dest),
                "-SkipBackup", "-SkipWatcher",
            ],
            capture_output=True, text=True, timeout=120,
        )

    # Order 1: install-global.ps1 (with legacy duplicate skill/hook) -> setup/setup.ps1
    target1 = tmp_path / "ssot_order_1"
    legacy_dup_skill = target1 / "skills" / "universal-quality-gate" / "SKILL.md"
    legacy_dup_skill.parent.mkdir(parents=True)
    legacy_dup_skill.write_text("# legacy duplicate", encoding="utf-8")

    r1 = run_install_global(target1)
    assert r1.returncode == 0, r1.stdout + r1.stderr
    assert not legacy_dup_skill.exists(), "Legacy duplicate global skill must be removed"
    assert (target1 / "hooks.json").is_file()
    assert not (target1 / ".agents" / "hooks.json").exists()

    manifest1 = json.loads((target1 / ".harness-hub-managed.json").read_text(encoding="utf-8"))
    rendered_hooks_sha = hashlib.sha256((target1 / "hooks.json").read_bytes()).hexdigest()
    assert manifest1["files"].get("hooks.json") == rendered_hooks_sha
    assert "Global Minimal Rules" in (target1 / "GEMINI.md").read_text(encoding="utf-8")

    r2 = install(target1, extra_args=["-SkipWatcher"])
    assert r2.returncode == 0, r2.stdout + r2.stderr

    # Order 2: setup/setup.ps1 -> install-global.ps1
    target2 = tmp_path / "ssot_order_2"
    r3 = install(target2, extra_args=["-SkipWatcher"])
    assert r3.returncode == 0, r3.stdout + r3.stderr
    r4 = run_install_global(target2)
    assert r4.returncode == 0, r4.stdout + r4.stderr
    assert "Global Minimal Rules" in (target2 / "GEMINI.md").read_text(encoding="utf-8")


def test_install_global_adopts_legacy_robocopy_global_and_preserves_marketplace_plugins(tmp_path):
    """Legacy robocopy global upgrade: no manifest, 1-line skills.json, old files + Marketplace plugin."""
    import hashlib

    install_global = REPO / "install-global.ps1"
    dest = tmp_path / "legacy_robocopy_global"
    (dest / ".agents").mkdir(parents=True)
    (dest / "scripts").mkdir(parents=True)
    (dest / "plugins" / "code").mkdir(parents=True)
    (dest / "plugins" / "gdrive").mkdir(parents=True)

    # Simulate legacy install-global.ps1 artifacts without .harness-hub-managed.json
    (dest / ".agents" / "skills.json").write_text('{"entries": []}\n', encoding="utf-8")
    (dest / "hooks.json").write_text('{"legacy-harness-hook":{"Stop":[]}}\n', encoding="utf-8")
    (dest / "GEMINI.md").write_text("# Old Legacy Global GEMINI\n", encoding="utf-8")
    (dest / "scripts" / "enforce_triad_process_hook.py").write_text("# old script\n", encoding="utf-8")
    (dest / "plugins" / "code" / "plugin.json").write_text('{"name":"code","version":"0.0.1"}\n', encoding="utf-8")

    # Third-party Marketplace plugin that must remain completely untouched
    gdrive_bytes = b'{"name":"gdrive","marketplace":"official","keep":true}\n'
    (dest / "plugins" / "gdrive" / "plugin.json").write_bytes(gdrive_bytes)

    res_upgrade = subprocess.run(
        [
            POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
            str(install_global), "-TargetDirectory", str(dest),
            "-SkipBackup", "-SkipWatcher",
        ],
        capture_output=True, text=True, timeout=120,
    )
    assert res_upgrade.returncode == 0, res_upgrade.stdout + res_upgrade.stderr

    manifest_path = dest / ".harness-hub-managed.json"
    assert manifest_path.is_file()
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    files_map = manifest["files"]

    rendered_hooks_sha = hashlib.sha256((dest / "hooks.json").read_bytes()).hexdigest()
    assert files_map.get("hooks.json") == rendered_hooks_sha
    assert ".agents/skills.json" in files_map
    assert "GEMINI.md" in files_map
    assert "scripts/enforce_triad_process_hook.py" in files_map
    assert "plugins/code/plugin.json" in files_map
    assert "tools/clean-state-check.ps1" in files_map
    assert (dest / "tools" / "clean-state-check.ps1").is_file()

    # Marketplace plugin preserved untouched and not owned by Harness Hub manifest
    assert (dest / "plugins" / "gdrive" / "plugin.json").read_bytes() == gdrive_bytes
    assert "plugins/gdrive/plugin.json" not in files_map

    # Subsequent standard setup/setup.ps1 succeeds with zero conflict
    res_followup = install(dest, extra_args=["-SkipWatcher"])
    assert res_followup.returncode == 0, res_followup.stdout + res_followup.stderr
