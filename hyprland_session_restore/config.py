"""Configuration for hyprland-session-restore.

One JSON file: ~/.config/hyprland-session-restore/config.json
(override with --config PATH or HYPR_SESSION_CONFIG=PATH).

Every key has a generic default; an empty file still works for the
snapshot half (everything except remote/local window restore needs no
host-specific data).
"""
import json
import os
import sys
from pathlib import Path

CONFIG_ENV = "HYPR_SESSION_CONFIG"
DEFAULT_CONFIG_PATH = Path.home() / ".config/hyprland-session-restore/config.json"

DEFAULTS = {
    # Terminal windows get special handling: remote-multiplexed shells are
    # reattached by target name, local shells are reopened in their cwd.
    # class substrings (lowercase) that identify your terminal emulator.
    "terminal_classes": [
        "ghostty", "kitty", "alacritty", "foot", "wezterm",
    ],
    # Command used to spawn a terminal for restore.
    "terminal_launch": "ghostty",
    # Title-prefix -> remote target. A terminal window whose title starts
    # with one of these prefixes is a remote-multiplexed shell (tmux, dtach,
    # a persistent ssh session manager); the window only has to reattach.
    # Example: {"work-build": "work-build", "lab": "lab"}
    "remote_hosts": {},
    # Command run inside the terminal to reattach a remote window.
    # {target} is filled from remote_hosts.
    "remote_cmd": "{terminal} -e ssh {target}",
    # Command used to reopen a local shell window, in the recorded working
    # directory. {terminal} and {cwd} are filled in; add "-e <program>" to
    # run something inside it, e.g. "{terminal} --working-directory={cwd} -e zsh".
    "local_cmd": "{terminal} --working-directory={cwd}",
    # Desktop GUI launchers: class substring (lowercase) -> Exec command.
    # One entry per class; a multi-window app restores once and recovers
    # its own tabs/state.
    "gui_launchers": {
        "firefox": "firefox",
        "chromium": "chromium",
        "obsidian": "obsidian",
        "slack": "slack",
    },
    # Snapshot gating (see snapshot.py for what each gate protects).
    "min_clients": 3,
    "history_keep": 24,
    "hypr_warmup_s": 180,
    "restore_grace_s": 180,
    "boot_window_s": 600,
    # Where snapshots live.
    "state_dir": "~/.local/state/hyprland-session-restore",
    "snapshot_name": "session-snapshot.json",
    "history_dirname": "session-snapshots",
    # systemd unit name the snapshot checks for the restore-grace gate.
    "restore_unit": "hyprland-session-restore.service",
    # Shell process names a terminal's cwd is read from.
    "shell_names": ["zsh", "bash", "nu", "fish", "sh"],
    # Programs counted as "the shell's app" when resolving a terminal's cwd
    # (their cwd is the interesting one, not the terminal's own).
    "app_names": [],
}


def _merge(base, override):
    out = dict(base)
    for key, val in override.items():
        if isinstance(val, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], val)
        else:
            out[key] = val
    return out


def load_config(path=None):
    """(config dict, source path or None). Missing file -> defaults."""
    raw = path or os.environ.get(CONFIG_ENV) or str(DEFAULT_CONFIG_PATH)
    cfg_path = Path(raw).expanduser()
    if cfg_path.is_file():
        try:
            user = json.loads(cfg_path.read_text())
        except (OSError, json.JSONDecodeError) as e:
            print(f"config {cfg_path}: {e}; using defaults", file=sys.stderr)
            user = {}
        return _merge(DEFAULTS, user), cfg_path
    return dict(DEFAULTS), None


def state_file(cfg):
    return Path(cfg["state_dir"]).expanduser() / cfg["snapshot_name"]


def history_dir(cfg):
    return Path(cfg["state_dir"]).expanduser() / cfg["history_dirname"]
