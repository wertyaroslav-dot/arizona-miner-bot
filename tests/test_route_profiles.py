"""Э2.4 (редактор маршрута) и Э2.6 (профили шахт)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from bot.config import ConfigError, load_config
from bot.gta_mem import Vec3
from bot.profiles import (
    DEFAULT_PROFILE_NAME,
    apply_profile_to_task,
    default_profile_from_config,
    export_profile,
    import_profile,
    list_profiles,
    load_named_profile,
    load_profile_file,
    profiles_dir,
    save_profile,
)
from bot.route_editor import RouteDoc, find_issues, height_color
from bot.tasks.miner import _load_patrol_route
from tests.helpers import FakeMemory, camera_yaw, make_engine, make_miner, player_at

ROOT = Path(__file__).resolve().parent.parent


class RouteEditorTests(unittest.TestCase):
    def test_load_default_route_and_issues(self) -> None:
        doc = RouteDoc.load(ROOT / "routes" / "mine_patrol.json")
        self.assertGreater(len(doc.points), 100)
        s = doc.summary()
        self.assertEqual(s["points"], len(doc.points))
        self.assertGreater(s["length_m"], 100.0)
        self.assertIn("duplicates", s)
        self.assertIn("long_edges", s)
        self.assertIn("steep_edges", s)
        self.assertEqual(list(doc.to_dict().keys()), ["name", "points"])

    def test_find_issues_duplicates_long_steep(self) -> None:
        pts = [
            Vec3(0, 0, 0), Vec3(0.2, 0.1, 0),      # дубликат (0,1)
            Vec3(20, 0, 0),                         # длинный переход 1->2 (~19.9 м)
            Vec3(20.5, 0, 10),                      # резкий перепад высоты 2->3 (10 м)
        ]
        issues = find_issues(pts, dup_tol=1.0, max_edge=12.0, max_dz=4.0)
        self.assertEqual(issues.duplicates, {0, 1})
        self.assertIn(1, issues.long_edges)
        self.assertIn(2, issues.steep_edges)
        self.assertTrue(issues.has_any())
        self.assertEqual(len(issues.edge_lengths), 3)
        self.assertAlmostEqual(issues.edge_dz[2], 10.0)

    def test_editor_checks_loop_closure(self) -> None:
        pts = [Vec3(i * 5, 0, 0) for i in range(5)]
        self.assertEqual(find_issues(pts).long_edges, set())
        issues = find_issues(pts, loop=True)
        self.assertEqual(issues.long_edges, {4})
        self.assertEqual(issues.edge_lengths[-1], 20)

    def test_move_delete_shift_and_min_points(self) -> None:
        doc = RouteDoc([Vec3(0, 0, 0), Vec3(5, 0, 0), Vec3(10, 0, 0)], name="t")
        doc.move_point(1, 6.0, None, -2.0)
        self.assertEqual(doc.points[1], Vec3(6.0, 0.0, -2.0))
        self.assertTrue(doc.dirty)
        doc.shift(2, -1)  # [0, 10, 6]
        self.assertEqual([p.x for p in doc.points], [0.0, 10.0, 6.0])
        doc.reorder(0, 2)
        self.assertEqual([p.x for p in doc.points], [10.0, 6.0, 0.0])
        doc.delete_point(0)
        self.assertEqual(len(doc.points), 2)
        with self.assertRaises(ConfigError):
            doc.delete_point(0)

    def test_save_copy_read_by_standard_loader(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        doc = RouteDoc([Vec3(511.5, 819.25, -23.9), Vec3(512.5, 816.75, -23.7), Vec3(513.0, 814.5, -23.5)], name="копия")
        doc.move_point(0, 511.0, 820.0)
        dest = Path(tmp.name) / "route_copy.json"
        saved = doc.save_copy(dest)
        self.assertFalse(doc.dirty)
        loaded = _load_patrol_route(saved)  # штатный загрузчик задачи miner
        self.assertEqual(len(loaded), 3)
        self.assertEqual(loaded[0], Vec3(511.0, 820.0, -23.9))
        raw = json.loads(saved.read_text(encoding="utf-8"))
        self.assertEqual(raw["name"], "копия")
        self.assertEqual(len(raw["points"]), 3)

    def test_height_color(self) -> None:
        low = height_color(-35.0, -35.0, -20.0)
        high = height_color(-20.0, -35.0, -20.0)
        self.assertTrue(low.startswith("#") and len(low) == 7)
        self.assertTrue(high.startswith("#") and len(high) == 7)
        r_low, b_low = int(low[1:3], 16), int(low[5:7], 16)
        r_high, b_high = int(high[1:3], 16), int(high[5:7], 16)
        self.assertLess(r_low, b_low, "низ — синий")
        self.assertGreater(r_high, b_high, "верх — красный")


class ProfilesTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def test_default_profile_from_current_config(self) -> None:
        cfg = load_config(ROOT / "config.yaml")
        prof = default_profile_from_config(cfg)
        self.assertEqual(prof["name"], DEFAULT_PROFILE_NAME)
        self.assertEqual(prof["route_file"], "routes/mine_patrol.json")
        self.assertEqual(prof["ore_models"], [3930])
        self.assertAlmostEqual(prof["navigation"]["search_radius"], 60.0)
        self.assertIn("steer_gain", prof["navigation"])
        # профиль по умолчанию открывается по имени '' / __default__
        self.assertEqual(load_named_profile(cfg, "")["name"], DEFAULT_PROFILE_NAME)
        self.assertEqual(load_named_profile(cfg, DEFAULT_PROFILE_NAME)["name"], DEFAULT_PROFILE_NAME)

    def test_save_list_export_import(self) -> None:
        prof = {
            "name": "test-pit", "description": "тестовая шахта",
            "route_file": "routes/mine_patrol.json",
            "search_area": {"center": [520.0, 820.0], "radius": 30.0},
            "navigation": {"search_radius": 25.0, "steer_gain": -3.0, "route_loop": False},
            "ore_models": [3930],
        }
        path = save_profile(self.dir, prof)
        self.assertTrue(path.exists())
        items = list_profiles(self.dir)
        self.assertEqual([p["name"] for p in items], ["test-pit"])
        exported = export_profile(self.dir, "test-pit", self.dir / "exp" / "test-pit.json")
        self.assertTrue(exported.exists())
        # импорт под новым именем
        imported = import_profile(exported, self.dir / "other", name="test-pit-2")
        self.assertEqual(imported["name"], "test-pit-2")
        self.assertEqual(len(list_profiles(self.dir / "other")), 1)
        # нормализация/валидация
        with self.assertRaises(ConfigError):
            save_profile(self.dir, {"name": "../evil"})
        with self.assertRaises(ConfigError):
            save_profile(self.dir, {"name": "x", "search_area": {"center": [1.0], "radius": 5}})
        with self.assertRaises(ConfigError):
            load_profile_file(self.dir / "missing.json")

    def test_apply_profile_to_task(self) -> None:
        mem = FakeMemory()
        mem.player_state = player_at(0.0, 0.0, 0.0)
        mem.cam_state = camera_yaw(0.0)
        mem.ores_list = [Vec3(50.0, 0.0, 0.0), Vec3(10.0, 0.0, 0.0)]
        task, inp = make_miner(mem)
        prof = {
            "name": "p", "description": "",
            "route_file": "",
            "search_area": {"center": [15.0, 0.0], "radius": 10.0},
            "navigation": {"search_radius": 40.0, "steer_gain": -2.5, "arrive_dist": 2.0},
            "ore_models": [3930],
        }
        apply_profile_to_task(task, prof)
        self.assertAlmostEqual(task.search_radius, 40.0)
        self.assertAlmostEqual(task.steer_gain, -2.5)
        self.assertEqual(task._steer.gain, -2.5)
        self.assertEqual(task.search_area_center, (15.0, 0.0))
        self.assertAlmostEqual(task.search_area_radius, 10.0)
        self.assertIsNone(task.route)
        # руда (50,0,0) вне области поиска, (10,0,0) внутри — выбирается вторая
        from bot.tasks.base import Context
        ctx = Context(input=inp, origin=(0, 0), size=(8, 8), is_foreground=True, now=0.0)
        task._next_scan = 0.0
        task.update(ctx, None)  # type: ignore[arg-type]
        self.assertIsNotNone(task._target)
        self.assertEqual(task._target.pos, Vec3(10.0, 0.0, 0.0))

    def test_engine_profile_selection(self) -> None:
        cfg = load_config(ROOT / "config.yaml")
        pid = profiles_dir(cfg)
        prof = {"name": "engine-test", "description": "d", "route_file": "routes/mine_patrol.json",
                "search_area": None, "navigation": {"search_radius": 33.0}, "ore_models": [3930]}
        save_profile(self.dir, prof)
        eng, _ = make_engine(self.dir, extra={"profiles_dir": str(self.dir)})
        names = [n for n, _ in eng.profile_names()]
        self.assertIn(DEFAULT_PROFILE_NAME, names)
        self.assertIn("engine-test", names)
        ok, msg = eng.apply_mine_profile("engine-test")
        self.assertTrue(ok, msg)
        self.assertAlmostEqual(eng._miner_task().search_radius, 33.0)
        self.assertEqual(eng.active_profile_name, "engine-test")
        ok, _ = eng.apply_mine_profile("нет-такого")
        self.assertFalse(ok)
        ok, _ = eng.apply_mine_profile(DEFAULT_PROFILE_NAME)
        self.assertTrue(ok)
        self.assertAlmostEqual(eng._miner_task().search_radius, 60.0)

    def test_cli_profile_export_import_create(self) -> None:
        # временная копия config.yaml с profiles_dir во временной папке
        cfg_text = (ROOT / "config.yaml").read_text(encoding="utf-8")
        tmp_cfg = self.dir / "cfg.yaml"
        tmp_cfg.write_text(cfg_text + "\nprofiles_dir: '" + (self.dir / "profiles").as_posix() + "'\n", encoding="utf-8")

        def run(*args):
            return subprocess.run([sys.executable, "-m", "bot", "profile", "--config", str(tmp_cfg), *args],
                                  cwd=str(ROOT), capture_output=True, text=True, encoding="utf-8", errors="replace")

        r = run("list")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn(DEFAULT_PROFILE_NAME, r.stdout)
        r = run("create", "--name", "pit-a", "--description", "шахта A")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        r = run("export", "--name", "pit-a", "--out", str(self.dir / "pit-a.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue((self.dir / "pit-a.json").exists())
        r = run("import", "--file", str(self.dir / "pit-a.json"), "--name", "pit-b")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(sorted(p["name"] for p in list_profiles(self.dir / "profiles")), ["pit-a", "pit-b"])
        r = run("export", "--out", str(self.dir / "default.json"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        d = json.loads((self.dir / "default.json").read_text(encoding="utf-8"))
        self.assertEqual(d["name"], "config-default")
        self.assertIn("navigation", d)


if __name__ == "__main__":
    unittest.main()
