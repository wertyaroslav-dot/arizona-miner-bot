from pathlib import Path
import unittest
from unittest.mock import patch

from tools.telegram_bridge import handle_command, private_command, status_text


class TelegramBridgeTests(unittest.TestCase):
    def test_only_recent_private_messages_from_the_chat_owner(self):
        message = {"chat": {"type": "private", "id": 5}, "from": {"id": 5}, "text": "/status", "date": 100}
        with patch("tools.telegram_bridge.time.time", return_value=101):
            self.assertEqual(private_command({"message": message}), (5, "/status"))
            self.assertIsNone(private_command({"message": dict(message, date=10)}))
            self.assertIsNone(private_command({"message": dict(message, chat={"type": "group", "id": 5})}))
            self.assertIsNone(private_command({"message": dict(message, **{"from": {"id": 6}})}))

    def test_commands_use_the_confirmed_local_api(self):
        with patch("tools.telegram_bridge.classify_status", return_value={"state": "ok", "data": {"contract": "2"}}), patch(
            "tools.telegram_bridge.send_command", return_value={"acked": True, "ok": True}
        ) as send:
            self.assertEqual(handle_command(Path("."), "/stop"), "Добыча и маршрут выключены.")
            send.assert_called_once_with(Path("."), "mine_off", legacy_fallback=False)
            self.assertIsNone(handle_command(Path("."), "/stop extra"))

    def test_stale_status_does_not_queue_commands(self):
        with patch("tools.telegram_bridge.classify_status", return_value={"state": "stale", "text": "устарел"}), patch(
            "tools.telegram_bridge.send_command"
        ) as send:
            self.assertEqual(handle_command(Path("."), "/pause"), "устарел")
            send.assert_not_called()

    def test_status_distinguishes_recovery_and_stop(self):
        info = {"state": "ok", "data": {"autoroute": "1", "recovering": "1"}}
        self.assertIn("восстанавливается", status_text(info))
        info["data"].update(stop_reason="death", stop_detail="Вы погибли")
        self.assertIn("Причина остановки: Вы погибли", status_text(info))
