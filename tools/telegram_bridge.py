"""Private Telegram status and stop controls for the MoonLoader miner."""
from __future__ import annotations

import argparse
import getpass
import json
import os
import re
import secrets
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from tools.lua_api import DEFAULT_CFG_DIR, classify_status, send_command


class TelegramError(Exception):
    pass


class Telegram:
    def __init__(self, token: str) -> None:
        if not re.fullmatch(r"[0-9]+:[A-Za-z0-9_-]+", token):
            raise TelegramError("Нужен токен Telegram-бота от BotFather.")
        self._url = f"https://api.telegram.org/bot{token}/"

    def call(self, method: str, data: dict):
        request = Request(self._url + method, json.dumps(data).encode(), {"Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=30) as response:
                payload = json.load(response)
        except HTTPError as exc:
            with exc:
                raise TelegramError(f"Telegram API: HTTP {exc.code}") from None
        except (URLError, TimeoutError, ValueError, OSError):
            raise TelegramError("Telegram API недоступен.") from None
        if not payload.get("ok"):
            raise TelegramError("Telegram API отклонил запрос.")
        return payload["result"]

    def updates(self, offset: int, timeout: int) -> list:
        return self.call("getUpdates", {"offset": offset, "timeout": timeout, "allowed_updates": ["message"]})

    def send(self, owner: int, text: str) -> None:
        self.call("sendMessage", {"chat_id": owner, "text": text})


def private_command(update: dict) -> tuple[int, str] | None:
    message = update.get("message") or {}
    chat = message.get("chat") or {}
    sender = message.get("from") or {}
    owner = chat.get("id")
    text = message.get("text")
    date = message.get("date")
    if (
        chat.get("type") == "private" and type(owner) is int and owner > 0
        and owner == sender.get("id") and isinstance(text, str)
        and type(date) is int and -10 <= time.time() - date <= 60
    ):
        return owner, text.strip()
    return None


def current_offset(api: Telegram) -> int:
    latest = api.updates(-1, 0)
    return latest[-1]["update_id"] + 1 if latest else 0


def pair(api: Telegram, owner_file: Path) -> int:
    offset = current_offset(api)
    code = secrets.token_hex(4)
    print(f"Отправь боту в личный чат /pair {code}. Код действует 2 минуты.", flush=True)
    deadline = time.monotonic() + 120
    while time.monotonic() < deadline:
        for update in api.updates(offset, 5):
            offset = update["update_id"] + 1
            command = private_command(update)
            if command is None or time.monotonic() >= deadline:
                continue
            owner, text = command
            if secrets.compare_digest(text.encode(), f"/pair {code}".encode()):
                tmp = owner_file.with_suffix(".tmp")
                tmp.write_text(json.dumps({"owner": owner}), encoding="utf-8")
                tmp.replace(owner_file)
                api.send(owner, "Привязка готова. Команды /status, /pause и /stop.")
                return owner
    raise TelegramError("Время привязки истекло. Запусти --pair ещё раз.")


def status_text(info: dict) -> str:
    if info["state"] != "ok":
        return info["text"]
    data = info["data"]
    if data.get("stop_reason"):
        mode = "остановлен"
    elif data.get("paused") == "1":
        mode = "пауза"
    elif data.get("recovering") == "1":
        mode = "восстанавливается после прерывания добычи"
    elif data.get("autoroute") == "1" or data.get("automine") == "1":
        mode = "работает"
    else:
        mode = "выключен"
    lines = [
        f"Arizona Miner · {mode}",
        f"Маршрут: {data.get('route') or 'встроенный'}",
        f"Точек в базе: {data.get('ores_total', '—')} · видно руды: {data.get('ores_ready', '—')}",
        f"Добыто за сессию: {data.get('mined_total', '—')}",
    ]
    if data.get("stop_detail"):
        lines.append(f"Причина остановки: {data['stop_detail']}")
    if data.get("scan") == "error":
        lines.append("Скан шахты устарел.")
    if data.get("patrol_mode") == "forecast":
        lines.append(f"Патруль идёт к точке маршрута №{data.get('patrol_waypoint', '—')} по прогнозу спавна.")
    return "\n".join(lines)


def handle_command(directory: Path, text: str) -> str | None:
    if text in ("/start", "/help"):
        return "Arizona Miner\n/status — состояние шахты\n/pause — пауза\n/stop — выключить добычу и маршрут"
    if text == "/status":
        return status_text(classify_status(directory))
    command = {"/pause": "pause", "/stop": "mine_off"}.get(text)
    if command is None:
        return None
    status = classify_status(directory)
    if status["state"] != "ok":
        return status["text"]
    if status["data"].get("contract") != "2":
        return "Для управления нужен Lua-скрипт с подтверждением команд (contract=2)."
    result = send_command(directory, command, legacy_fallback=False)
    if result["acked"] and result["ok"]:
        return "Пауза включена." if command == "pause" else "Добыча и маршрут выключены."
    return "Lua не подтвердил выполнение команды."


def poll(api: Telegram, directory: Path, owner: int) -> None:
    offset = current_offset(api)
    while True:
        try:
            for update in api.updates(offset, 20):
                offset = update["update_id"] + 1
                command = private_command(update)
                if command is not None and command[0] == owner:
                    reply = handle_command(directory, command[1])
                    if reply:
                        api.send(owner, reply)
        except (TelegramError, OSError) as exc:
            print(f"Связь или файловый API недоступны: {exc}", file=sys.stderr)
            time.sleep(5)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Привязка Arizona Miner к личному чату Telegram")
    parser.add_argument("--dir", type=Path, default=DEFAULT_CFG_DIR, help="папка moonloader/config")
    parser.add_argument("--pair", action="store_true", help="привязать Telegram через одноразовый код")
    args = parser.parse_args(argv)
    owner_file = args.dir / "telegram_owner.json"
    try:
        if not args.dir.is_dir():
            raise TelegramError("Укажи существующую папку moonloader/config через --dir.")
        api = Telegram(os.getenv("ARIZONA_TELEGRAM_TOKEN") or getpass.getpass("Токен от BotFather: ").strip())
        if args.pair:
            pair(api, owner_file)
            return 0
        if not owner_file.exists():
            raise TelegramError("Сначала выполни привязку с --pair.")
        owner = json.loads(owner_file.read_text(encoding="utf-8")).get("owner")
        if type(owner) is not int or owner <= 0:
            raise TelegramError("Привязка повреждена. Запусти --pair.")
        print("Telegram подключён. Команды доступны в привязанном личном чате.", flush=True)
        poll(api, args.dir, owner)
    except KeyboardInterrupt:
        return 0
    except (TelegramError, OSError, ValueError, AttributeError) as exc:
        print(f"Telegram: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
