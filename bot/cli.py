"""Командный интерфейс: python -m bot [run|menu|check|snap|pick|record]."""
from __future__ import annotations

import argparse
import ctypes
import logging
import sys
import time

import numpy as np

from . import __version__
from pathlib import Path

from .config import load_config, resolve_path
from .errors import ConfigError


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


def setup_logging(cfg: dict, level_override: str | None = None) -> logging.Logger:
    level_raw = level_override or cfg.get("log_level", "INFO")
    level = getattr(logging, str(level_raw).upper(), None)
    if not isinstance(level, int):
        raise ConfigError(f"log_level: неизвестный уровень {level_raw!r} (используйте DEBUG, INFO, WARNING, ERROR)")

    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    log_file = cfg.get("log_file") or ""
    if log_file:
        if not isinstance(log_file, str):
            raise ConfigError("log_file: ожидается путь строкой")
        path = resolve_path(cfg, log_file)
        path.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(path, encoding="utf-8"))

    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        handlers=handlers,
        force=True,
    )
    return logging.getLogger("bot")


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .engine import BotEngine

    engine = BotEngine(cfg, dry_run=bool(args.dry_run), logger=logger)
    engine.run()
    return 0


def cmd_menu(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .engine import BotEngine
    from .gui import BotMenu

    # lenient: меню откроется даже если включённая задача не настроена — она будет серой с причиной.
    engine = BotEngine(cfg, dry_run=bool(args.dry_run), logger=logger, lenient=True)
    menu = BotMenu(cfg, logger, engine)
    menu.run()
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .engine import BotEngine
    from .tasks.base import Context

    engine = BotEngine(cfg, dry_run=True, logger=logger)
    tasks = engine.enabled_tasks()
    logger.info("конфигурация загружена; режим проверки — ввод не отправляется")
    for slot in engine.slots:
        if slot.task is None:
            logger.info("задача недоступна (выключена): %s — %s", slot.name, slot.error)
        elif slot.enabled:
            logger.info("задача включена и настроена: %s", slot.name)
        else:
            logger.info("задача доступна (выключена): %s", slot.name)
    if engine.command_bindings:
        logger.info(
            "команды в чате игры: %s",
            "; ".join(f"{cmd} → {action}" for cmd, action in engine.command_bindings.items()),
        )
    if not tasks:
        logger.warning("включённых задач нет — включите нужные в tasks.*.enabled, в меню или командой в игре")

    ok = True
    frame = np.zeros((720, 1280, 3), dtype=np.uint8)
    ctx = Context(input=engine.input, origin=(0, 0), size=(1280, 720), is_foreground=True, now=time.monotonic())
    for task in tasks:
        try:
            task.update(ctx, frame)
        except Exception as exc:
            ok = False
            logger.exception("задача %s упала на пустом кадре: %s", task.name, exc)
    if ok:
        logger.info("задачи на пустом кадре: ошибок нет")

    try:
        got = engine.capture.grab()
        if got is None:
            logger.warning(
                "окно игры не найдено по window_title=%r — это нормально, если игра ещё не запущена",
                cfg["window_title"],
            )
            candidates = engine.capture.list_candidates()
            if candidates:
                logger.info("похожие окна: %s", "; ".join(candidates))
        else:
            frame_live, (left, top, width, height) = got
            logger.info("окно найдено: «%s», клиентская область %dx%d в (%d, %d)", engine.capture.title, width, height, left, top)
            ctx_live = Context(
                input=engine.input,
                origin=(left, top),
                size=(width, height),
                is_foreground=engine.capture.is_foreground(),
                now=time.monotonic(),
            )
            for task in tasks:
                try:
                    task.update(ctx_live, frame_live)
                except Exception as exc:
                    ok = False
                    logger.exception("задача %s упала на реальном кадре: %s", task.name, exc)
            logger.info("задачи на реальном кадре: проверено (dry-run)")
    finally:
        engine.close()

    logger.info("итог проверки: %s", "OK" if ok else "есть ошибки (см. выше)")
    return 0 if ok else 1


def cmd_snap(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .picker import save_snapshot

    save_snapshot(cfg, args.out, grid=not args.no_grid, logger=logger)
    return 0


def cmd_pick(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .picker import pick_region

    return pick_region(cfg, template_out=args.template, logger=logger)


def cmd_record(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .config import number_value
    from .recorder import record_route

    delay = number_value(args.delay, "--delay", minimum=0.0, maximum=60.0)
    duration = number_value(args.duration, "--duration", minimum=0.0, maximum=3600.0)
    out = resolve_path(cfg, args.out)
    route = record_route(
        out,
        stop_key=args.stop_key,
        duration=duration,
        delay=delay,
        capture_mouse=not args.no_mouse,
        logger=logger,
    )
    key_events = sum(1 for e in route.events if e.type != "move")
    move_events = sum(1 for e in route.events if e.type == "move")
    logger.info("маршрут сохранён: %s", out)
    logger.info(
        "событий: %d (клавиши %d, мышь %d), длительность %.1f с",
        len(route.events), key_events, move_events, route.duration,
    )
    logger.info("подключите в config.yaml: tasks.mine.route_file: %s (и tasks.mine.enabled: true)", args.out)
    return 0


def cmd_orewatch(args: argparse.Namespace) -> int:
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    import math
    from .config import number_value
    from .gta_mem import GtaMemory

    seconds = number_value(args.seconds, "--seconds", minimum=1.0, maximum=3600.0)
    mem = GtaMemory.connect(cfg["window_title"])
    if mem is None:
        logger.error("процесс игры не найден (окно %r) — запустите игру", cfg["window_title"])
        return 1

    def snapshot():
        player = mem.player()
        if player is None:
            return None, set()
        items = set()
        for model, pos in mem.objects():
            if abs(pos.x - player.pos.x) < 150.0 and abs(pos.y - player.pos.y) < 150.0:
                items.add((model, round(pos.x, 1), round(pos.y, 1), round(pos.z, 1)))
        return player, items

    try:
        player, prev = snapshot()
        if prev is None:
            logger.error("не удалось прочитать игрока из памяти игры")
            return 1
        logger.info(
            "игрок (%.1f, %.1f, %.1f); объектов в радиусе 150 м: %d", player.pos.x, player.pos.y, player.pos.z, len(prev)
        )
        logger.info("смотрю %g с: подойдите к руде и нажмите ALT (Ctrl+C — остановить раньше)", seconds)
        end = time.time() + seconds
        while time.time() < end:
            time.sleep(0.4)
            player, cur = snapshot()
            if cur is None:
                continue
            for model, x, y, z in sorted(prev - cur):
                logger.info("ИСЧЕЗ   model=%d (%.1f, %.1f, %.1f)  %.0f м", model, x, y, z, math.hypot(x - player.pos.x, y - player.pos.y))
            for model, x, y, z in sorted(cur - prev):
                logger.info("ПОЯВИЛСЯ model=%d (%.1f, %.1f, %.1f)  %.0f м", model, x, y, z, math.hypot(x - player.pos.x, y - player.pos.y))
            prev = cur
    except KeyboardInterrupt:
        logger.info("остановлено")
    finally:
        mem.close()
    return 0


def cmd_replay(args: argparse.Namespace) -> int:
    """Офлайн-воспроизведение записи сессии через настоящую логику выбора цели (без GTA и ввода)."""
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .recording import replay_file

    path = resolve_path(cfg, args.file) if not Path(args.file).is_absolute() else Path(args.file)
    if not path.exists():
        logger.error("файл записи не найден: %s", path)
        return 1
    try:
        report = replay_file(path, config_dir=Path(cfg["_config_dir"]), logger=logger)
    except ValueError as exc:
        logger.error("%s", exc)
        return 1
    print(f"Воспроизведение записи: {path}")
    print(f"шагов: {report.steps}")
    print("--- изменения решения ---")
    for line in report.changes:
        print(" ", line)
    print("--- события журнала (причины) ---")
    for ev in report.events:
        c = "" if ev.get("coords") is None else f" ({ev['coords'][0]:.1f}, {ev['coords'][1]:.1f}, {ev['coords'][2]:.1f})"
        print(f"  {ev['time']} {ev['kind']}{c}: {ev['reason']}" + (f" [{ev['detail']}]" if ev.get("detail") else ""))
    if report.mismatches:
        print("--- расхождения с записью ---")
        for m in report.mismatches:
            print(" ", m)
    if report.desync:
        print("--- предупреждения ---")
        for d in report.desync[:5]:
            print(" ", d)
    print("итог:", "OK (решение совпадает с записью)" if not report.mismatches else f"есть расхождения: {len(report.mismatches)}")
    return 0 if not report.mismatches else 1


def cmd_report(args: argparse.Namespace) -> int:
    """Показать последний отчёт сессии (или указанный файл) и при желании экспортировать CSV."""
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    import json
    from .session import ORE_TYPE_KEYS

    report_cfg = cfg.get("session_report") or {}
    report_dir = resolve_path(cfg, report_cfg.get("dir", "logs"))
    if args.file:
        path = Path(args.file) if Path(args.file).is_absolute() else resolve_path(cfg, args.file)
    else:
        files = sorted(report_dir.glob("session_*.json")) if report_dir.exists() else []
        if not files:
            print("Отчётов сессий пока нет (logs/session_*.json).")
            return 1
        path = files[-1]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        logger.error("не удалось прочитать отчёт %s: %s", path, exc)
        return 1
    print(f"Отчёт сессии: {path}")
    print(f"  начало: {data.get('started_at')}  конец: {data.get('ended_at')}")
    print(f"  длительность: {data.get('duration_s')} с  (движение {data.get('moving_s')} с, простой {data.get('idle_s')} с)")
    print(f"  подтверждённая добыча: {data.get('confirmed_mined')} ({data.get('confirmed_per_hour')}/ч)")
    print(f"  исчезновений без подтверждённой награды: {data.get('unverified_mined', 0)}")
    types = data.get("ore_types") or {}
    if types:
        print("  по типам: " + ", ".join(f"{k}: {v}" for k, v in types.items()))
    elif data.get("ore_types_note"):
        print(f"  по типам: недостоверно — {data.get('ore_types_note')}")
    print(f"  причина завершения: {data.get('end_reason_label')}")
    if args.csv:
        out = Path(args.csv) if Path(args.csv).is_absolute() else resolve_path(cfg, args.csv)
        out.parent.mkdir(parents=True, exist_ok=True)
        import csv as _csv
        header = ["started_at", "ended_at", "duration_s", "moving_s", "idle_s", "confirmed_mined", "unverified_mined",
                  "confirmed_per_hour", "end_reason", "end_detail", *[f"ore_{k}" for k in ORE_TYPE_KEYS]]
        with out.open("w", encoding="utf-8", newline="") as fh:
            w = _csv.writer(fh)
            w.writerow(header)
            w.writerow([data.get("started_at"), data.get("ended_at"), data.get("duration_s"), data.get("moving_s"),
                        data.get("idle_s"), data.get("confirmed_mined"), data.get("unverified_mined", 0), data.get("confirmed_per_hour"),
                        data.get("end_reason"), data.get("end_detail"),
                        *[types.get(k, "") for k in ORE_TYPE_KEYS]])
        print(f"  CSV сохранён: {out}")
    return 0


def cmd_profile(args: argparse.Namespace) -> int:
    """Профили шахты: список, экспорт, импорт, создание снимка config.yaml."""
    cfg = load_config(args.config)
    logger = setup_logging(cfg, args.log_level)
    from .profiles import (DEFAULT_PROFILE_NAME, default_profile_from_config, export_profile, import_profile,
                           list_profiles, profiles_dir, save_profile)

    d = profiles_dir(cfg)
    if args.action == "list":
        print(f"Профили шахты ({d}):")
        print(f"  {DEFAULT_PROFILE_NAME:<24} Текущий config.yaml (профиль по умолчанию)")
        for prof in list_profiles(d):
            print(f"  {prof['name']:<24} {prof.get('description', '')}")
        return 0
    if args.action == "export":
        if not args.out:
            logger.error("нужен --out FILE")
            return 2
        dest = Path(args.out) if Path(args.out).is_absolute() else resolve_path(cfg, args.out)
        if args.name in ("", DEFAULT_PROFILE_NAME, "default"):
            import json
            data = default_profile_from_config(cfg)
            data["name"] = "config-default"
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            print(f"экспортирован профиль по умолчанию (config.yaml) → {dest}")
            return 0
        try:
            saved = export_profile(d, args.name, dest)
        except Exception as exc:  # noqa: BLE001
            logger.error("%s", exc)
            return 1
        print(f"экспортирован профиль {args.name!r} → {saved}")
        return 0
    if args.action == "import":
        if not args.file:
            logger.error("нужен --file FILE")
            return 2
        src = Path(args.file) if Path(args.file).is_absolute() else resolve_path(cfg, args.file)
        try:
            prof = import_profile(src, d, name=args.name or None)
        except Exception as exc:  # noqa: BLE001
            logger.error("%s", exc)
            return 1
        print(f"импортирован профиль {prof['name']!r} → {d}")
        return 0
    if args.action == "create":
        if not args.name:
            logger.error("нужен --name NAME")
            return 2
        data = default_profile_from_config(cfg)
        data["name"] = args.name
        data["description"] = args.description or "снимок config.yaml"
        try:
            saved = save_profile(d, data)
        except Exception as exc:  # noqa: BLE001
            logger.error("%s", exc)
            return 1
        print(f"профиль создан: {saved}")
        return 0
    return 1


def build_parser() -> argparse.ArgumentParser:
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--config", default="config.yaml", help="путь к config.yaml (по умолчанию config.yaml)")
    common.add_argument("--log-level", default=None, help="DEBUG, INFO, WARNING, ERROR")

    parser = argparse.ArgumentParser(
        prog="python -m bot",
        description="Экранный бот для GTA: San Andreas / SA-MP (Arizona Online)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", parents=[common], help="запустить бота (по умолчанию, если команда не указана)")
    p_run.add_argument("--dry-run", action="store_true", help="только логировать действия, не отправлять ввод в игру")

    p_menu = sub.add_parser("menu", parents=[common], help="открыть графическое меню управления ботом")
    p_menu.add_argument("--dry-run", action="store_true", help="только логировать действия, не отправлять ввод в игру")

    sub.add_parser("check", parents=[common], help="проверить конфиг, задачи и доступность окна игры")

    p_snap = sub.add_parser("snap", parents=[common], help="сохранить снимок окна игры с сеткой 5%%")
    p_snap.add_argument("--out", default="debug/snapshot.png", help="куда сохранить снимок")
    p_snap.add_argument("--no-grid", action="store_true", help="без сетки")

    p_pick = sub.add_parser("pick", parents=[common], help="выделить область мышью и получить ROI и HSV-диапазон")
    p_pick.add_argument("--template", default=None, help="сохранить выделенное как шаблон, например templates/admin.png")

    p_rec = sub.add_parser("record", parents=[common], help="записать маршрут по шахте (клавиши и мышь) в JSON")
    p_rec.add_argument("--out", default="routes/mine.json", help="файл маршрута (по умолчанию routes/mine.json)")
    p_rec.add_argument("--stop-key", default="F10", help="клавиша остановки записи (по умолчанию F10)")
    p_rec.add_argument("--duration", type=float, default=0.0, help="автостоп через N секунд после старта (0 — только по клавише)")
    p_rec.add_argument("--delay", type=float, default=3.0, help="отсчёт перед началом записи, секунды (по умолчанию 3)")
    p_rec.add_argument("--no-mouse", action="store_true", help="не записывать движения мыши")

    p_ow = sub.add_parser(
        "orewatch", parents=[common],
        help="диагностика шахты: показать объекты, которые исчезают/появляются рядом с игроком (поиск модели руды)",
    )
    p_ow.add_argument("--seconds", type=float, default=60.0, help="сколько секунд наблюдать (по умолчанию 60)")

    p_rep = sub.add_parser("replay", parents=[common], help="офлайн-воспроизвести запись сессии шахтёра (без GTA и ввода)")
    p_rep.add_argument("file", help="файл записи JSONL (например sessions/example_failure.jsonl)")

    p_report = sub.add_parser("report", parents=[common], help="показать последний отчёт сессии и экспортировать CSV")
    p_report.add_argument("--file", default=None, help="конкретный отчёт session_*.json (по умолчанию — последний из logs/)")
    p_report.add_argument("--csv", default=None, help="куда сохранить CSV (например logs/report.csv)")

    p_prof = sub.add_parser("profile", parents=[common], help="профили шахты: list | export | import | create")
    p_prof.add_argument("action", choices=["list", "export", "import", "create"])
    p_prof.add_argument("--name", default="", help="имя профиля")
    p_prof.add_argument("--out", default="", help="куда экспортировать (файл .json)")
    p_prof.add_argument("--file", default="", help="откуда импортировать (файл .json)")
    p_prof.add_argument("--description", default="", help="описание профиля (create)")
    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    enable_dpi_awareness()
    argv = list(sys.argv[1:] if argv is None else argv)
    # Без команды (или с флагом команды run) подразумевается run; -h/--help/--version остаются общими.
    if not argv or (argv[0].startswith("-") and argv[0] not in ("-h", "--help", "--version")):
        argv.insert(0, "run")
    args = build_parser().parse_args(argv)
    commands = {
        "run": cmd_run,
        "menu": cmd_menu,
        "check": cmd_check,
        "snap": cmd_snap,
        "pick": cmd_pick,
        "record": cmd_record,
        "orewatch": cmd_orewatch,
        "replay": cmd_replay,
        "report": cmd_report,
        "profile": cmd_profile,
    }
    try:
        return commands[args.command](args)
    except ConfigError as exc:
        print(f"Ошибка конфигурации: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except Exception as exc:
        logging.getLogger("bot").exception("непредвиденная ошибка: %s", exc)
        return 1
