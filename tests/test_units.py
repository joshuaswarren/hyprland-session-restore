import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hyprland_session_restore import config as cfgmod
from hyprland_session_restore.snapshot import (
    build_snapshot, classify, hyprland_age, placeable)
from hyprland_session_restore.restore import (
    already_open, launch_cmd, load_snapshot, plan_launches)

CFG = dict(cfgmod.DEFAULTS)
CFG["remote_hosts"] = {"buildhost": "buildhost", "filer": "filer"}
CFG["remote_cmd"] = "{terminal} -e ssh {target}"
CFG["local_cmd"] = "{terminal} --working-directory={cwd} -e zsh"


def client(cls, title, ws, pid=1234):
    return {"class": cls, "title": title,
            "workspace": {"id": ws}, "pid": pid}


class TestConfig(unittest.TestCase):
    def test_defaults_when_no_file(self):
        cfg, src = cfgmod.load_config("/nonexistent/path.json")
        self.assertIsNone(src)
        self.assertEqual(cfg["min_clients"], 3)
        self.assertEqual(cfg["remote_hosts"], {})

    def test_file_merges_over_defaults(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "c.json"
            p.write_text(json.dumps({"min_clients": 7,
                                     "gui_launchers": {"zathura": "zathura"}}))
            cfg, src = cfgmod.load_config(str(p))
            self.assertEqual(src, p)
            self.assertEqual(cfg["min_clients"], 7)
            # dict keys merge: default launchers stay, new one added
            self.assertIn("firefox", cfg["gui_launchers"])
            self.assertIn("zathura", cfg["gui_launchers"])

    def test_state_paths_expand(self):
        cfg = dict(DEFAULTS_SAFE())
        cfg["state_dir"] = "~/x-state"
        self.assertTrue(str(cfgmod.state_file(cfg)).startswith(
            str(Path.home())))


def DEFAULTS_SAFE():
    return cfgmod.DEFAULTS


class TestClassify(unittest.TestCase):
    def test_gui(self):
        e = classify(client("firefox", "Mozilla", 3), CFG)
        self.assertEqual(e["type"], "gui")
        self.assertEqual(e["exec"], "firefox")

    def test_remote_by_title_prefix(self):
        e = classify(client("com.mitchellh.ghostty", "buildhost: ~/src/x", 22), CFG)
        self.assertEqual(e["type"], "remote")
        self.assertEqual(e["target"], "buildhost")

    def test_remote_with_bell_prefix(self):
        e = classify(client("com.mitchellh.ghostty", "🔔 buildhost: idle", 22), CFG)
        self.assertEqual(e["type"], "remote")

    def test_local_uses_cwd_resolver(self):
        e = classify(client("com.mitchellh.ghostty", "shell", 21),
                     CFG, cwd_resolver=lambda pid: "/home/u/src/thing")
        self.assertEqual(e["type"], "local")
        self.assertEqual(e["cwd"], "/home/u/src/thing")

    def test_unmapped(self):
        e = classify(client("com.unknown.App", "x", 5), CFG)
        self.assertEqual(e["type"], "unmapped")


class TestPlaceable(unittest.TestCase):
    def test_null_workspace_remote_demoted(self):
        entries = [
            {"type": "remote", "target": "b", "workspace": None},
            {"type": "gui", "class": "firefox", "exec": "firefox", "workspace": 3},
        ]
        out = placeable(entries)
        self.assertEqual(out[0]["type"], "unmapped")
        self.assertEqual(out[1]["type"], "gui")

    def test_duplicate_remote_target_dropped(self):
        entries = [
            {"type": "remote", "target": "b", "workspace": 22},
            {"type": "remote", "target": "b", "workspace": None},
        ]
        out = placeable(entries)
        self.assertEqual(len(out), 1)


class TestBuildSnapshot(unittest.TestCase):
    def test_gui_dedup_and_mapped_count(self):
        clients = [
            client("firefox", "a", 2), client("firefox", "b", 5),
            client("com.mitchellh.ghostty", "buildhost: x", 22),
        ]
        snap, mapped = build_snapshot("sig_1700000000_1", clients, CFG,
                                      cwd_resolver=lambda p: None)
        self.assertEqual(len(snap["clients"]), 2)
        self.assertEqual(mapped, 2)


class TestHyprlandAge(unittest.TestCase):
    def test_parses_instance_signature(self):
        self.assertGreater(hyprland_age("abc_1700000000_1"), 0)
        self.assertEqual(hyprland_age("garbage"), 1e9)


class TestRestorePlan(unittest.TestCase):
    ENTRIES = [
        {"type": "gui", "class": "firefox", "exec": "firefox", "workspace": 2,
         "title": "Mozilla"},
        {"type": "remote", "target": "buildhost", "workspace": 22,
         "title": "buildhost: x"},
        {"type": "local", "cwd": "/home/u/src/thing", "workspace": 21,
         "title": "thing"},
        {"type": "unmapped", "class": "weird", "workspace": 4, "title": "w"},
        {"type": "remote", "target": "filer", "workspace": None, "title": "f"},
    ]

    def test_order_and_cmds(self):
        plan = plan_launches(self.ENTRIES, [], CFG)
        self.assertEqual([p["workspace"] for p in plan], [2, 21, 22])
        self.assertIn("firefox", plan[0]["cmd"])
        self.assertIn("--working-directory=/home/u/src/thing", plan[1]["cmd"])
        self.assertIn("ssh buildhost", plan[2]["cmd"])

    def test_skips_already_open(self):
        live = [client("firefox", "Mozilla", 2),
                client("com.mitchellh.ghostty", "buildhost: x", 22)]
        plan = plan_launches(self.ENTRIES, live, CFG)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["type"], "local")

    def test_local_skip_matches_cwd_basename(self):
        live = [client("com.mitchellh.ghostty", "omp thing running", 21)]
        plan = plan_launches(self.ENTRIES, live, CFG)
        self.assertNotIn("local", [p["type"] for p in plan])

    def test_empty_plan_when_all_open(self):
        live = [client("firefox", "x", 2),
                client("com.mitchellh.ghostty", "buildhost: x", 22),
                client("com.mitchellh.ghostty", "thing shell", 21)]
        self.assertEqual(plan_launches(self.ENTRIES, live, CFG), [])


class TestLaunchCmd(unittest.TestCase):
    def test_unmapped_returns_none(self):
        self.assertIsNone(launch_cmd({"type": "unmapped"}, CFG))


class TestLoadSnapshot(unittest.TestCase):
    def test_missing_file(self):
        self.assertIsNone(load_snapshot("/nonexistent/x.json"))

    def test_reads_clients(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "s.json"
            p.write_text(json.dumps({"clients": [{"type": "gui"}]}))
            self.assertEqual(load_snapshot(str(p)), [{"type": "gui"}])


if __name__ == "__main__":
    unittest.main()
