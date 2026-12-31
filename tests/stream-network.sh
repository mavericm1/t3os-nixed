# Run only in tests/usb.py's offline, newly installed QEMU guest.
set -euo pipefail
[[ "$T3OS_USB_GUEST" == 1 && $(hostname) == atlas ]]
[[ $(cat /etc/t3os/enroll-repository) == example/fleet ]]
[[ $(systemd-detect-virt) == qemu || $(systemd-detect-virt) == kvm ]]
# The offline tailscale variant can have an unregistered TUN device.
if systemctl is-active --quiet tailscaled; then systemctl stop tailscaled; fi
ip netns add viewer
trap 'ip netns del viewer' EXIT
ip -n viewer link set lo up

# No external tailnet or LAN. Both links terminate inside this VM.
link() {
  ip link add "$1" type veth peer "peer-$1" netns viewer
  ip addr add "$2.1/30" dev "$1"
  ip link set "$1" up
  ip -n viewer addr add "$2.2/30" dev "peer-$1"
  ip -n viewer link set "peer-$1" up
}
link tailscale0 100.100.76
link test-lan 192.168.231

# The client has its own network namespace, including its abstract X11
# sockets. Give the agent test process the X socket in that mount namespace
# so it can still run t3os desktop and compare the server with both clients.
server=$(systemctl show -p MainPID --value t3os-sunshine)
ip netns exec viewer nsenter --target "$server" --mount runuser -l agent -c \
  "T3OS_USB_GUEST=1 nix shell --offline nixpkgs#pulseaudio nixpkgs#tigervnc nixpkgs#xprop --command \
   xvfb-run -a -s '-screen 0 1440x900x24 -nolisten tcp' python3 -B ~/streaming-test.py"
