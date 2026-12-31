# Run the upstream installer once. Subsequent upgrades use the installed CLI,
# independently of NixOS generations and only as the account that owns T3 Code.
mode=${1:-}
shift || true
restart=false
if [[ $mode == update && ${1:-} == --restart ]]; then
  restart=true
  shift
fi
if (( $# )) || [[ $mode != install && $mode != update && $mode != --ensure ]]; then
  echo 'Usage: t3os install-t3 | t3os update-t3 [--restart]' >&2
  exit 2
fi
if (( EUID == 0 )); then
  echo 'Run this as the account that will use T3 Code.' >&2
  exit 1
fi

server=/etc/t3os/server.json
port=
if [[ -f $server ]] && [[ $(jq -er .user "$server") == "$(id -un)" ]]; then
  # All managed invocations use the same launcher and policy as ExecStart.
  port=$(jq -er .port "$server")
  pin=$(jq -r '.version // empty' "$server")
  if [[ -n ${T3CODE_VERSION:-} && $T3CODE_VERSION != "$pin" ]] ||
     [[ ${T3CODE_CHANNEL:-stable} != stable ]]; then
    echo 'This account follows t3os.server.version or the stable channel. Change the fleet policy first.' >&2
    exit 1
  fi
  unset T3CODE_HOME T3CODE_INSTALL_BIN_DIR T3CODE_RELEASE_BASE_URL
  export T3CODE_VERSION="$pin"
elif "$restart"; then
  echo '--restart requires the account managed by the T3OS NixOS service.' >&2
  exit 2
fi

version=${T3CODE_VERSION:-}
if [[ -n $version && ! $version =~ ^[0-9]+[.][0-9]+[.][0-9]+(-[A-Za-z0-9.-]+)?$ ]]; then
  echo 'Use a release number such as 0.1.18 for T3CODE_VERSION.' >&2
  exit 2
fi
launcher="${T3CODE_INSTALL_BIN_DIR:-$HOME/.local/bin}/t3"
unset GH_TOKEN GITHUB_TOKEN
export T3CODE_TELEMETRY_ENABLED=false

install_upstream() {
  # Pin the installer separately from the channel it resolves. This revision
  # matches https://t3.codes/install.sh as checked on 2026-12-31.
  revision=05565107229ae43017a12f14cdb3efe22280bfb9
  sha256=c2f9ff5bd69fef7e7b8f426e1d2f3b2b33c1ffc3d2e23b45961797132391e8c7
  script=$(mktemp)
  trap 'rm -f "$script"' EXIT
  curl --proto '=https' -fsSL --retry 2 --max-time 45 \
    "https://raw.githubusercontent.com/pingdotgg/t3code/$revision/scripts/install.sh" -o "$script"
  printf '%s  %s\n' "$sha256" "$script" | sha256sum -c --status - || {
    echo 'Upstream installer checksum failed. Refusing to run it.' >&2
    exit 1
  }
  sh "$script"
}

before='not installed'
if [[ -x $launcher ]]; then
  before=$(NO_COLOR=1 "$launcher" --version)
  if [[ $before != 't3 v'* ]]; then
    echo "Expected the upstream T3 Code CLI at $launcher. Check your installation." >&2
    exit 1
  fi
  if [[ -n $version && $before != "t3 v$version" ]]; then
    # Upstream refuses downgrades by default. An OS rollback cannot undo a DB migration.
    "$launcher" update "$version" </dev/null
  elif [[ $mode == update && -z $version ]]; then
    "$launcher" update --channel "${T3CODE_CHANNEL:-stable}" </dev/null
  elif [[ $mode == --ensure ]]; then
    exit 0
  fi
else
  install_upstream
fi

after=$(NO_COLOR=1 "$launcher" --version)
if [[ $after != 't3 v'* || ( -n $version && $after != "t3 v$version" ) ]]; then
  echo "Unexpected T3 Code version: $after. No service restart requested." >&2
  exit 1
fi
if [[ $mode != --ensure ]]; then
  printf '%s -> %s\n' "$before" "$after"
  if [[ -n $version ]]; then printf 'Pinned to %s.\n' "$version"; fi
fi
if "$restart"; then
  systemctl --user restart t3os.service
  curl --noproxy '*' --retry 20 --retry-connrefused --retry-delay 1 --max-time 3 \
    -fs --output /dev/null "http://127.0.0.1:$port/" || {
    echo 'Server did not respond. Check journalctl --user -u t3os.' >&2
    exit 1
  }
  systemctl --user is-active --quiet t3os.service
  echo "T3 Code is responding on 127.0.0.1:$port."
elif [[ -n $port && $mode != --ensure ]]; then
  echo 'No restart requested. When sessions can be interrupted, run systemctl --user restart t3os.'
fi
