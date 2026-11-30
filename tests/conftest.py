"""Cấu hình chung cho test suite.

Chuyển dữ liệu runtime (.brain) sang thư mục tạm để test KHÔNG bao giờ ghi
vào repo — tránh việc `pytest` làm bẩn trajectories/patterns đã commit.
"""

import os
from pathlib import Path
import sys
import tempfile

os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
sys.dont_write_bytecode = True

os.environ.setdefault("HARNESS_BRAIN_DIR", tempfile.mkdtemp(prefix="harness-brain-"))

_SUITE_ROOT = Path(__file__).resolve().parent.parent
try:
    if _SUITE_ROOT == (Path.home() / ".gemini" / "config").resolve():
        os.environ.setdefault("ANTIGRAVITY_FORCE_GLOBAL_HOOK", "1")
except OSError:
    pass
