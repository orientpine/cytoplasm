#!/usr/bin/env bash
# automation/provision-deploy-converge.sh — install the root-owned convergence helper
# and the root-owned copies of its dependencies.
#
# WHY the dependencies are copied rather than sourced (MD-1): the helper runs under
# sudo. If it sourced origin_snapshot.sh / release_store.py out of the deploy checkout
# or the current release, every merge would rewrite privileged code — "merge a PR"
# would become "run arbitrary code as root". Copying them here makes updating the
# privileged path a deliberate, root-only act, exactly like provision-release-store.sh
# does for the install helper.
#
# Idempotent: `install` replaces each single path, so re-running converges rather than
# accumulating. Run it again after changing any installed source.
#
# Env (test seams; default to the real node paths):
#   HELPER_PATH                  default /usr/local/libexec/autophagy-converge-origin-main
#   HELPER_LIBDIR                default /usr/local/libexec/autophagy-converge.d
#   RELEASE_FLOOR_PATH           default /var/lib/autophagy/update-trust/release-floor.json
#   LEGACY_RELEASE_FLOOR         default <private_root>/deploy-reconcile/release-floor.json
#   DEPLOY_CONVERGE_ASSUME_ROOT  override the root check for hermetic tests
set -euo pipefail

readonly REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
node_env="$(python3 "$REPO_ROOT/automation/node_config_sh.py" --print-env)"
eval "$node_env"
: "${NODE_OPS_ACCOUNT:?missing configured ops account}"
readonly HELPER_PATH="${HELPER_PATH:-/usr/local/libexec/autophagy-converge-origin-main}"
readonly HELPER_LIBDIR="${HELPER_LIBDIR:-/usr/local/libexec/autophagy-converge.d}"
readonly RELEASE_FLOOR_PATH="${RELEASE_FLOOR_PATH:-/var/lib/autophagy/update-trust/release-floor.json}"
readonly LEGACY_RELEASE_FLOOR="${LEGACY_RELEASE_FLOOR:-$NODE_PRIVATE_ROOT/deploy-reconcile/release-floor.json}"
readonly RENDER_DIR="$(mktemp -d)"
temp_lock=""
trap 'rm -rf -- "$RENDER_DIR"; if [[ -n "$temp_lock" ]]; then rm -rf -- "$temp_lock"; fi' EXIT

log() { printf '[provision-deploy-converge] %s\n' "$*"; }
die() { log "ERROR: $1" >&2; exit 1; }

is_root() {
  if [[ -n "${DEPLOY_CONVERGE_ASSUME_ROOT:-}" ]]; then
    [[ "$DEPLOY_CONVERGE_ASSUME_ROOT" == "1" ]]
  else
    [[ "$EUID" == 0 ]]
  fi
}
is_root || die "run as root: sudo bash automation/provision-deploy-converge.sh"

command -v install >/dev/null || die "required command missing: install"

readonly HELPER_SRC="$REPO_ROOT/automation/converge_origin_main.sh"
readonly SNAPSHOT_SRC="$REPO_ROOT/automation/origin_snapshot.sh"
readonly STORE_SRC="$REPO_ROOT/automation/release_store.py"
readonly PROVENANCE_SRC="$REPO_ROOT/automation/release_provenance.py"
readonly PACKAGE_INIT_SRC="$REPO_ROOT/automation/__init__.py"
readonly SIGNATURE_SRC="$REPO_ROOT/automation/git_tag_signature.py"
readonly TYPING_COMPAT_SRC="$REPO_ROOT/automation/typing_compat.py"
readonly UPDATE_TRUST_SRC="$REPO_ROOT/automation/update_trust.py"
readonly UPDATE_TRUST_STATE_SRC="$REPO_ROOT/automation/update_trust_state.py"
readonly NODE_CONFIG_SRC="$REPO_ROOT/automation/node_config.py"
readonly NODE_SEED_SRC="$REPO_ROOT/configs/node.example.toml"
for src in \
  "$HELPER_SRC" "$SNAPSHOT_SRC" "$STORE_SRC" "$PROVENANCE_SRC" \
  "$PACKAGE_INIT_SRC" "$SIGNATURE_SRC" "$TYPING_COMPAT_SRC" "$UPDATE_TRUST_SRC" \
  "$UPDATE_TRUST_STATE_SRC" "$NODE_CONFIG_SRC" "$NODE_SEED_SRC"; do
  [[ -f "$src" ]] || die "tracked source missing: $src"
done
python3 "$REPO_ROOT/automation/node_asset_renderer.py" "$HELPER_SRC" "$RENDER_DIR/helper"

