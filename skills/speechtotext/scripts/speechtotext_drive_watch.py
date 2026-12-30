#!/usr/bin/env python3
"""no-agent cron: pick up new recordings from the watched Drive folder.

Polls **Drive**, not Discord — so it is not a competing consumer of the
realtime agent's messages (설계규약 (a)). Everything else follows the watcher
contract: `~/.env.secrets` is loaded by this process (b), every credential is
handed to the child explicitly (b-2), the repo import goes through the runtime
root resolver (c), the file name is skill-unique (e), and a recording is marked
processed only after its ingest succeeded (f). One that keeps failing is tried less and
less often, and after the fifth time the owner is told once (``stt_drive.mark_failed``).
"""

from __future__ import annotations

import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Final, Protocol, cast

_LIVE_SCRIPTS: Final = "/srv/autophagy-skills/live/speechtotext/scripts"
_SCRIPTS = Path(os.environ.get("SPEECHTOTEXT_SCRIPTS", _LIVE_SCRIPTS)).expanduser()
if _SCRIPTS.is_dir() and str(_SCRIPTS) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS))
if str(Path(__file__).resolve().parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).resolve().parent))

import stt_drive  # noqa: E402
import stt_media  # noqa: E402
import stt_window_store  # noqa: E402

_RELEASE_CURRENT: Final = Path("/srv/autophagy-agent-current")
_MIRROR_CHECKOUT: Final = Path("/srv/autophagy-agents")
_SECRET_KEYS: Final = (
    "OPENAI_API_KEY",
    "DISCORD_BOT_TOKEN",
)
_CHILD_TIMEOUT: Final = 21600.0

Runner = Callable[[list[str], dict[str, str]], int]
Notify = Callable[[str], bool]


class DriveLike(Protocol):
    def ensure_folder_path(self, parts: tuple[str, ...]) -> str: ...

    def list_children(self, folder_id: str) -> list[dict[str, Any]]: ...

    def verify_owner_only(self, file_id: str) -> None: ...

    def download_file(self, file_id: str, dest: Path) -> str: ...


def _secrets(env: Mapping[str, str]) -> dict[str, str]:
    home = env.get("HOME")
    path = (Path(home) if home else Path.home()) / ".env.secrets"
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    found: dict[str, str] = {}
    for line in raw.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#") or "=" not in stripped:
            continue
        key, _, value = stripped.partition("=")
        found[key.strip()] = value.strip().strip('"').strip("'")
    return found


def child_env(env: Mapping[str, str]) -> dict[str, str]:
    """Hand every resolved credential to the child explicitly (설계규약 (b-2))."""
    environment = dict(env)
    secrets = _secrets(env)
    for key in _SECRET_KEYS:
        value = environment.get(key) or secrets.get(key, "")
        if value:
            environment[key] = value
    return environment


def cli_path(env: Mapping[str, str]) -> Path:
    override = env.get("SPEECHTOTEXT_CLI")
    if override:
        return Path(override).expanduser()
    live = Path(_LIVE_SCRIPTS) / "speechtotext_cli.py"
    if live.is_file():
        return live
    return Path(__file__).resolve().with_name("speechtotext_cli.py")


def _default_runner(argv: list[str], env: dict[str, str]) -> int:
    completed = subprocess.run(  # noqa: S603 - argv built from resolved interpreter + CLI path
        argv, env=env, check=False, timeout=_CHILD_TIMEOUT, stdout=subprocess.PIPE, text=True,
    )
    print(completed.stdout, end="")
    _move_snapshot(completed.stdout, env)
    return completed.returncode


def _move_snapshot(stdout: str, env: Mapping[str, str]) -> None:
    """CLI가 실제로 반환한 전사 경로만 사용하고 ingest의 성공·실패는 바꾸지 않는다."""
    try:
        lines = stdout.strip().splitlines()
        if not lines:
            return
        summary = cast(object, json.loads(lines[-1]))
        if not isinstance(summary, dict):
            return
        path = cast(dict[str, object], summary).get("transcript_path")
        if not isinstance(path, str):
            return
        _ = _repo_root(env)
        module = importlib.import_module("automation.stt_eval.snapshot")
        move_snapshot = cast(Callable[[Path, Mapping[str, str]], Path | None], module.move_snapshot)
        _ = move_snapshot(Path(path), env)
    except (ImportError, OSError, ValueError, TypeError) as error:
        print(f"STT-EVAL-SNAPSHOT-FAIL reason={type(error).__name__}", file=sys.stderr)


