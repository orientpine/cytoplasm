"""The node runs mail_sync_watch.py as a lone copy in ~/.hermes/scripts (owner card Q60, 2026-11-16).

v2.7.41 imported mail_user_folders_mode from beside the script, so every 10-minute collection failed
there with No module named 'mail_user_folders_mode'. The copy must find the mail modules beside the
wrapper, in the live mail skill, and the holiday calendar in the release tree.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = ROOT / "skills/mail/scripts"


def _run_alone(tmp_path: Path, expression: str) -> subprocess.CompletedProcess[str]:
    alone = tmp_path / "scripts"
    alone.mkdir()
    shutil.copy2(SCRIPTS / "mail_sync_watch.py", alone / "mail_sync_watch.py")
    code = f"from pathlib import Path; import mail_sync_watch as w; print({expression})"
    return subprocess.run(
        [sys.executable, "-I", "-c", f"import sys; sys.path.insert(0, {str(alone)!r}); {code}"],
        cwd=alone, capture_output=True, text=True, timeout=60, check=False,
        env={"PATH": "/usr/bin:/bin", "HOME": str(tmp_path), "AUTOPHAGY_REPO_ROOT": str(ROOT),
             "MAIL_SYNC_WRAPPER_CLI": str(SCRIPTS / "mail_wrapper.py")},
    )


def test_a_lone_copy_of_the_watcher_reads_the_switch_from_the_mail_skill(tmp_path) -> None:
    result = _run_alone(tmp_path, "w._scope()")
    assert result.returncode == 0, result.stderr
    assert "No module named" not in result.stderr
    assert result.stdout.strip() in ("[]", "['--user-folders']")


def test_a_lone_copy_of_the_watcher_knows_a_weekday_holiday(tmp_path) -> None:
    christmas = "w._workday(w.datetime(2026, 12, 25, 10, tzinfo=w.KST), Path.home())"
    result = _run_alone(tmp_path, christmas)
    assert (result.returncode, result.stdout.strip(), result.stderr) == (0, "False", "")
