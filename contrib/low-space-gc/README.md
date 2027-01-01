# Low-space Nix cleanup

This optional T3OS user service checks the filesystem containing
`/nix/store` every five seconds, including between builds. Below 8 GiB
available, it asks Nix to reclaim enough unreachable paths to reach
12 GiB. This is a target. Live paths and concurrent writes can prevent
recovery. After a collection or failure it waits five minutes before
trying another collection.

Run one instance per machine. Collection affects the shared store and
leaves all profile generations intact. The [scheduled system job](../../docs/updates.md#automatic-nix-garbage-collection)
still applies its own retention policy. The monitor runs while the user
manager is active, including after logout on hosts with lingering enabled.

## Install

Run from this directory as the T3OS agent user with Python 3 in the
per-user profile and the Nix CLI enabled.

```sh
python3 -B -m unittest -v
systemd-analyze --user verify ./low-space-gc.service
install -Dm644 low_space_gc.py ~/.local/libexec/low_space_gc.py
install -Dm644 low-space-gc.service ~/.config/systemd/user/low-space-gc.service
systemctl --user daemon-reload
systemctl --user enable --now low-space-gc.service
systemctl --user status low-space-gc.service
```

Inspect logs with `journalctl --user -u low-space-gc.service`.
To stop the monitor and remove its files, run

```sh
systemctl --user disable --now low-space-gc.service
rm ~/.config/systemd/user/low-space-gc.service ~/.local/libexec/low_space_gc.py
systemctl --user daemon-reload
```
