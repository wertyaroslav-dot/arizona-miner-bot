"""Графическое меню управления ботом (tkinter): задачи, старт/пауза/стоп, журнал решений, профили, маршрут."""
from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

from .engine import BotEngine
from .gta_mem import Vec3
from .profiles import DEFAULT_PROFILE_NAME, export_profile, import_profile, list_profiles, profiles_dir
from .route_editor import RouteDoc, find_issues, height_color


class QueueLogHandler(logging.Handler):
    def __init__(self, q: "queue.Queue") -> None:
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%H:%M:%S"))

    def emit(self, record: logging.LogRecord) -> None:
        try:
            self.q.put(("log", self.format(record)))
        except Exception:
            pass


def _describe_action(action: str) -> str:
    op, _, arg = action.strip().partition(":")
    op = op.strip().lower()
    arg = arg.strip()
    if op == "toggle":
        return f"вкл/выкл задачу «{arg}»"
    if op == "on":
        return f"включить «{arg}»"
    if op == "off":
        return f"выключить «{arg}»"
    return {
        "pause": "пауза / продолжить",
        "resume": "снять паузу",
        "stop": "остановить бота",
        "status": "статус в лог",
    }.get(op, action)


class BotMenu:
    def __init__(self, cfg: dict, logger: logging.Logger, engine: BotEngine, auto_start: bool = True) -> None:
        self.cfg = cfg
        self.log = logger
        self.engine = engine
        self.q: "queue.Queue" = queue.Queue()
        self.thread: threading.Thread | None = None
        self.task_vars: dict[str, tk.BooleanVar] = {}
        self.task_checks: dict[str, tk.Checkbutton] = {}
        self._last_state: tuple | None = None
        self._log_handler = QueueLogHandler(self.q)
        self.engine.on_change = lambda: self.q.put(("state", None))

        # ---- маршрут (редактор) ----
        self.route_doc: RouteDoc | None = None
        self.route_selected: int | None = None
        self.route_scale = 1.0
        self.route_offset = (0.0, 0.0)
        self._route_to_canvas: list[tuple[float, float]] = []
        self._route_drag_idx: int | None = None

        self._build()
        self._load_default_route()
        self.log.addHandler(self._log_handler)
        self._refresh_state()
        self.root.after(100, self._poll)
        if auto_start:
            self.start()

    # ---------- построение интерфейса ----------
    def _build(self) -> None:
        self.root = tk.Tk()
        self.root.title("Arizona Bot — меню")
        self.root.geometry("760x760")
        self.root.minsize(700, 640)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.notebook = ttk.Notebook(self.root)
        self.notebook.pack(fill="both", expand=True, padx=6, pady=6)
        self.tab_main = tk.Frame(self.notebook)
        self.tab_route = tk.Frame(self.notebook)
        self.notebook.add(self.tab_main, text="Управление")
        self.notebook.add(self.tab_route, text="Маршрут")

        self._build_main_tab()
        self._build_route_tab()

    def _build_main_tab(self) -> None:
        root = self.tab_main
        self.topmost = tk.BooleanVar(value=True)
        top = tk.Frame(root)
        top.pack(fill="x", padx=10, pady=(10, 4))
        self.status_label = tk.Label(top, text="…", font=("Segoe UI", 12, "bold"), fg="#666666", anchor="w")
        self.status_label.pack(side="left")
        tk.Checkbutton(top, text="поверх окон", variable=self.topmost, command=self._apply_topmost).pack(side="right")
        self._apply_topmost()

        self.stop_reason_label = tk.Label(root, text="", fg="#aa3333", anchor="w", justify="left", wraplength=700)
        self.stop_reason_label.pack(fill="x", padx=10)

        tasks_frame = tk.LabelFrame(root, text="Задачи (включаются/выключаются на лету)", padx=8, pady=6)
        tasks_frame.pack(fill="x", padx=10, pady=4)
        if not self.engine.slots:
            tk.Label(tasks_frame, text="В config.yaml нет секции tasks", fg="#888888", anchor="w").grid(
                row=0, column=0, sticky="w"
            )
        for row, slot in enumerate(self.engine.slots):
            var = tk.BooleanVar(value=slot.enabled)
            self.task_vars[slot.name] = var
            if slot.task is None:
                error = slot.error or "ошибка настройки"
                short = error if len(error) <= 48 else error[:47] + "…"
                check = tk.Checkbutton(tasks_frame, text=slot.name, variable=var, state="disabled", anchor="w")
                check.grid(row=row, column=0, sticky="w")
                tk.Label(tasks_frame, text=f"недоступна: {short}", fg="#aa3333", anchor="w").grid(
                    row=row, column=1, sticky="w", padx=(10, 0)
                )
            else:
                check = tk.Checkbutton(
                    tasks_frame, text=slot.name, variable=var, anchor="w",
                    command=lambda name=slot.name: self._toggle_task(name),
                )
                check.grid(row=row, column=0, sticky="w")
                tk.Label(tasks_frame, text="готова", fg="#888888", anchor="w").grid(
                    row=row, column=1, sticky="w", padx=(10, 0)
                )
            self.task_checks[slot.name] = check
        tasks_frame.columnconfigure(0, weight=1)

        buttons = tk.Frame(root)
        buttons.pack(fill="x", padx=10, pady=4)
        self.btn_start = tk.Button(buttons, text="Старт", width=12, command=self.start)
        self.btn_pause = tk.Button(buttons, text="Пауза (F9)", width=16, command=self._toggle_pause)
        self.btn_stop = tk.Button(buttons, text="Стоп", width=12, command=self.stop)
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_pause.pack(side="left", padx=(0, 6))
        self.btn_stop.pack(side="left")

        # ---- профиль шахты ----
        prof_frame = tk.LabelFrame(root, text="Профиль шахты (маршрут + область поиска + навигация)", padx=8, pady=6)
        prof_frame.pack(fill="x", padx=10, pady=4)
        self.profile_var = tk.StringVar(value="")
        self.profile_box = ttk.Combobox(prof_frame, textvariable=self.profile_var, state="readonly", width=52)
        self.profile_box.grid(row=0, column=0, sticky="we", padx=(0, 6))
        self.profile_box.bind("<<ComboboxSelected>>", self._on_profile_selected)
        tk.Button(prof_frame, text="Обновить", command=self._refresh_profiles).grid(row=0, column=1, padx=2)
        tk.Button(prof_frame, text="Импорт…", command=self._import_profile).grid(row=0, column=2, padx=2)
        tk.Button(prof_frame, text="Экспорт…", command=self._export_profile).grid(row=0, column=3, padx=2)
        prof_frame.columnconfigure(0, weight=1)
        self._profile_choices: list[tuple[str, str]] = []
        self._refresh_profiles()

        # ---- журнал решений ----
        jr = tk.LabelFrame(root, text="Журнал решений (miner): состояние, цель, последние события", padx=8, pady=6)
        jr.pack(fill="both", expand=True, padx=10, pady=4)
        self.j_state = tk.Label(jr, text="состояние: —", anchor="w", font=("Segoe UI", 9, "bold"))
        self.j_state.pack(fill="x")
        self.j_target = tk.Label(jr, text="цель: —", anchor="w")
        self.j_target.pack(fill="x")
        self.j_events = scrolledtext.ScrolledText(jr, height=7, state="disabled", wrap="word", font=("Consolas", 9))
        self.j_events.pack(fill="both", expand=True, pady=(4, 0))
        self._last_journal_sig: tuple | None = None

        cmd_frame = tk.LabelFrame(root, text="Команды в чате игры", padx=8, pady=6)
        cmd_frame.pack(fill="x", padx=10, pady=4)
        if self.engine.command_bindings:
            for cmd, action in self.engine.command_bindings.items():
                tk.Label(cmd_frame, text=f"{cmd}  —  {_describe_action(action)}", anchor="w").pack(fill="x")
        else:
            tk.Label(cmd_frame, text="Выключены (commands.enabled: false в config.yaml)", fg="#888888", anchor="w").pack(fill="x")

        log_frame = tk.LabelFrame(root, text="Лог", padx=6, pady=6)
        log_frame.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log_text = scrolledtext.ScrolledText(log_frame, height=9, state="disabled", wrap="word", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)
        self._append_log("Меню готово. Задачи переключаются чекбоксами/командами в чате игры/F9 — пауза.")

    # ---------- вкладка «Маршрут» ----------
    def _build_route_tab(self) -> None:
        root = self.tab_route
        bar = tk.Frame(root)
        bar.pack(fill="x", padx=8, pady=(8, 4))
        tk.Button(bar, text="Загрузить…", command=self._route_open_dialog).pack(side="left", padx=2)
        tk.Button(bar, text="Сохранить копию…", command=self._route_save_copy).pack(side="left", padx=2)
        self.route_move_mode = tk.BooleanVar(value=True)
        tk.Checkbutton(bar, text="клик по карте = переместить выбранную точку", variable=self.route_move_mode).pack(
            side="left", padx=(10, 2)
        )

        body = tk.Frame(root)
        body.pack(fill="both", expand=True, padx=8, pady=4)
        self.route_canvas = tk.Canvas(body, width=470, height=470, bg="#10141c", highlightthickness=1,
                                      highlightbackground="#33405a")
        self.route_canvas.pack(side="left", fill="both", expand=True)
        self.route_canvas.bind("<Button-1>", self._route_on_canvas_click)

        side = tk.Frame(body)
        side.pack(side="left", fill="y", padx=(8, 0))
        self.route_info = tk.Label(side, text="маршрут не загружен", fg="#444444", justify="left", anchor="w", wraplength=230)
        self.route_info.pack(fill="x")
        self.route_list = tk.Listbox(side, height=18, width=34, font=("Consolas", 9), exportselection=False)
        self.route_list.pack(fill="both", expand=True, pady=(4, 4))
        self.route_list.bind("<<ListboxSelect>>", self._route_on_list_select)
        row = tk.Frame(side)
        row.pack(fill="x")
        tk.Button(row, text="↑ выше", width=8, command=lambda: self._route_shift(-1)).pack(side="left", padx=1)
        tk.Button(row, text="↓ ниже", width=8, command=lambda: self._route_shift(1)).pack(side="left", padx=1)
        tk.Button(row, text="Удалить", width=8, command=self._route_delete).pack(side="left", padx=1)
        row2 = tk.Frame(side)
        row2.pack(fill="x", pady=(4, 0))
        tk.Label(row2, text="Z:").pack(side="left")
        self.route_z_var = tk.StringVar(value="")
        tk.Entry(row2, textvariable=self.route_z_var, width=8).pack(side="left", padx=2)
        tk.Button(row2, text="Задать Z", command=self._route_apply_z).pack(side="left", padx=2)
        self.route_legend = tk.Label(
            side, text="Цвет точки — высота (синий низ → красный верх)\nоранжевое кольцо — дубликат\nкрасная линия — длинный переход (>12 м)\nфиолетовая — резкий перепад высоты (>4 м)",
            fg="#555555", justify="left", anchor="w", wraplength=230,
        )
        self.route_legend.pack(fill="x", pady=(6, 0))

    def _default_route_path(self) -> Path:
        from .config import resolve_path

        miner = (self.cfg.get("tasks") or {}).get("miner") or {}
        rf = miner.get("route_file", "routes/mine_patrol.json") if isinstance(miner, dict) else "routes/mine_patrol.json"
        p = resolve_path(self.cfg, rf if isinstance(rf, str) and rf.strip() else "routes/mine_patrol.json")
        if not p.exists():
            p = resolve_path(self.cfg, "routes/mine_patrol.json")
        return p

    def _load_default_route(self) -> None:
        path = self._default_route_path()
        if path.exists():
            try:
                self.load_route(RouteDoc.load(path))
            except Exception as exc:  # noqa: BLE001
                self.log.warning("не удалось загрузить маршрут %s: %s", path, exc)

    def load_route(self, doc: RouteDoc) -> None:
        miner_cfg = self.cfg.get("tasks", {}).get("miner", {})
        doc.loop = bool(miner_cfg.get("route_loop", True))
        self.route_doc = doc
        self.route_selected = 0 if doc.points else None
        self._route_refresh_list()
        self._route_redraw()
        self.log.info("редактор маршрута: загружено %d точек (%s)", len(doc.points), doc.path or "—")

    def _route_refresh_list(self) -> None:
        doc = self.route_doc
        self.route_list.delete(0, "end")
        if doc is None:
            return
        issues = find_issues(doc.points, loop=doc.loop)
        for i, p in enumerate(doc.points):
            marks = []
            if i in issues.duplicates:
                marks.append("дубль")
            if i in issues.long_edges:
                marks.append("длинный→")
            if i in issues.steep_edges:
                marks.append("перепад→")
            suffix = ("  !" + ",".join(marks)) if marks else ""
            self.route_list.insert("end", f"#{i:03d} ({p.x:7.2f},{p.y:7.2f},{p.z:6.2f}){suffix}")
        if self.route_selected is not None and 0 <= self.route_selected < len(doc.points):
            self.route_list.selection_clear(0, "end")
            self.route_list.selection_set(self.route_selected)
            self.route_list.see(self.route_selected)

    def _route_update_info(self) -> None:
        doc = self.route_doc
        if doc is None:
            self.route_info.config(text="маршрут не загружен")
            return
        s = doc.summary()
        orig = f"\nфайл: {doc.path.name}" if doc.path else ""
        dirty = " *не сохранён*" if doc.dirty else ""
        self.route_info.config(
            text=(
                f"точек: {s['points']}, длина: {s['length_m']:.0f} м\n"
                f"высота: {s['z_min']:.1f} … {s['z_max']:.1f}\n"
                f"дубликатов: {len(s['duplicates'])}, длинных переходов: {len(s['long_edges'])}, "
                f"перепадов: {len(s['steep_edges'])}{orig}{dirty}\n"
                "клик по списку — выбрать точку; клик по карте — переместить (XY)"
            )
        )

    def _route_redraw(self) -> None:
        c = self.route_canvas
        c.delete("all")
        doc = self.route_doc
        if doc is None or not doc.points:
            return
        w = int(c.winfo_width() if c.winfo_width() > 50 else 470)
        h = int(c.winfo_height() if c.winfo_height() > 50 else 470)
        minx, maxx, miny, maxy, minz, maxz = doc.bounds()
        spanx = max(maxx - minx, 1.0)
        spany = max(maxy - miny, 1.0)
        pad = 24
        scale = min((w - 2 * pad) / spanx, (h - 2 * pad) / spany)
        self.route_scale = scale
        self.route_offset = (pad + ((w - 2 * pad) - spanx * scale) / 2.0 - minx * scale,
                             pad + ((h - 2 * pad) - spany * scale) / 2.0 - miny * scale)

        def to_canvas(p: Vec3) -> tuple[float, float]:
            ox, oy = self.route_offset
            cx = ox + p.x * scale
            cy = h - (oy + p.y * scale)  # ось Y карты — вверх
            return cx, cy

        issues = find_issues(doc.points, loop=doc.loop)
        self._route_to_canvas = [to_canvas(p) for p in doc.points]
        n = len(doc.points)
        # рёбра
        for i in range(len(issues.edge_lengths)):
            a, b = self._route_to_canvas[i], self._route_to_canvas[(i + 1) % n]
            color, width = "#55657f", 1
            if i in issues.long_edges:
                color, width = "#e0483e", 2
            if i in issues.steep_edges:
                color, width = "#b45cff", 2
            c.create_line(a[0], a[1], b[0], b[1], fill=color, width=width)
        # точки
        for i, p in enumerate(doc.points):
            x, y = self._route_to_canvas[i]
            col = height_color(p.z, minz, maxz)
            r = 4
            if i in issues.duplicates:
                c.create_oval(x - r - 4, y - r - 4, x + r + 4, y + r + 4, outline="#ff9f1c", width=2)
            if self.route_selected == i:
                c.create_oval(x - r - 6, y - r - 6, x + r + 6, y + r + 6, outline="#ffffff", width=2)
            c.create_oval(x - r, y - r, x + r, y + r, fill=col, outline="#0b0e14")
            if i % 10 == 0 or i == n - 1:
                c.create_text(x + 8, y - 8, text=str(i), fill="#c9d4e6", font=("Consolas", 7), anchor="w")
        self._route_update_info()

    def _route_on_list_select(self, _event=None) -> None:
        sel = self.route_list.curselection()
        if not sel:
            return
        self.route_selected = int(sel[0])
        doc = self.route_doc
        if doc is not None and 0 <= self.route_selected < len(doc.points):
            self.route_z_var.set(f"{doc.points[self.route_selected].z:.2f}")
        self._route_redraw()

    def _route_on_canvas_click(self, event) -> None:
        doc = self.route_doc
        if doc is None:
            return
        if not self.route_move_mode.get():
            # выбрать ближайшую точку
            best, bd = None, 1e9
            for i, (x, y) in enumerate(self._route_to_canvas):
                d = (x - event.x) ** 2 + (y - event.y) ** 2
                if d < bd:
                    best, bd = i, d
            if best is not None and bd <= 14 ** 2:
                self.route_selected = best
                self.route_z_var.set(f"{doc.points[best].z:.2f}")
                self._route_refresh_list()
                self._route_redraw()
            return
        if self.route_selected is None or not (0 <= self.route_selected < len(doc.points)):
            return
        w = int(self.route_canvas.winfo_width())
        h = int(self.route_canvas.winfo_height())
        ox, oy = self.route_offset
        x = (event.x - ox) / self.route_scale
        y = (h - event.y - oy) / self.route_scale
        doc.move_point(self.route_selected, x, y)
        self._route_refresh_list()
        self._route_redraw()

    def _route_shift(self, delta: int) -> None:
        doc = self.route_doc
        if doc is None or self.route_selected is None:
            return
        self.route_selected = doc.shift(self.route_selected, delta)
        self._route_refresh_list()
        self._route_redraw()

    def _route_delete(self) -> None:
        doc = self.route_doc
        if doc is None or self.route_selected is None:
            return
        try:
            doc.delete_point(self.route_selected)
        except Exception as exc:  # noqa: BLE001
            messagebox.showwarning("Маршрут", str(exc), parent=self.root)
            return
        self.route_selected = min(self.route_selected, len(doc.points) - 1)
        self._route_refresh_list()
        self._route_redraw()

    def _route_apply_z(self) -> None:
        doc = self.route_doc
        if doc is None or self.route_selected is None:
            return
        try:
            z = float(self.route_z_var.get().replace(",", "."))
        except ValueError:
            messagebox.showwarning("Маршрут", "Z должно быть числом", parent=self.root)
            return
        doc.move_point(self.route_selected, z=z)
        self._route_refresh_list()
        self._route_redraw()

    def _route_open_dialog(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title="Открыть маршрут", initialdir=str(self._default_route_path().parent),
                                          filetypes=[("Маршрут JSON", "*.json"), ("Все файлы", "*.*")])
        if not path:
            return
        try:
            self.load_route(RouteDoc.load(Path(path)))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Маршрут", f"Не удалось открыть: {exc}", parent=self.root)

    def _route_save_copy(self) -> None:
        doc = self.route_doc
        if doc is None:
            return
        base = self._default_route_path().parent
        initial = str(base / f"{(doc.path.stem if doc.path else 'route')}_copy.json")
        path = filedialog.asksaveasfilename(parent=self.root, title="Сохранить копию маршрута", initialdir=str(base),
                                            initialfile=Path(initial).name, defaultextension=".json",
                                            filetypes=[("Маршрут JSON", "*.json")])
        if not path:
            return
        try:
            saved = doc.save_copy(Path(path))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Маршрут", f"Не удалось сохранить: {exc}", parent=self.root)
            return
        s = doc.summary()
        self.log.info(
            "маршрут сохранён: %s (%d точек, %.0f м; дубликатов %d, длинных %d, перепадов %d) — копия читается штатным загрузчиком",
            saved, s["points"], s["length_m"], len(s["duplicates"]), len(s["long_edges"]), len(s["steep_edges"]),
        )
        messagebox.showinfo(
            "Маршрут",
            f"Копия сохранена:\n{saved}\n\nточек: {s['points']}, длина {s['length_m']:.0f} м\n"
            f"дубликатов: {len(s['duplicates'])}, длинных переходов: {len(s['long_edges'])}, "
            f"перепадов высоты: {len(s['steep_edges'])}\n\nФайл проверен штатным загрузчиком.",
            parent=self.root,
        )
        self._route_update_info()

    # ---------- профили ----------
    def _refresh_profiles(self) -> None:
        choices: list[tuple[str, str]] = []
        for name, desc in self.engine.profile_names():
            label = "Текущий конфиг (по умолчанию)" if name == DEFAULT_PROFILE_NAME else f"{name} — {desc}"
            choices.append((name, label))
        self._profile_choices = choices
        self.profile_box["values"] = [label for _, label in choices]
        cur = next((label for name, label in choices if name == self.engine.active_profile_name), choices[0][1])
        self.profile_var.set(cur)

    def _on_profile_selected(self, _event=None) -> None:
        label = self.profile_var.get()
        name = next((n for n, lb in self._profile_choices if lb == label), DEFAULT_PROFILE_NAME)
        if not self.engine.apply_mine_profile(name):
            ok, msg = False, "не удалось применить профиль"
        else:
            ok, msg = True, f"профиль шахты: {label}"
        if not ok:
            self.log.warning("%s", msg)
        self._refresh_profiles()

    def _import_profile(self) -> None:
        path = filedialog.askopenfilename(parent=self.root, title="Импорт профиля шахты",
                                          initialdir=str(profiles_dir(self.cfg)), filetypes=[("Профиль JSON", "*.json")])
        if not path:
            return
        try:
            prof = import_profile(Path(path), profiles_dir(self.cfg))
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Профиль", f"Не удалось импортировать: {exc}", parent=self.root)
            return
        self.log.info("профиль импортирован: %s", prof["name"])
        self._refresh_profiles()

    def _export_profile(self) -> None:
        name = self.engine.active_profile_name
        if name == DEFAULT_PROFILE_NAME:
            # экспортируем текущий конфиг как профиль
            from .profiles import default_profile_from_config

            data = default_profile_from_config(self.cfg)
            data["name"] = "config-default"
        else:
            from .profiles import load_profile_file

            from .profiles import _profile_path

            data = load_profile_file(_profile_path(profiles_dir(self.cfg), name))
        path = filedialog.asksaveasfilename(parent=self.root, title="Экспорт профиля шахты",
                                            initialdir=str(profiles_dir(self.cfg)), initialfile=f"{data['name']}.json",
                                            defaultextension=".json", filetypes=[("Профиль JSON", "*.json")])
        if not path:
            return
        try:
            Path(path).write_text(__import__("json").dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except Exception as exc:  # noqa: BLE001
            messagebox.showerror("Профиль", f"Не удалось экспортировать: {exc}", parent=self.root)
            return
        self.log.info("профиль экспортирован: %s", path)

    def _apply_topmost(self) -> None:
        try:
            self.root.attributes("-topmost", bool(self.topmost.get()))
        except Exception:
            pass

    # ---------- действия ----------
    def start(self) -> None:
        if self.engine.running:
            return
        if self.thread is not None and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self.engine.run, name="bot-engine", daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.engine.request_stop("manual", "кнопка «Стоп» в меню")
        thread = self.thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=3.0)
        self.thread = None

    def _toggle_pause(self) -> None:
        if self.engine.running:
            self.engine.toggle_pause()

    def _toggle_task(self, name: str) -> None:
        ok, message = self.engine.set_task_enabled(name, bool(self.task_vars[name].get()))
        if not ok:
            self.log.warning("%s", message)
        self._refresh_state()

    # ---------- обновление интерфейса ----------
    def _refresh_state(self) -> None:
        running = self.engine.running
        paused = running and self.engine.paused
        if not running:
            text, color = "ОСТАНОВЛЕН", "#666666"
        elif paused:
            text, color = "ПАУЗА", "#b7791f"
        else:
            text, color = "РАБОТАЕТ", "#2f855a"
        signature = (running, paused)
        if signature != self._last_state or self.status_label.cget("text") != text:
            self._last_state = signature
            self.status_label.config(text=text, fg=color)
            self.btn_start.config(state="disabled" if running else "normal")
            self.btn_pause.config(
                text="Продолжить (F9)" if paused else "Пауза (F9)",
                state="normal" if running else "disabled",
            )
            self.btn_stop.config(state="normal" if running else "disabled")
        reason = self.engine.last_stop_text
        reason_txt = f"причина остановки: {reason}" if (reason and not running) else ""
        if self.stop_reason_label.cget("text") != reason_txt:
            self.stop_reason_label.config(text=reason_txt)
        for slot in self.engine.slots:
            var = self.task_vars.get(slot.name)
            if var is not None and bool(var.get()) != slot.enabled:
                var.set(slot.enabled)
        self._refresh_journal()

    def _refresh_journal(self) -> None:
        journal = self.engine.journal
        snap = journal.snapshot()
        miner = self.engine._miner_task()
        msnap = miner.snapshot() if (miner is not None and hasattr(miner, "snapshot")) else None
        state_txt = f"состояние: {snap['state']}"
        if msnap is not None:
            extra = f"  |  руда: {msnap['ores']}, скан: {'ok' if msnap['scan_ok'] else 'ОШИБКА'}"
            if not msnap["scan_ok"] and msnap.get("scan_error"):
                extra += f" ({msnap['scan_error'][:60]})"
            state_txt += f"  |  шахтёр: {msnap['state_label']}{extra}"
        if snap["target"] is not None:
            t = snap["target"]
            target_txt = f"цель: ({t[0]:.1f}, {t[1]:.1f}, {t[2]:.1f}) — {snap['target_reason']}"
        else:
            target_txt = "цель: нет"
        sig = (state_txt, target_txt, tuple(snap["events"]))
        if sig == self._last_journal_sig:
            return
        self._last_journal_sig = sig
        self.j_state.config(text=state_txt)
        self.j_target.config(text=target_txt)
        self.j_events.configure(state="normal")
        self.j_events.delete("1.0", "end")
        for ev in snap["events"]:
            c = "" if ev.get("coords") is None else f" ({ev['coords'][0]:.1f}, {ev['coords'][1]:.1f}, {ev['coords'][2]:.1f})"
            det = f" [{ev['detail']}]" if ev.get("detail") else ""
            self.j_events.insert("end", f"{ev['time']} {ev['kind']}{c}: {ev['reason']}{det}\n")
        self.j_events.see("end")
        self.j_events.configure(state="disabled")

    def _append_log(self, line: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", line + "\n")
        lines = int(self.log_text.index("end-1c").split(".")[0])
        if lines > 600:
            self.log_text.delete("1.0", f"{lines - 600}.0")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _poll(self) -> None:
        try:
            while True:
                kind, payload = self.q.get_nowait()
                if kind == "log":
                    self._append_log(payload)
        except queue.Empty:
            pass
        if self.thread is not None and not self.thread.is_alive():
            self.thread = None
        self._refresh_state()
        self.root.after(100, self._poll)

    def _on_close(self) -> None:
        try:
            self.engine.request_stop("manual", "закрытие меню")
        except Exception:
            pass
        thread = self.thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=3.0)
        try:
            self.log.removeHandler(self._log_handler)
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def run(self) -> None:
        self.root.mainloop()