# Validate the shared lock before replacing any installed helper or library.
# It is 0640 root:<ops primary group> in a 0755 root:root directory.
readonly LOCK_DIR="${LOCK_DIR:-/var/lib/autophagy-release}"
readonly LOCK="$LOCK_DIR/release-converge.lock"
lock_group="$(id -gn "$NODE_OPS_ACCOUNT")" || die "cannot resolve release lock group for $NODE_OPS_ACCOUNT"
[[ ! -L "$LOCK_DIR" ]] || die "unsafe release lock directory $LOCK_DIR"
if [[ ! -e "$LOCK_DIR" ]]; then
  install -d -m 0755 -o root -g root "$LOCK_DIR"
fi
[[ -d "$LOCK_DIR" && -O "$LOCK_DIR" && "$(stat -c %a -- "$LOCK_DIR")" == 755 ]] \
  || die "unsafe release lock directory $LOCK_DIR"
if [[ ! -e "$LOCK" && ! -L "$LOCK" ]]; then
  temp_lock="$(mktemp -d -- "$LOCK_DIR/.provision.XXXXXXXX")"
  install -m 0640 -o root -g "$lock_group" /dev/null "$temp_lock/lock"
  # Publish without replacing an inode another converger may already hold.
  ln -T -- "$temp_lock/lock" "$LOCK"
fi
[[ ! -L "$LOCK" && -f "$LOCK" && -O "$LOCK" && "$(stat -c %a -- "$LOCK")" == 640 ]] \
  || die "unsafe release lock $LOCK"
[[ "$(stat -c %G -- "$LOCK")" == "$lock_group" ]] \
  || die "unexpected release lock group on $LOCK: expected $lock_group"

install -d -m 0755 -o root -g root \
  "$(dirname "$HELPER_PATH")" "$HELPER_LIBDIR" "$HELPER_LIBDIR/automation"
install -m 0755 -o root -g root "$SNAPSHOT_SRC" "$HELPER_LIBDIR/origin_snapshot.sh"
install -m 0755 -o root -g root "$STORE_SRC" "$HELPER_LIBDIR/release_store.py"
install -m 0644 -o root -g root "$PROVENANCE_SRC" "$HELPER_LIBDIR/release_provenance.py"
install -m 0644 -o root -g root "$PACKAGE_INIT_SRC" "$HELPER_LIBDIR/automation/__init__.py"
install -m 0644 -o root -g root "$SIGNATURE_SRC" "$HELPER_LIBDIR/automation/git_tag_signature.py"
install -m 0644 -o root -g root "$TYPING_COMPAT_SRC" "$HELPER_LIBDIR/automation/typing_compat.py"
install -m 0755 -o root -g root "$UPDATE_TRUST_SRC" "$HELPER_LIBDIR/automation/update_trust.py"
# C1 anti-rollback floor. The verifier imports it, so a libdir without it turns
# every convergence into an ImportError under sudo rather than a refusal.
install -m 0644 -o root -g root "$UPDATE_TRUST_STATE_SRC" "$HELPER_LIBDIR/automation/update_trust_state.py"
install -m 0644 -o root -g root "$NODE_CONFIG_SRC" "$HELPER_LIBDIR/automation/node_config.py"
install -m 0644 -o root -g root "$NODE_SEED_SRC" "$HELPER_LIBDIR/automation/node.example.toml"

# Move the old ops-owned anchor by exact copy. Never delete the source and never replace
# an existing authoritative floor: either action could lower a value during reprovision.
install -d -m 0755 -o root -g root "$(dirname "$RELEASE_FLOOR_PATH")"
if [[ ! -e "$RELEASE_FLOOR_PATH" ]] && [[ -e "$LEGACY_RELEASE_FLOOR" ]]; then
  python3 -I - "$HELPER_LIBDIR" "$LEGACY_RELEASE_FLOOR" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[1])
from automation.update_trust_state import load_release_floor

if load_release_floor(Path(sys.argv[2])) is None:
    raise SystemExit("legacy release floor is absent")
PY
  install -m 0644 -o root -g root "$LEGACY_RELEASE_FLOOR" "$RELEASE_FLOOR_PATH"
  log "MIGRATED release floor without deleting $LEGACY_RELEASE_FLOOR"
fi

install -m 0755 -o root -g root "$RENDER_DIR/helper" "$HELPER_PATH"

log "READY helper=$HELPER_PATH libdir=$HELPER_LIBDIR locks=$LOCK_DIR"
