# The entry point is also used via nix run, which does not add the profile to PATH.
case $0 in
  */*) export PATH="${0%/*}:$PATH" ;;
esac
case ${1:-help} in
  guide)
    if [[ -f /etc/t3os/AGENTS.md ]]; then
      guide=/etc/t3os/AGENTS.md
    fi
    cat "$guide"
    ;;
  doctor)
    failed=0
    for cmd in nix t3os-fleet codex opencode git gh jq rg fd tmux python3 uv node pnpm; do
      if path=$(command -v "$cmd"); then
        printf 'ok       %-10s %s\n' "$cmd" "$path"
      else
        printf 'missing  %s\n' "$cmd"
        failed=1
      fi
    done
    if command -v t3 >/dev/null; then
      printf 'ok       %-10s %s\n' t3 "$(command -v t3)"
    elif [[ -x $HOME/.local/bin/t3 ]]; then
      echo 'optional t3 installed. Add ~/.local/bin to PATH.'
    else
      echo 'optional t3 pending. Run t3os install-t3 when online.'
    fi
    exit "$failed"
    ;;
  install-t3) shift; exec "$install_t3" install "$@" ;;
  update-t3) shift; exec "$install_t3" update "$@" ;;
  desktop)
    shift
    if ! command -v t3os-desktop >/dev/null; then
      echo "The shared desktop requires the T3OS Nixed streaming module." >&2
      exit 1
    fi
    exec t3os-desktop "$@"
    ;;
  space)
    shift
    if ! command -v t3os-space >/dev/null; then
      echo "Per-agent screens require the T3OS Nixed spaces module." >&2
      exit 1
    fi
    exec t3os-space "$@"
    ;;
  screen)
    shift
    command_prefix=()
    if [[ ${1:-} == --share ]]; then
      command_prefix=("$share_screen")
      shift
    fi
    if (( $# == 0 )); then
      echo 'Usage: t3os screen [--share] COMMAND [ARG...]' >&2
      exit 2
    fi
    if [[ -z $share_screen ]] || ! command -v xvfb-run >/dev/null; then
      echo 'A private X display requires the Linux profile.' >&2
      exit 1
    fi
    exec xvfb-run -a -s '-screen 0 1440x900x24 -nolisten tcp' -- "${command_prefix[@]}" "$@"
    ;;
  -h|--help|help)
    echo 't3os install-t3    Install T3 Code with its upstream script'
    echo 't3os update-t3 [--restart]    Update with t3 update and optionally restart the managed server'
    echo 't3os guide     Read the agent workflow'
    echo 't3os doctor    Check the tools on PATH'
    echo 't3os screen [--share] COMMAND [ARG...]    Private Linux display with optional SSH viewing'
    echo 't3os space COMMAND [ARG...]    Per-agent X11 screens with 30-minute post-use cleanup'
    echo 't3os desktop COMMAND [ARG...]    Launch on the active Sunshine desktop'
    ;;
  *) echo "Unknown command $1. Run t3os --help." >&2; exit 2 ;;
esac
