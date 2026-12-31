# Invoked inside xvfb-run. The account and the authenticated SSH tunnel are the
# access boundary. No VNC TCP listener, shared clipboard or reusable password.
umask 077
session=$(mktemp -d /tmp/t3os-screen.XXXXXXXX)
export T3OS_SCREEN_SOCKET="$session/view"
wm=
vnc=
cleanup() {
  if [[ -n $vnc ]]; then kill "$vnc" 2>/dev/null || true; fi
  if [[ -n $wm ]]; then kill "$wm" 2>/dev/null || true; fi
  wait || true
  rm -rf "$session"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM HUP
openbox --sm-disable >"$session/window-manager.log" 2>&1 &
wm=$!
x0vncserver -rfbport=-1 -rfbunixpath="$T3OS_SCREEN_SOCKET" -rfbunixmode=0600 \
  -localhost -SecurityTypes=None -AcceptCutText=0 -SendCutText=0 \
  >"$session/server.log" 2>&1 &
vnc=$!
for _ in {1..100}; do
  if [[ -S $T3OS_SCREEN_SOCKET ]]; then break; fi
  if ! kill -0 "$vnc" 2>/dev/null; then break; fi
  sleep 0.05
done
if [[ ! -S $T3OS_SCREEN_SOCKET ]] || ! kill -0 "$wm" 2>/dev/null; then
  cat "$session/window-manager.log" "$session/server.log" >&2
  echo "The private screen could not be shared." >&2
  exit 1
fi
printf 'Forward this private socket over SSH while the command is running: %s\n' "$T3OS_SCREEN_SOCKET" >&2
"$@"
