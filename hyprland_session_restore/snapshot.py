"""Snapshot every open Hyprland client, for hyprland-session-restore.

Writes <state_dir>/session-snapshot.json (atomic tmp+rename) plus a
bounded timestamped history. Never overwrites a good snapshot with an
empty or degraded session: if hyprctl fails, too few clients are open,
the compositor just started, the restore service just ran, or Hyprland is
in safe mode, the existing snapshot stays untouched. History entries are
unconditional; only the latest-file write is gated.
"""
import json
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from .config import history_dir, load_config, state_file

UID = os.getuid()
RUN = Path(f"/run/user/{UID}/hypr")
PROC = Path("/proc")


def seconds_since(epoch):
    return max(0.0, time.time() - epoch)


def boot_seconds():
    try:
        return seconds_since(float(PROC.joinpath("1/stat").read_text()
                             .rsplit(") ", 1)[1].split()[21]) / os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError, IndexError):
        return 1e9  # unknown boot time: assume the window passed


def hyprland_age(sig):
    """Seconds since instance `sig` started. Hyprland names it
    <hash>_<start epoch>_<n>; the instance dir's mtime is useless here,
    since hyprland.log inside it moves it on every write."""
    try:
        return seconds_since(float(sig.split("_")[1]))
    except (AttributeError, IndexError, ValueError):
        return 1e9


def restore_service_recent(cfg):
    """True while the restore unit ran recently or is running."""
    try:
        r = subprocess.run(
            ["systemctl", "show", cfg["restore_unit"],
             "--property=ActiveState,ExecMainExitTimestampMonotonic,"
             "InactiveEnterTimestampMonotonic", "--value"],
            capture_output=True, text=True, timeout=5, check=False)
        vals = r.stdout.split()
    except (subprocess.TimeoutExpired, OSError):
        return False
    if not vals:
        return False
    active = vals[0].strip() == "active"
    # monotonic timestamps are in usec; 0 = never
    exits = [float(v) / 1e6 for v in vals[1:] if v not in ("0", "n/a", "")]
    now_mono = time.monotonic()
    recent = any(0 <= now_mono - t < cfg["restore_grace_s"] for t in exits)
    return active or recent


def safe_mode(sig):
    """True when the Hyprland that owns instance `sig` runs with --safe-mode
    (no user config, so no real desktop). The instance's hyprland.lock
    holds its pid on the first line."""
    try:
        pid = (RUN / sig / "hyprland.lock").read_text().split()[0]
        args = (PROC / pid / "cmdline").read_bytes().split(b"\0")
    except (OSError, IndexError):
        return False
    return b"--safe-mode" in args


def previous_client_count(state):
    try:
        return len(json.loads(state.read_text()).get("clients", []))
    except (OSError, json.JSONDecodeError):
        return 0


def live_clients():
    """(sig, clients) from the newest hypr socket that answers; (None, None)."""
    if not RUN.is_dir():
        return None, None
    for d in sorted(RUN.iterdir(), key=lambda p: p.stat().st_mtime,
                    reverse=True):
        env = dict(os.environ, HYPRLAND_INSTANCE_SIGNATURE=d.name)
        try:
            r = subprocess.run(["hyprctl", "clients", "-j"], capture_output=True,
                               text=True, timeout=5, env=env, check=False)
        except (subprocess.TimeoutExpired, OSError):
            continue
        if r.returncode == 0:
            try:
                return d.name, json.loads(r.stdout)
            except json.JSONDecodeError:
                continue
    return None, None


def proc_info(pid):
    """(ppid, comm, cwd) for a pid, or (None, None, None)."""
    base = PROC / str(pid)
    try:
        stat = (base / "stat").read_text()
        ppid = int(stat.rsplit(") ", 1)[1].split()[1])
        comm = (base / "comm").read_text().strip()
    except (OSError, ValueError, IndexError):
        return None, None, None
    try:
        cwd = os.readlink(base / "cwd")
    except OSError:
        cwd = None
    return ppid, comm, cwd


def child_cwd(pid, shell_names, app_names=(), max_depth=5):
    """Working dir of the shell/app child of a terminal, not the terminal's
    own (a terminal's cwd is the launcher's, e.g. /tmp or ~)."""
    queue = [(pid, 0)]
    fallback = None
    while queue:
        cur, depth = queue.pop(0)
        if depth > max_depth:
            continue
        ppid, comm, cwd = proc_info(cur)
        if comm and cwd and cwd != "/":
            if comm in shell_names or comm in app_names:
                return cwd
            if fallback is None:
                fallback = cwd
        try:
            kids = [int(p.name) for p in PROC.iterdir()
                    if p.name.isdigit()]
        except OSError:
            kids = []
        for k in kids:
            kppid, _, _ = proc_info(k)
            if kppid == cur:
                queue.append((k, depth + 1))
    return fallback


