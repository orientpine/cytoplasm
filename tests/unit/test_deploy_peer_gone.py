"""Deployers skip a retired peer only when the node no longer has that account.

v2.7.65 stopped in `automation/memory_curator/deploy.sh` with `sudo: unknown user peer`: the owner's
root block had removed the retired peer account and the deployer still sudoed it. `peer_gone`
(`automation/deploy_push.sh`) asks the node, as ops, for both the ops-only retirement marker and the
account's absence, so a peer that is merely retired, or a probe that fails, still runs the peer steps.
These run the real deployers and the real helper; only ssh, getent and the other bundles are replaced.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from automation.memory_provider import config as memory
from tests.unit.test_dori_deploy_switch import _rig

sys.path.insert(0, str(Path(__file__).resolve().parent))
import unit_node  # noqa: E402

REPO = Path(__file__).resolve().parents[2]

# The fake node: every call is logged as "<account> <script>"; ops scripts run for real (the probe),
# the others are only recorded unless DEPLOY_TEST_RUN_ALL is set (the memory_curator rig needs them).
SSH = """#!/usr/bin/env python3
import os, pathlib, shlex, subprocess, sys
if os.environ.get("FAKE_SSH_FAIL"):
    sys.exit(255)
parts = shlex.split(sys.argv[-1])
assert parts[:3] == ["sudo", "-n", "-u"], parts
account, script = parts[3], parts[-1]
with open(os.environ["CALLS"], "a") as log:
    log.write(account + " " + script + "\\n")
if account != "ops" and not os.environ.get("DEPLOY_TEST_RUN_ALL"):
    sys.exit(0)
