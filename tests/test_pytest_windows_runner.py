import pytest

from scripts.run_pytest_windows import normalize_directory_mode, should_apply_low_io_priority


def test_runner_relaxes_only_private_temp_directory_mode():
    assert normalize_directory_mode(0o700) == 0o777
    assert normalize_directory_mode(0o755) == 0o755
    assert normalize_directory_mode(0o600) == 0o600


def test_should_apply_low_io_priority_local_defaults():
    assert should_apply_low_io_priority({}) is True
    assert should_apply_low_io_priority({"ANTIGRAVITY_NO_LOW_IO": "0"}) is True
    assert should_apply_low_io_priority({"ANTIGRAVITY_NO_LOW_IO": "1"}) is False


@pytest.mark.parametrize(
    ("env", "expected"),
    [
        ({"CI": "true"}, False),
        ({"CI": "TRUE"}, False),
        ({"CI": "1"}, False),
        ({"CI": "yes"}, False),
        ({"GITHUB_ACTIONS": "true"}, False),
        ({"GITHUB_ACTIONS": "1"}, False),
        ({"CI": "false", "GITHUB_ACTIONS": "false"}, True),
        ({"CI": "true", "ANTIGRAVITY_FORCE_LOW_IO": "1"}, True),
        ({"GITHUB_ACTIONS": "true", "ANTIGRAVITY_FORCE_LOW_IO": "1"}, True),
        ({"CI": "true", "ANTIGRAVITY_FORCE_LOW_IO": "1", "ANTIGRAVITY_NO_LOW_IO": "1"}, False),
    ],
)
def test_should_apply_low_io_priority_ci_detection_and_overrides(env, expected):
    assert should_apply_low_io_priority(env) is expected
