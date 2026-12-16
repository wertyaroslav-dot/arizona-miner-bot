"""Smoke-тест меню: вкладки «Управление» (журнал решений, профили, причина остановки) и «Маршрут» (редактор)."""
from __future__ import annotations

import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

from bot.config import load_config
from bot.gta_mem import Vec3
from bot.tasks.miner import _load_patrol_route
from tests.helpers import ROOT, make_engine

try:
    import tkinter as tk
except Exception:  # pragma: no cover
    tk = None  # type: ignore[assignment]


class GuiSmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        if tk is None:
            self.skipTest("tkinter недоступен")
        try:
            probe = tk.Tk()
            probe.destroy()
        except tk.TclError:
            self.skipTest("нет графической сессии для tkinter")
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = load_config(ROOT / "config.yaml")
        self.cfg["profiles_dir"] = str(self.dir / "profiles")
        self.engine, self.cap = make_engine(self.dir, extra={"profiles_dir": str(self.dir / "profiles")})

    def _make_menu(self):
        from bot.gui import BotMenu
        import logging

        return BotMenu(self.cfg, logging.getLogger("test.gui"), self.engine, auto_start=False)

    def test_menu_builds_route_editor_and_journal(self) -> None:
        menu = self._make_menu()
        try:
            menu.root.update_idletasks()
            # --- вкладки ---
            tabs = [menu.notebook.tab(i, "text") for i in menu.notebook.tabs()]
            self.assertEqual(tabs, ["Управление", "Маршрут"])
            # --- редактор маршрута: загружен штатный маршрут ---
            self.assertIsNotNone(menu.route_doc)
            n0 = len(menu.route_doc.points)
            self.assertGreater(n0, 50)
            self.assertEqual(menu.route_list.size(), n0)
            menu._route_redraw()
            self.assertGreater(len(menu.route_canvas.find_all()), n0, "точки и рёбра нарисованы")
            info = menu.route_info.cget("text")
            self.assertIn("точек:", info)
            self.assertIn("длина:", info)
            self.assertIn("дубликатов:", info)

            # --- выбрать точку, переместить «кликом по карте», поменять порядок, удалить, задать Z ---
            menu.notebook.select(menu.tab_route)
            menu.root.update()
            menu.route_list.selection_clear(0, "end")
            menu.route_list.selection_set(5)
            menu.route_list.see(5)
            menu.root.update()
            menu._route_on_list_select()
            self.assertEqual(menu.route_selected, 5)
            old = menu.route_doc.points[5]
            menu.route_move_mode.set(True)
            canvas_x, canvas_y = menu._route_to_canvas[5]
            menu._route_on_canvas_click(types.SimpleNamespace(x=canvas_x + 6, y=canvas_y - 6))
            moved = menu.route_doc.points[5]
            self.assertNotEqual((moved.x, moved.y), (old.x, old.y), "точка перемещена кликом по карте")
            self.assertAlmostEqual(moved.z, old.z, "Z при перемещении по карте сохраняется")

            menu.route_z_var.set("-25.5")
            menu._route_apply_z()
            self.assertAlmostEqual(menu.route_doc.points[5].z, -25.5)

            moved_point = menu.route_doc.points[5]
            prev4 = menu.route_doc.points[4]
            menu._route_shift(-1)  # точка 5 становится выше (индекс 4)
            self.assertEqual(menu.route_selected, 4)
            self.assertEqual(menu.route_doc.points[4], moved_point, "выбранная точка поднялась на индекс 4")
            self.assertEqual(menu.route_doc.points[5], prev4, "прежняя точка 4 сдвинулась вниз — порядок изменён")

            count_before = len(menu.route_doc.points)
            menu._route_delete()
            self.assertEqual(len(menu.route_doc.points), count_before - 1)

            # --- сохранить копию и проверить штатным загрузчиком ---
            dest = self.dir / "route_copy.json"
            with mock.patch("bot.gui.filedialog.asksaveasfilename", return_value=str(dest)), \
                    mock.patch("bot.gui.messagebox.showinfo") as info_box:
                menu._route_save_copy()
            self.assertTrue(dest.exists())
            self.assertTrue(info_box.called)
            loaded = _load_patrol_route(dest)
            self.assertEqual(len(loaded), len(menu.route_doc.points))

            # --- журнал решений в меню ---
            self.engine.journal.set_target(Vec3(10.0, 20.0, -30.0), "выбрана ближайшая свободная руда")
            self.engine.journal.set_state("бегу к руде", coords=Vec3(1.0, 2.0, 3.0), reason="выбрана цель")
            menu._refresh_journal()
            self.assertIn("бегу к руде", menu.j_state.cget("text"))
            self.assertIn("(10.0, 20.0, -30.0)", menu.j_target.cget("text"))
            events_txt = menu.j_events.get("1.0", "end")
            self.assertIn("цель: руда", events_txt)
            self.assertIn("выбрана ближайшая свободная руда", events_txt)

            # --- причина остановки в меню ---
            self.engine._stop_reason = "admin_freeze"
            self.engine._stop_detail = "Вы заморожены"
            self.engine._running = False
            menu._refresh_state()
            self.assertIn("заморозка", menu.stop_reason_label.cget("text"))

            # --- профили в меню: список, создание файла, выбор ---
            from bot.profiles import save_profile
            save_profile(self.dir / "profiles", {
                "name": "pit-menu", "description": "меню-тест", "route_file": "routes/mine_patrol.json",
                "search_area": None, "navigation": {"search_radius": 41.0}, "ore_models": [3930],
            })
            menu._refresh_profiles()
            values = list(menu.profile_box["values"])
            self.assertTrue(any("pit-menu" in v for v in values), values)
            self.assertTrue(any("Текущий конфиг" in v for v in values))
            menu.profile_var.set(next(v for v in values if "pit-menu" in v))
            menu._on_profile_selected()
            self.assertAlmostEqual(self.engine._miner_task().search_radius, 41.0)
            self.assertEqual(menu.engine.active_profile_name, "pit-menu")
            # вернуть профиль по умолчанию
            menu.profile_var.set(menu.profile_box["values"][0])
            menu._on_profile_selected()
            self.assertAlmostEqual(self.engine._miner_task().search_radius, 60.0)
        finally:
            menu._on_close()


if __name__ == "__main__":
    unittest.main()