def run_once(
    *,
    client: DriveLike,
    env: Mapping[str, str],
    runner: Runner,
    now: datetime,
    notify: Notify = lambda _name: False,
) -> dict[str, object]:
    """One tick: resolve the folder, ingest what is new or due again, mark only what worked."""
    started = time.monotonic()
    moment = lambda: now + timedelta(seconds=time.monotonic() - started)  # noqa: E731 — a run may take hours
    folder_id = client.ensure_folder_path(stt_drive.folder_parts(env))
    children = client.list_children(folder_id)
    state_file = stt_drive.state_path(env)
    summary: dict[str, object] = {
        "scanned": len(children),
        "ingested": 0,
        "failed": 0,
        "skipped": 0,
    }
    stt_drive.forget_removed(state_file, frozenset(str(child.get("id", "")) for child in children))
    windows = stt_window_store.finished(env)
    for audio in stt_drive.pending(children, stt_drive.load_state(state_file)):
        stt_drive.settle_cut(state_file, audio, now=now, windows=windows)
        if stt_drive.untold(state_file, audio, now):
            stt_drive.mark_told(state_file, audio, now=now, sent=notify(audio.name))
    # The fewest failures first, so one that hangs until the timer kills the run does not hold up the others.
    for audio in sorted(stt_drive.pending(children, stt_drive.load_state(state_file)),
                        key=lambda one: stt_drive.attempts(state_file, one)):
        if stt_drive.waiting(state_file, audio, now):
            summary["waiting"] = int(cast(int, summary.get("waiting", 0))) + 1
            continue
        try:
            client.verify_owner_only(audio.file_id)
        except Exception:  # noqa: BLE001 - a shared recording is skipped, never ingested
            summary["skipped"] = int(cast(int, summary["skipped"])) + 1
            print(f"SPEECHTOTEXT-SKIP reason=not-owner-only id={audio.file_id}", file=sys.stderr)
            continue
        stt_drive.begin(state_file, audio, now=moment(), windows=stt_window_store.finished(env))
        workdir = Path(tempfile.mkdtemp(prefix="stt-drive-"))
        try:
            try:
                local = workdir / audio.name
                digest = client.download_file(audio.file_id, local)
                argv = [
                    sys.executable,
                    str(cli_path(env)),
                    "ingest",
                    "--file",
                    str(local),
                    "--label",
                    audio.label,
                ]
                try:
                    code = runner(argv, child_env(env))
                finally:
                    _record_manifest(audio, digest, local, env, now)
            except subprocess.TimeoutExpired:
                stt_drive.settle_cut(state_file, audio, now=moment(), windows=stt_window_store.finished(env))
                raise
            except Exception:
                # A download or a run that broke off still fails the tick; it does not hold up the others in the next.
                stt_drive.mark_failed(state_file, audio, now=moment())
                raise
            if code == 0:
                stt_drive.mark_processed(state_file, audio, now=now, digest=digest)
                summary["ingested"] = int(cast(int, summary["ingested"])) + 1
            else:
                summary["failed"] = int(cast(int, summary["failed"])) + 1
                print(f"SPEECHTOTEXT-INGEST-FAIL rc={code} id={audio.file_id}", file=sys.stderr)
                if code < 0:  # killed by a signal: a cut like the timer's, not the recording's own failure
                    stt_drive.settle_cut(state_file, audio, now=moment(), windows=stt_window_store.finished(env))
                else:
                    stt_drive.mark_failed(state_file, audio, now=moment())
        finally:
            shutil.rmtree(workdir, ignore_errors=True)
    return summary


def _notify(env: Mapping[str, str]) -> Notify:
    """Tell the owner, by the recording's name, that its quick tries ended and what starts them again."""
    def send(name: str) -> bool:
        try:
            _ = _repo_root(env)
            from automation.interop import owner_message  # noqa: PLC0415
            from automation.interop.owner_message import Action, OwnerMessage, Periodic, Ref  # noqa: PLC0415
            from automation.owner_notice import notify_owner  # noqa: PLC0415 - runtime-root import

            now = datetime.now(UTC)
            fact = (f"녹음 '{name}' 받아쓰기가 {stt_drive.STOP_AFTER}번 이어서 실패해 자주 다시 하는 것을 멈췄어요. "
                    "파일을 폴더에 다시 올리면 바로, 아니면 하루에 한 번 다시 해요.")
            newest = "owner-ko-v6" in getattr(owner_message, "RENDER_VERSIONS", ())
            return notify_owner(fact, message=OwnerMessage(
                render_version="owner-ko-v6" if newest else "owner-ko-v1",
                subject_key="speechtotext-drive-watch", subject="녹음 받아쓰기 멈춤",
                fact=fact, location=Ref(scope="none"),
                owner=Action("open", Ref(scope="resource", search=("Drive 녹음 폴더", name)),
                             "녹음 파일을 확인해 주세요."),
                agent_next="그대로 두면 하루에 한 번 다시 한다", recovery="not_applicable", detail=Periodic(now, now),
            ), fault=True)
        except Exception as error:  # noqa: BLE001 - a notice that cannot be made must not keep the other recordings waiting
            print(f"SPEECHTOTEXT-NOTICE-FAIL reason={type(error).__name__}", file=sys.stderr)
            return False

    return send


