"""Графическое меню управления ботом (tkinter): задачи, старт/пауза/стоп, лог, подсказка по командам."""
from __future__ import annotations

import logging
import queue
import threading
import tkinter as tk
from tkinter import scrolledtext

from .engine import BotEngine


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
        self._build()
        self.log.addHandler(self._log_handler)
        self._refresh_state()
        self.root.after(100, self._poll)
        if auto_start:
            self.start()

    # ---------- построение интерфейса ----------
    def _build(self) -> None:
        self.root = tk.Tk()
        self.root.title("Arizona Bot — меню")
        self.root.geometry("500x660")
        self.root.minsize(460, 560)
        self.root.protocol("WM_DELETE_WINDOW", self._on_close)

        self.topmost = tk.BooleanVar(value=True)
        top = tk.Frame(self.root)
        top.pack(fill="x", padx=10, pady=(10, 4))
        self.status_label = tk.Label(top, text="…", font=("Segoe UI", 12, "bold"), fg="#666666", anchor="w")
        self.status_label.pack(side="left")
        tk.Checkbutton(top, text="поверх окон", variable=self.topmost, command=self._apply_topmost).pack(side="right")
        self._apply_topmost()

        tasks_frame = tk.LabelFrame(self.root, text="Задачи (включаются/выключаются на лету)", padx=8, pady=6)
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

        buttons = tk.Frame(self.root)
        buttons.pack(fill="x", padx=10, pady=4)
        self.btn_start = tk.Button(buttons, text="Старт", width=12, command=self.start)
        self.btn_pause = tk.Button(buttons, text="Пауза (F9)", width=16, command=self._toggle_pause)
        self.btn_stop = tk.Button(buttons, text="Стоп", width=12, command=self.stop)
        self.btn_start.pack(side="left", padx=(0, 6))
        self.btn_pause.pack(side="left", padx=(0, 6))
        self.btn_stop.pack(side="left")

        cmd_frame = tk.LabelFrame(self.root, text="Команды в чате игры", padx=8, pady=6)
        cmd_frame.pack(fill="x", padx=10, pady=4)
        if self.engine.command_bindings:
            for cmd, action in self.engine.command_bindings.items():
                tk.Label(cmd_frame, text=f"{cmd}  —  {_describe_action(action)}", anchor="w").pack(fill="x")
            tk.Label(
                cmd_frame,
                text="Наберите в чате игры (клавиша T) и нажмите Enter. Окно игры должно быть в фокусе; "
                     "команды обрабатываются локально.",
                fg="#666666", anchor="w", justify="left", wraplength=450,
            ).pack(fill="x", pady=(4, 0))
        else:
            tk.Label(cmd_frame, text="Выключены (commands.enabled: false в config.yaml)", fg="#888888", anchor="w").pack(fill="x")

        log_frame = tk.LabelFrame(self.root, text="Лог", padx=6, pady=6)
        log_frame.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log_text = scrolledtext.ScrolledText(log_frame, height=10, state="disabled", wrap="word", font=("Consolas", 9))
        self.log_text.pack(fill="both", expand=True)
        self._append_log("Меню готово. Задачи можно переключать чекбоксами, командами в чате игры или клавишей F9 (пауза).")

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
        self.engine.request_stop()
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
        for slot in self.engine.slots:
            var = self.task_vars.get(slot.name)
            if var is not None and bool(var.get()) != slot.enabled:
                var.set(slot.enabled)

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
            self.engine.request_stop()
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
