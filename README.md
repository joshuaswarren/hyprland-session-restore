# hyprland-session-restore

Snapshot your open Hyprland windows every few minutes and put them back on
their workspaces after a reboot or a compositor restart.

Two small programs and three user systemd units:

- `bin/hyprland-session-snapshot` — records every `hyprctl` client as a
  typed entry (GUI app, remote-multiplexed terminal, local terminal, or
  unmapped) into `~/.local/state/hyprland-session-restore/session-snapshot.json`,
  plus a bounded timestamped history.
- `bin/hyprland-session-restore` — at login, replays the snapshot:
  `hyprctl dispatch exec "[workspace N silent] <cmd>"` for each window that
  is not already open. `--dry-run` prints the plan without launching.

## Why the gates

A naive "save windows on a timer" script destroys your snapshot exactly
when you need it: the crash boots you into a safe-mode or half-started
desktop, and the next timer tick faithfully saves three windows over the
good list of twenty. The snapshot service refuses to overwrite the last
good snapshot when:

- Hyprland has been up less than `hypr_warmup_s` (default 180 s),
- the restore service ran within `restore_grace_s` (default 180 s),
- the compositor is running with `--safe-mode` (read from the instance's
  `hyprland.lock` + `/proc/<pid>/cmdline`),
- fewer than `min_clients` windows are open, or
- within `boot_window_s` of boot/compositor start the client count dropped
  below half of the previous good snapshot.

History snapshots are unconditional — you can always replay an older one
with `--file`.

## Install

```sh
# anywhere; the units below assume ~/.local/lib
mkdir -p ~/.local/lib
git clone <repo-url> ~/.local/lib/hyprland-session-restore
cp systemd/*.service systemd/*.timer ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now hyprland-session-snapshot.timer
systemctl --user enable hyprland-session-restore.service
```

Then copy `config.example.json` to
`~/.config/hyprland-session-restore/config.json` and edit.

## Config

One JSON file, every key optional. The interesting ones:

| key | meaning |
|---|---|
| `remote_hosts` | `{title-prefix: ssh-target}` — a terminal window titled `lab-node: …` is a remote shell; restore reattaches instead of relaunching |
| `remote_cmd` | command template for remote windows; `{terminal}` and `{target}` are filled |
| `local_cmd` | command template for local terminal windows; `{terminal}` and `{cwd}` are filled |
| `gui_launchers` | `{class-substring: exec}` — one restore per GUI class |
| `terminal_launch` / `terminal_classes` | your terminal emulator and the class names that identify it |
| `state_dir` | where snapshots live |

What gets classified:

- **GUI windows** are deduplicated per class — a browser restores once and
  recovers its own tabs.
- **Remote terminals** are matched by title prefix against `remote_hosts`;
  the multiplexer keeps the session alive, the window only reattaches.
- **Local terminals** get their working directory recovered by walking the
  process tree for the shell/app child (`shell_names`, `app_names`) — the
  terminal's own cwd is the launcher's, not yours.
- **Everything else** is recorded as `unmapped` — on the list, never
  launched. Windows on special/scratchpad workspaces are demoted the same
  way: they have no workspace to return to.

## Restore

Automatic at graphical-session start via the service, or by hand:

```sh
hyprland-session-restore --dry-run     # show the plan
hyprland-session-restore               # replay the latest snapshot
hyprland-session-restore --file ~/.local/state/hyprland-session-restore/session-snapshots/snap-2026-12-13T110000Z.json
```

## Requirements

`hyprctl`, `jq`-free (pure stdlib python3 ≥ 3.9), systemd --user for the
units. `ssh` only if you use `remote_hosts`.

## Tests

```sh
python3 -m unittest discover -s tests
```
