"""CLI-обёртка над локальным API Lua-бота (Arizona Miner / MoonLoader).

Скрипт общается с ботом через файлы в папке игры (moonloader/config):
  ai_cmd.txt    — бот читает команды (по одной в строке) и очищает файл;
  ai_status.txt — бот перезаписывает статус каждые ~0.7 с.

Примеры:
  python tools/lua_api.py status
  python tools/lua_api.py set adv.turn_rate 160 main.spawn_time 380
  python tools/lua_api.py cmd oreadd 19906
  python tools/lua_api.py cmd mine_on
  python tools/lua_api.py cmd pause
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

DEFAULT_CFG_DIR = Path(r"D:\SteamLibrary\Arizona Games Launcher\bin\arizona\moonloader\config")

SET_KEYS = (
    "adv.autoroute", "adv.esp_smart", "adv.turn_rate",
    "main.automine", "main.esp_basic", "main.render_lines", "main.stats",
    "main.spawn_time", "main.walkspeed", "main.fastwalk", "main.cjrun",
    "main.infrun", "main.antifail", "main.hospital", "main.hospital_radius",
)


def cfg_dir(args) -> Path:
    return Path(args.dir) if args.dir else DEFAULT_CFG_DIR


def read_status(d: Path) -> dict[str, str]:
    p = d / "ai_status.txt"
    if not p.exists():
        return {}
    out: dict[str, str] = {}
    for line in p.read_bytes().decode("utf-8", "ignore").splitlines():
        if "=" in line:
            k, v = line.split("=", 1)
            out[k.strip()] = v.strip()
    return out


def send_commands(d: Path, lines: list[str]) -> None:
    p = d / "ai_cmd.txt"
    with p.open("a", encoding="utf-8", newline="\n") as fh:
        for line in lines:
            fh.write(line + "\n")


def print_status(st: dict[str, str]) -> None:
    if not st:
        print("Нет ai_status.txt — скрипт Arizona Miner не запущен или ещё не успел записать статус.")
        return
    for k in (
        "alive", "paused", "autoroute", "automine", "spawn_time", "turn_rate",
        "esp_smart", "stats", "ore_models", "ores_total", "ores_ready", "ores_soon",
        "player_x", "player_y", "player_z", "route", "walkspeed",
        "hospital_guard", "hospital_points", "in_hospital",
    ):
        if k in st:
            print(f"{k}={st[k]}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Управление Lua-ботом Arizona Miner через локальный файловый API")
    parser.add_argument("--dir", default=None, help="папка moonloader/config (по умолчанию — установка Arizona)")
    sub = parser.add_subparsers(dest="action", required=True)

    sub.add_parser("status", help="показать статус бота")

    p_set = sub.add_parser("set", help="изменить параметры: set <ключ> <значение> [<ключ> <значение> ...]")
    p_set.add_argument("pairs", nargs="+", metavar="KEY VALUE")

    p_cmd = sub.add_parser("cmd", help="выполнить команду бота: oreadd N | pause | resume | mine_on | mine_off | save")
    p_cmd.add_argument("words", nargs="+", metavar="CMD")
    p_cmd.add_argument("--wait", type=float, default=1.6, help="сколько ждать перед чтением статуса, сек")

    args = parser.parse_args(argv)
    d = cfg_dir(args)

    if args.action == "status":
        print_status(read_status(d))
        return 0

    if args.action == "set":
        if len(args.pairs) % 2 != 0:
            print("Нужны пары: ключ значение [ключ значение ...]", file=sys.stderr)
            return 2
        lines = []
        for i in range(0, len(args.pairs), 2):
            key, value = args.pairs[i], args.pairs[i + 1]
            if key not in SET_KEYS:
                print(f"Неизвестный ключ {key!r}. Доступны: {', '.join(SET_KEYS)}", file=sys.stderr)
                return 2
            try:
                float(value)
            except ValueError:
                print(f"Значение для {key} должно быть числом, получено {value!r}", file=sys.stderr)
                return 2
            lines.append(f"set {key}={value}")
        send_commands(d, lines)
        time.sleep(1.8)
        print_status(read_status(d))
        return 0

    if args.action == "cmd":
        send_commands(d, [" ".join(args.words)])
        time.sleep(args.wait)
        print_status(read_status(d))
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
