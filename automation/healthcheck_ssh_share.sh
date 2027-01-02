#!/usr/bin/env bash
# One SSH login per node per sweep. Sourced by healthcheck.sh, never executed directly.
#
# Every probe used to open its own login, about 35 per tick and 10,000 a day, and each login
# grows wireplumber, polkitd and bluetoothd a little (2027-01-02: about 6 GB in 30 days).
# Inside a sweep the probes now run as separate sessions of one connection. sshd still applies
# the key's forced command to every session, so the allowlist judges each command as before.
#
# The connection is an optimization and must never become a verdict. When it breaks, the same
# command runs again on its own login, and that answer is the one reported. Only read-only
# probes come through here; repair tickets keep their own login because a repeat would write.

# Empty outside a sweep: release-time probes and --suggest keep one login per command.
HEALTHCHECK_SSH_SHARE_DIR=""

# A fresh 0700 directory per sweep, so two sweeps can never touch each other's sockets. Without
# one the sweep still runs, one login per probe.
healthcheck_ssh_share_open() {
  HEALTHCHECK_SSH_SHARE_DIR="$(mktemp -d -t healthcheck-ssh.XXXXXX 2>/dev/null)" || HEALTHCHECK_SSH_SHARE_DIR=""
}

# A master that does not answer loses its socket, so nothing waits for it a second time.
healthcheck_ssh_disconnect() { # healthcheck_ssh_disconnect <socket>
  [[ ! -S "$1" ]] || timeout 5 ssh -S "$1" -O exit node >/dev/null 2>&1 || { rm -f -- "$1"; return 1; }
}

healthcheck_ssh_share_close() {
  local socket
  [[ -n "$HEALTHCHECK_SSH_SHARE_DIR" ]] || return 0
  for socket in "$HEALTHCHECK_SSH_SHARE_DIR"/*; do
    healthcheck_ssh_disconnect "$socket" || :
  done
  rm -rf -- "$HEALTHCHECK_SSH_SHARE_DIR"
  HEALTHCHECK_SSH_SHARE_DIR=""
}

# The keepalive ends a connection whose far side went silent in about 30 s, inside the 45 s
# probe limit: a dead connection is then rc 255, and rc 124 still means the command was slow.
# After a slow command the connection is closed, as it always was, which also ends its session.
# If even that fails the local master is stuck, so the timeout says nothing about the service.
# ssh keeps the first value it sees for an option, so the ones this relies on come first.
healthcheck_ssh_shared() { # healthcheck_ssh_shared <socket> <target> <command>
  local status=0
  timeout 45 ssh -o ControlMaster=auto -o ControlPersist=60 -o "ControlPath=$1" \
    -o ServerAliveInterval=10 -o ServerAliveCountMax=2 "${SSH_OPTIONS[@]}" "$2" "$3" 2>&1 || status=$?
  if (( status == 124 )); then
    healthcheck_ssh_disconnect "$1" || status=255
  fi
  return "$status"
}

healthcheck_ssh() { # healthcheck_ssh <target> <command>
  local target="$1" command="$2" socket="$HEALTHCHECK_SSH_SHARE_DIR/$1" output status=0

  # 90: ssh appends a 17-character suffix while binding, and a unix socket path ends at 107. Any
  # other character than these could be expanded by ssh (%) or leave the sweep's own directory (/).
  if [[ "$socket" =~ ^/[A-Za-z0-9._/-]+/healthcheck-ssh\.[A-Za-z0-9]+/[A-Za-z0-9._@-]+$ && ! -e "$socket.off" ]] &&
    (( ${#socket} <= 90 )); then
    # A stuck master would hold this pipe open for ever; the second timeout bounds the wait, and an
    # answer it cut short counts as a broken connection.
    output="$(
      healthcheck_ssh_shared "$socket" "$target" "$command" | timeout 60 cat
      ends=("${PIPESTATUS[@]}")
      (( ends[1] == 0 )) || exit 255
      exit "${ends[0]}"
    )" || status=$?
    # ssh can also lose the connection, go on alone, and leave its complaint in the answer.
    if (( status != 255 )) && [[ ! "$output" =~ mux_client_|muxserver_|Control\ ?[Ss]ocket ]]; then
      printf '%s' "$output"
      return "$status"
    fi
    # No second chance for this node in this sweep: a node that is really down then costs one
    # extra attempt, not one per probe.
    healthcheck_ssh_disconnect "$socket" || :
    : 2>/dev/null > "$socket.off" || :
    printf '[healthcheck] SSH-SHARE-OFF %s: shared connection failed, one login per probe for this sweep\n' "$target" >&2
  fi
  timeout 45 ssh "${SSH_OPTIONS[@]}" "$target" "$command" 2>&1
}