def classify(c, cfg, cwd_resolver=None):
    """Snapshot entry for one hyprctl client dict."""
    cls = c.get("class", "")
    title = c.get("title", "")
    pid = c.get("pid")
    entry = {
        "workspace": c.get("workspace", {}).get("id"),
        "class": cls,
        "title": title,
    }
    lowered = cls.lower()
    for key, cmd in cfg["gui_launchers"].items():
        if key in lowered:
            entry["type"] = "gui"
            entry["exec"] = cmd
            return entry
    if any(t in lowered for t in cfg["terminal_classes"]):
        head = re.sub(r"^\W+", "", title.split(":")[0].strip())  # a notification bell ("🔔 work: ...") is not part of the host
        if head in cfg["remote_hosts"]:
            entry["type"] = "remote"
            entry["target"] = cfg["remote_hosts"][head]
            return entry
        if pid:
            resolve = cwd_resolver or (
                lambda p: child_cwd(p, cfg["shell_names"], cfg["app_names"]))
            cwd = resolve(pid)
            if cwd:
                entry["type"] = "local"
                entry["cwd"] = cwd
                return entry
    entry["type"] = "unmapped"
    return entry


def placeable(entries):
    """Only a window on a real workspace can be put back where it was: a
    special workspace (scratchpad) reads as a null id, and the restore's
    default put such a window on workspace 1, a second "1" in the bar.
    Non-GUI windows without a real workspace stay on record as unmapped; a
    remote target that also has a window on a real workspace restores
    once, there."""
    def real(e):
        return isinstance(e.get("workspace"), int) and e["workspace"] > 0
    on_real = {e["target"] for e in entries if e["type"] == "remote" and real(e)}
    kept = []
    for e in entries:
        if e["type"] not in ("gui", "unmapped") and not real(e):
            if e.get("target") in on_real:
                continue
            e = {**e, "type": "unmapped"}
        kept.append(e)
    return kept


def build_snapshot(sig, clients, cfg, cwd_resolver=None):
    """(snapshot dict, mapped count). Dedups GUI classes: a multi-window
    app restores once and recovers its own tabs."""
    seen_gui = set()
    out = []
    for c in clients:
        e = classify(c, cfg, cwd_resolver)
        if e["type"] == "gui":
            if e["class"] in seen_gui:
                continue
            seen_gui.add(e["class"])
        out.append(e)
    out = placeable(out)
    snap = {
        "ts": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "sig": sig,
        "clients": out,
    }
    return snap, sum(1 for c in out if c["type"] != "unmapped")


def gate_reasons(sig, clients, cfg, state):
    """Why the latest snapshot must not be overwritten, as strings; empty
    list = safe to write."""
    reasons = []
    prev = previous_client_count(state)
    age = hyprland_age(sig)
    if age < cfg["hypr_warmup_s"]:
        reasons.append(f"hyprland up {age:.0f}s <{cfg['hypr_warmup_s']}s")
    if restore_service_recent(cfg):
        reasons.append(f"{cfg['restore_unit']} active or ran <{cfg['restore_grace_s']}s ago")
    if safe_mode(sig):
        reasons.append("hyprland is running with --safe-mode")
    # a compositor crash restarts the session without a reboot: the shrink
    # gate counts from whichever came last
    since_start = min(boot_seconds(), age)
    if (since_start < cfg["boot_window_s"] and prev > 0
            and len(clients) < 0.5 * prev):
        reasons.append(
            f"{len(clients)} clients <50% of the good {prev} within "
            f"{since_start:.0f}s of boot or a compositor start")
    return reasons


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description="Snapshot open Hyprland clients")
    ap.add_argument("--config", help="config.json path")
    args = ap.parse_args(argv)

    cfg, _ = load_config(args.config)
    state = state_file(cfg)
    hist = history_dir(cfg)

    sig, clients = live_clients()
    if sig is None:
        print("no live hypr socket; snapshot untouched")
        return 0
    if len(clients) < cfg["min_clients"]:
        print(f"only {len(clients)} clients (<{cfg['min_clients']}); snapshot untouched")
        return 0

    reasons = gate_reasons(sig, clients, cfg, state)
    snap, mapped = build_snapshot(sig, clients, cfg)
    ts = snap["ts"]

    state.parent.mkdir(parents=True, exist_ok=True)
    # Timestamped history first: never destroyed by the gates.
    hist.mkdir(parents=True, exist_ok=True)
    h = hist / f"snap-{ts.replace(':', '')}.json"
    h.write_text(json.dumps(snap, indent=1))
    olds = sorted(hist.glob("snap-*.json"))
    for o in olds[:-cfg["history_keep"]]:
        o.unlink(missing_ok=True)
    if reasons:
        print("latest snapshot untouched: " + "; ".join(reasons))
        return 0
    tmp = state.with_suffix(".tmp")
    tmp.write_text(json.dumps(snap, indent=1))
    os.replace(tmp, state)
    print(f"snapshot: {len(clients)} clients ({mapped} mapped) -> {state}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