home = str(pathlib.Path(os.environ["NODE_TEST_ROOT"]) / account)
sys.exit(subprocess.run(["bash", "-c", script], env={**os.environ, "HOME": home}).returncode)
"""
GETENT = """#!/usr/bin/env bash
[[ "$1 $2" == "passwd peer" && -n "${PEER_PRESENT:-}" ]] && { echo "peer:x:1003:1003::/home/peer:/bin/bash"; exit 0; }
exit "${GETENT_RC:-2}"
"""


def _node_env(tmp_path: Path) -> str:
    return (
        "print('NODE_AGENT_ACCOUNT=agent NODE_PEER_ACCOUNT=peer NODE_OPS_ACCOUNT=ops "
        f"NODE_PRIVATE_ROOT={tmp_path / 'private'} "
        "NODE_AGENT_GATEWAY_UNIT=agent-gw.service NODE_PEER_GATEWAY_UNIT=peer-gw.service')\n"
    )


def _fakes(tmp_path: Path, bin_dir: Path, *, marker: bool) -> None:
    bin_dir.mkdir(exist_ok=True)
    for name, text in (("ssh", SSH), ("getent", GETENT)):
        (bin_dir / name).write_text(text)
        (bin_dir / name).chmod(0o755)
    (tmp_path / "private").mkdir(exist_ok=True)
    if marker:
        (tmp_path / "private/peer-retired").write_text("retired")


def _accounts(tmp_path: Path) -> list[str]:
    calls = tmp_path / "calls"
    return [line.split(" ", 1)[0] for line in calls.read_text().splitlines()] if calls.exists() else []


def _probe_env(tmp_path: Path, *, present: bool, fail: bool = False, getent_rc: int = 2) -> dict[str, str]:
    bin_dir = tmp_path / "bin"
    return {
        **unit_node.env(), "HOME": str(tmp_path), "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "CALLS": str(tmp_path / "calls"), "NODE_TEST_ROOT": str(tmp_path / "node"), "GETENT_RC": str(getent_rc),
        **({"PEER_PRESENT": "1"} if present else {}), **({"FAKE_SSH_FAIL": "1"} if fail else {}),
    }


@pytest.mark.parametrize("marker, present, fail, getent_rc, gone", [
    (True, False, False, 2, True),
    (True, True, False, 2, False),
    (False, False, False, 2, False),
    (True, False, True, 2, False),
    (True, False, False, 1, False),
    (True, False, False, 3, False),
])
def test_peer_gone_needs_marker_and_absent_account(
    tmp_path: Path, marker: bool, present: bool, fail: bool, getent_rc: int, gone: bool,
) -> None:
    # Given: the real helper with the node's NODE_* values.
    _fakes(tmp_path, tmp_path / "bin", marker=marker)
    script = (
        'source "$1"; host=fake-node; NODE_PEER_ACCOUNT=peer NODE_OPS_ACCOUNT=ops NODE_PRIVATE_ROOT="$2"; '
        "peer_gone; first=$?; peer_gone; echo \"$first $?\""
    )
    # When: asked twice.
    result = subprocess.run(
        ["bash", "-c", script, "_", str(REPO / "automation/deploy_push.sh"), str(tmp_path / "private")],
        env=_probe_env(tmp_path, present=present, fail=fail, getent_rc=getent_rc), capture_output=True, text=True,
        timeout=20,
        check=False,
    )
    # Then: skip only when both hold, the node is asked once, and the skip is said once.
    want = "0 0" if gone else "1 1"
    assert result.stdout.strip() == want, result.stdout + result.stderr
    assert _accounts(tmp_path) == ([] if fail else ["ops"])
    assert result.stderr.count("PEER-RETIRED-SKIP") == (1 if gone else 0)


def test_an_inherited_cache_value_never_skips_the_node_probe(tmp_path: Path) -> None:
    # Given: the peer exists, and the caller's environment already claims it is gone.
    _fakes(tmp_path, tmp_path / "bin", marker=True)
    env = {**_probe_env(tmp_path, present=True), "_DEPLOY_PEER_GONE": "yes"}
    script = (
        'source "$1"; host=fake-node; NODE_PEER_ACCOUNT=peer NODE_OPS_ACCOUNT=ops NODE_PRIVATE_ROOT="$2"; '
        "peer_gone; echo $?"
    )
    # When
    result = subprocess.run(
        ["bash", "-c", script, "_", str(REPO / "automation/deploy_push.sh"), str(tmp_path / "private")],
        env=env, capture_output=True, text=True, timeout=20, check=False,
    )
    # Then: the node is asked and the peer is kept.
    assert result.stdout.strip() == "1", result.stdout + result.stderr
    assert _accounts(tmp_path) == ["ops"]


def _deployer_rig(tmp_path: Path, deployer: str) -> Path:
    repo = tmp_path / "repo"
    automation = repo / "automation"
    (automation / deployer).mkdir(parents=True)
    shutil.copyfile(REPO / "automation" / deployer / "deploy.sh", automation / deployer / "deploy.sh")
    (automation / "node_config_sh.py").write_text(_node_env(tmp_path))
    (automation / "deploy_provenance.sh").write_text("deploy_provenance_check() { :; }\n")
    # The real helper file keeps the real peer_gone; only the transfer is recorded through the same ssh.
    push = (REPO / "automation/deploy_push.sh").read_text()
    (automation / "deploy_push.sh").write_text(push + '\npush_file() { run_agent "true push $2"; }\n')
    (automation / "deploy_cron.sh").write_text('converge_cron() { run_agent "true cron $1"; }\n')
    (automation / "deploy_timer.sh").write_text('converge_timer() { run_agent "true timer $1"; }\n')
    (automation / "deploy_tree.sh").write_text("deploy_tree_swap() { :; }\n")
    return repo


@pytest.mark.parametrize("deployer, args", [
    ("doctor", []), ("memory_provider", []), ("selfskill_audit", []), ("skill_generation", ["--restart"]),
])
@pytest.mark.parametrize("present", [False, True])
def test_deployers_never_sudo_a_removed_peer(tmp_path: Path, deployer: str, args: list[str], present: bool) -> None:
    # Given: the peer is retired; the owner's root block removed the account or not yet.
    repo = _deployer_rig(tmp_path, deployer)
    _fakes(tmp_path, tmp_path / "bin", marker=True)
    env = {**_probe_env(tmp_path, present=present), "DEPLOY_SSH_HOST": "fake-node"}
    # When
    result = subprocess.run(
        ["bash", str(repo / "automation" / deployer / "deploy.sh"), *args],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    # Then: the deploy completes; the peer is untouched only when its account is gone.
    assert result.returncode == 0, result.stdout + result.stderr
    accounts = _accounts(tmp_path)
    assert "agent" in accounts
    assert ("peer" in accounts) is present


@pytest.mark.parametrize("present", [False, True])
def test_memory_curator_converges_agent_and_ops_without_a_removed_peer(tmp_path: Path, present: bool) -> None:
    # Given: the real deployer and config helper (the rig of test_dori_deploy_switch) with the real peer_gone.
    repo, _home, env = _rig(tmp_path, None, 97)
    automation = repo / "automation"
    (automation / "node_config_sh.py").write_text(_node_env(tmp_path))
    push = (REPO / "automation/deploy_push.sh").read_text()
    (automation / "deploy_push.sh").write_text(push + '\npush_file() { echo push >> "$CALLS"; }\n')
    _fakes(tmp_path, tmp_path / "bin", marker=True)
    (tmp_path / "node/ops/private").mkdir(parents=True)
    peer = tmp_path / "node/peer/.hermes/config.yaml"
    before = peer.read_text()
    env = {**env, **({"PEER_PRESENT": "1"} if present else {}), "DEPLOY_TEST_RUN_ALL": "1"}
    # When
    result = subprocess.run(
        ["bash", str(automation / "memory_curator/deploy.sh")],
        env=env, capture_output=True, text=True, timeout=30, check=False,
    )
    # Then: agent and ops are converged; the peer only while its account exists.
    assert result.returncode == 0, result.stdout + result.stderr
    accounts = _accounts(tmp_path)
    assert accounts.count("agent") >= 2
    assert "ops" in accounts
    assert peer.read_text() == (memory.apply_profile(before) if present else before)
    assert ("peer" in accounts) is present