def _record_manifest(
    audio: stt_drive.DriveAudio, digest: str, local: Path, env: Mapping[str, str], now: datetime,
) -> None:
    """이미 Drive에 있는 원본은 업로드 없이 기록하며 ingest 결과는 바꾸지 않는다."""
    try:
        _ = _repo_root(env)
        from automation.plaud_sync.audio_manifest import ManifestEntry, record_manifest

        duration = 0
        try:
            ffprobe = stt_media.resolve_ffprobe(env, ffmpeg=stt_media.resolve_ffmpeg(env))
            if ffprobe is not None:
                duration = max(stt_media.probe_duration_ms(local, ffprobe=ffprobe) or 0, 0)
        except (OSError, ValueError, OverflowError) as error:
            print(f"SPEECHTOTEXT-DURATION-UNKNOWN reason={type(error).__name__}", file=sys.stderr)
        if duration == 0:
            print("SPEECHTOTEXT-DURATION-UNKNOWN duration_ms=0", file=sys.stderr)
        entry = ManifestEntry(digest, audio.file_id, duration, audio.label, now.isoformat(), domain="meeting")
        _ = record_manifest(entry, env)
    except Exception as error:
        reason = "STT-EVAL-ROOT-REFUSED" if str(error) == "STT-EVAL-ROOT-REFUSED" else type(error).__name__
        print(f"SPEECHTOTEXT-MANIFEST-FAIL reason={reason}", file=sys.stderr)


def _repo_root(env: Mapping[str, str]) -> str:
    root = env.get("AUTOPHAGY_RUNTIME_ROOT") or (
        str(_RELEASE_CURRENT) if _RELEASE_CURRENT.exists() else str(_MIRROR_CHECKOUT)
    )
    if root not in sys.path:
        sys.path.insert(0, root)
    return root


def _pipeline_lock(env: Mapping[str, str]):
    """파이프라인 상호배제는 speechtotext 의 것도 meeting 의 것도 아닌 공용 정의다."""
    _repo_root(env)
    from automation import pipeline_lock  # noqa: PLC0415 - runtime-root import

    return pipeline_lock


def _drive_client(env: Mapping[str, str]):
    _repo_root(env)
    from automation.drive_client import DriveClient  # noqa: PLC0415 - runtime-root import

    cache = Path(env.get("DRIVE_FOLDER_CACHE") or "~/.hermes/drive/folders.json").expanduser()
    return DriveClient(
        gws_bin=env.get("DRIVE_GWS_BIN") or env.get("DRIVE_PUBLISH_GWS_BIN") or "gws",
        folder_cache=cache,
    )


def main(argv: list[str] | None = None) -> int:
    for key, value in _secrets(os.environ).items():
        os.environ.setdefault(key, value)
    try:
        pipeline_lock = _pipeline_lock(os.environ)
    except ImportError:
        print("SPEECHTOTEXT-WATCH-BLOCK: 파이프라인 lock 을 불러오지 못해 실행하지 않았습니다.")
        return 1
    state_file = stt_drive.state_path(os.environ)
    state_file.parent.mkdir(mode=stt_drive.DIR_MODE, parents=True, exist_ok=True)
    # 회의록까지가 한 파이프라인이라 lock 도 하나다 — meeting 야간 배치와 같은 파일을 잡는다.
    with pipeline_lock.hold(os.environ) as acquired:
        if not acquired:
            print("SPEECHTOTEXT-WATCH-BUSY")
            return 0
        try:
            summary = run_once(
                client=_drive_client(os.environ),
                env=os.environ,
                runner=_default_runner,
                now=datetime.now(UTC),
                notify=_notify(os.environ),
            )
        except stt_drive.DriveScanRefused as refusal:
            print(refusal.notice)
            return refusal.exit_code
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
