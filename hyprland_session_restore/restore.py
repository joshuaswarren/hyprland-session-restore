"""Put the snapshotted windows back on their workspaces.

Reads the snapshot written by hyprland-session-snapshot and re-dispatches
each entry through `hyprctl dispatch exec "[workspace N silent] <cmd>"`.
Remote-multiplexed shells keep running on their hosts, so a window only
has to reattach; local shells are reopened in their recorded directory.
Windows already open are skipped. `--dry-run` prints without launching.
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

from .config import load_config, state_file

DISPATCH = ["hyprctl", "dispatch", "exec"]


def wait_for_compositor(timeout=120):
    """Block until hyprctl answers, up to `timeout` seconds."""
    deadline = time.time() + timeout
    while time.time() < deadline:
        r = subprocess.run(["hyprctl", "monitors"], capture_output=True,
                           timeout=5, check=False)
        if r.returncode == 0:
            return True
        time.sleep(2)
    return False


def wait_for_network(targets, tries=40, delay=3):
    """One reachable remote target is enough to know the network is up."""
    if not targets:
        return
    for _ in range(tries):
        for t in targets:
            r = subprocess.run(
                ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=3",
                 t, "true"], capture_output=True, timeout=8, check=False)
            if r.returncode == 0:
                return
        time.sleep(delay)


def current_clients():
    try:
        r = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True,
                           text=True, timeout=5, check=False)
        if r.returncode == 0:
            return json.loads(r.stdout)
    except (subprocess.TimeoutExpired, OSError, json.JSONDecodeError):
        pass
    return []


def _title_head(title):
    import re
    return re.sub(r"^\W+", "", title.split(":")[0].strip())


def already_open(entry, live):
    """True when a live client already covers this snapshot entry."""
    t = entry["type"]
    for c in live:
        cls, title = c.get("class", ""), c.get("title", "")
        if t == "gui" and cls == entry["class"]:
            return True
        if t == "remote" and entry["target"] and entry["target"] in title:
            return True
        if (t == "local" and entry.get("cwd")
                and os.path.basename(entry["cwd"].rstrip("/")) in title):
            return True
    return False


def launch_cmd(entry, cfg):
    """Shell command string for one entry, or None if it cannot launch."""
    t = entry["type"]
    term = cfg["terminal_launch"]
    if t == "gui":
        return entry["exec"]
    if t == "remote":
        return cfg["remote_cmd"].format(terminal=term, target=entry["target"])
    if t == "local":
        return cfg["local_cmd"].format(terminal=term, cwd=entry["cwd"])
    return None


def plan_launches(entries, live, cfg):
    """Ordered [{workspace, cmd, why}] for every restorable entry not
    already open. Unmapped and workspace-less entries are skipped."""
    plan, seen = [], set()
    for e in entries:
        t = e.get("type")
        ws = e.get("workspace")
        if t not in ("gui", "remote", "local"):
            continue
        if not isinstance(ws, int) or ws <= 0:
            continue
        key = (t, e.get("exec") or e.get("target") or e.get("cwd"))
        if key in seen:
            continue
        seen.add(key)
        if already_open(e, live):
            continue
        cmd = launch_cmd(e, cfg)
        if cmd:
            plan.append({"workspace": ws, "cmd": cmd,
                         "type": t,
                         "label": e.get("exec") or e.get("target")
                                  or e.get("cwd") or e.get("class")})
    plan.sort(key=lambda p: (p["workspace"], p["type"]))
    return plan


def dispatch(ws, cmd):
    subprocess.run(DISPATCH + [f"[workspace {ws} silent] {cmd}"],
                   capture_output=True, timeout=10, check=False)


def load_snapshot(path):
    try:
        return json.loads(Path(path).expanduser().read_text()).get("clients", [])
    except (OSError, json.JSONDecodeError) as e:
        print(f"cannot read snapshot {path}: {e}", file=sys.stderr)
        return None


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(
        description="Restore the Hyprland session from the latest snapshot")
    ap.add_argument("--config", help="config.json path")
    ap.add_argument("--file", help="snapshot JSON to restore from "
                    "(default: latest live snapshot)")
    ap.add_argument("--dry-run", action="store_true",
                    help="print planned launches without dispatching")
    ap.add_argument("--no-wait", action="store_true",
                    help="skip the compositor/network waits")
    args = ap.parse_args(argv)

    cfg, _ = load_config(args.config)
    path = args.file or state_file(cfg)
    entries = load_snapshot(path)
    if entries is None:
        return 1
    if not entries:
        print("snapshot has no clients; nothing to restore")
        return 0

    if not args.no_wait and not args.dry_run:
        if not wait_for_compositor():
            print("hyprctl did not answer; giving up", file=sys.stderr)
            return 1
        time.sleep(8)
        wait_for_network({e["target"] for e in entries
                          if e.get("type") == "remote"})

    live = current_clients()
    plan = plan_launches(entries, live, cfg)
    if not plan:
        print("nothing to launch (all windows open or unmapped)")
        return 0
    for p in plan:
        print(f"ws{p['workspace']}: [{p['type']}] {p['cmd']}")
        if not args.dry_run:
            dispatch(p["workspace"], p["cmd"])
            time.sleep(2)
    return 0


if __name__ == "__main__":
    sys.exit(main())
