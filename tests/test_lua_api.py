"""Э1.2 (надёжная доставка команд CLI<->Lua) и Э1.4 (свежесть статуса Lua)."""
from __future__ import annotations

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from tools import lua_api  # noqa: E402


class QueueConsumer:
    """Эмуляция Lua-потребителя: смещение в ai_queue.state, ack-файл, пропуск уже подтверждённых id."""

    def __init__(self, d: Path, handler) -> None:
        self.d = d
        self.handler = handler
        self.executed: list[tuple[str, str, bool, str]] = []
        self.offset: int | None = None
        st = d / lua_api.STATE_FILE
        if st.exists():
            try:
                self.offset = int(st.read_text().strip())
            except ValueError:
                self.offset = None

    def poll(self) -> int:
        q = self.d / lua_api.QUEUE_FILE
        if not q.exists():
            return 0
        data = q.read_bytes()
        size = len(data)
        if self.offset is None:
            # как Lua: без файла состояния читаем журнал с начала (подтверждённые дубли пропускаются по ack)
            self.offset = 0
        if size < self.offset:
            self.offset = 0
        if size == self.offset:
            return 0
        chunk = data[self.offset:size]
        pos, consumed, n = 0, 0, 0
        while True:
            nl = chunk.find(b"\n", pos)
            if nl < 0:
                break
            line = chunk[pos:nl].decode("utf-8", "replace").rstrip("\r")
            consumed = nl + 1
            pos = nl + 1
            if not line:
                continue
            cid, _, cmd = line.partition(" ")
            cmd = cmd.strip()
            if not cid or not cmd:
                continue
            if lua_api.ack_path(self.d, cid).exists():
                continue  # уже обработано (повтор строки после сбоя) — не выполняем дважды
            ok, res = self.handler(cmd)
            lua_api.write_ack(self.d, cid, ok, res)
            self.executed.append((cid, cmd, ok, res))
            n += 1
        if consumed:
            self.offset += consumed
            (self.d / lua_api.STATE_FILE).write_text(str(self.offset))
        return n


class QueueTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def test_send_command_gets_ack_and_executes_once(self) -> None:
        seen: list[str] = []
        consumer = QueueConsumer(self.d, lambda cmd: (seen.append(cmd), (True, "ok"))[1])
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                consumer.poll()
                time.sleep(0.01)

        th = threading.Thread(target=loop, daemon=True)
        th.start()
        try:
            res = lua_api.send_command(self.d, "pause", timeout=2.0)
        finally:
            stop.set()
            th.join(timeout=1.0)
        self.assertTrue(res["acked"])
        self.assertTrue(res["ok"])
        self.assertEqual(res["result"], "ok")
        self.assertEqual(seen, ["pause"])
        self.assertEqual(res["retries_used"], 0)
        # ack-файл существует и читается
        ack = lua_api.read_ack(self.d, res["id"])
        self.assertIsNotNone(ack)
        self.assertTrue(ack["ok"])

    def test_two_processes_send_simultaneously(self) -> None:
        consumer = QueueConsumer(self.d, lambda cmd: (True, "ok"))
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                consumer.poll()
                time.sleep(0.01)

        th = threading.Thread(target=loop, daemon=True)
        th.start()
        script = (
            "import sys; sys.path.insert(0, sys.argv[1]);"
            "from pathlib import Path; from tools.lua_api import send_command;"
            "r = send_command(Path(sys.argv[2]), sys.argv[3], timeout=8.0);"
            "print(('ACK' if (r['acked'] and r['ok']) else 'FAIL') + ' ' + r['id'])"
        )
        procs = []
        try:
            for cmd in ("pause", "resume"):
                procs.append(subprocess.Popen(
                    [sys.executable, "-c", script, str(ROOT), str(self.d), cmd],
                    stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                ))
            outs = []
            for pr in procs:
                out, err = pr.communicate(timeout=20)
                outs.append((pr.returncode, out.strip(), err.strip()))
        finally:
            stop.set()
            th.join(timeout=1.0)
        for rc, out, err in outs:
            self.assertEqual(rc, 0, err)
            self.assertTrue(out.startswith("ACK"), out + err)
        cmds = sorted(c for _, c, _, _ in consumer.executed)
        self.assertEqual(cmds, ["pause", "resume"], "оба процесса доставили команды без потерь")
        self.assertEqual(len({cid for cid, _, _, _ in consumer.executed}), 2)

    def test_timeout_retry_same_id_not_executed_twice(self) -> None:
        # потребитель не запущен: обе попытки (первая + повтор) уходят в очередь
        res = lua_api.send_command(self.d, "mine_on", timeout=0.25, retries=1, legacy_fallback=False)
        self.assertFalse(res["acked"])
        self.assertTrue(res["timeout"])
        self.assertEqual(res["retries_used"], 1)
        lines = [ln for ln in (self.d / lua_api.QUEUE_FILE).read_text().splitlines() if ln.strip()]
        self.assertEqual(len(lines), 2, "повтор дописывает ту же строку")
        self.assertTrue(lines[0].startswith(res["id"] + " "))
        self.assertEqual(lines[0], lines[1], "id повтора совпадает")
        # теперь потребитель обрабатывает журнал: первая строка выполняется, вторая пропускается (ack уже есть)
        consumer = QueueConsumer(self.d, lambda cmd: (True, "выполнено"))
        consumer.poll()
        self.assertEqual([c for _, c, _, _ in consumer.executed], ["mine_on"])
        self.assertTrue(lua_api.read_ack(self.d, res["id"])["ok"])

    def test_crash_before_ack_then_recover(self) -> None:
        attempts: list[str] = []

        def crashing(cmd):
            attempts.append(cmd)
            raise RuntimeError("эмуляция сбоя до записи ack")

        consumer = QueueConsumer(self.d, crashing)
        # 1) команда в очереди, потребитель падает до ack
        lua_api.append_queue_line(self.d, "111-1-aaa mine_on")
        with self.assertRaises(RuntimeError):
            consumer.poll()
        self.assertFalse(lua_api.ack_path(self.d, "111-1-aaa").exists())
        # 2) CLI не получил ack и повторил ту же команду с тем же id
        lua_api.append_queue_line(self.d, "111-1-aaa mine_on")
        # 3) потребитель восстановился: первая строка выполняется, повтор пропускается
        good: list[str] = []
        consumer.handler = lambda cmd: (good.append(cmd), (True, "ok"))[1]
        consumer.poll()
        self.assertEqual(good, ["mine_on"])
        self.assertTrue(lua_api.read_ack(self.d, "111-1-aaa")["ok"])
        self.assertEqual(attempts, ["mine_on"])

    def test_legacy_fallback_when_script_old(self) -> None:
        (self.d / "ai_status.txt").write_text("alive=1\n", encoding="utf-8")
        res = lua_api.send_command(self.d, "pause", timeout=0.2, retries=0, legacy_fallback=True)
        self.assertFalse(res["acked"])
        self.assertTrue(res["legacy"])
        self.assertIn("pause", (self.d / lua_api.LEGACY_CMD_FILE).read_text().splitlines())

        self.assertFalse((self.d / lua_api.QUEUE_FILE).exists())

    def test_queue_timeout_does_not_send_through_legacy(self) -> None:
        (self.d / "ai_status.txt").write_text("alive=1\ncontract=2\n", encoding="utf-8")
        res = lua_api.send_command(self.d, "pause", timeout=0, retries=0)
        self.assertTrue(res["timeout"])
        self.assertFalse(res["legacy"])
        self.assertFalse((self.d / lua_api.LEGACY_CMD_FILE).exists())

    def test_ack_cp1251_decoded(self) -> None:
        (self.d / lua_api.ACK_DIR).mkdir(parents=True, exist_ok=True)
        p = lua_api.ack_path(self.d, "id-cp1251")
        p.write_bytes("id=id-cp1251\nok=1\nresult=пауза\ntime=1\n".encode("cp1251"))
        ack = lua_api.read_ack(self.d, "id-cp1251")
        self.assertIsNotNone(ack)
        self.assertTrue(ack["ok"])
        self.assertEqual(ack["result"], "пауза")

    def test_cli_cmd_exit_codes(self) -> None:
        consumer = QueueConsumer(self.d, lambda cmd: (True, "ok"))
        stop = threading.Event()

        def loop():
            while not stop.is_set():
                consumer.poll()
                time.sleep(0.01)

        th = threading.Thread(target=loop, daemon=True)
        th.start()
        buf = io.StringIO()
        try:
            with contextlib.redirect_stdout(buf):
                rc = lua_api.main(["--dir", str(self.d), "cmd", "mine_on", "--wait", "2"])
        finally:
            stop.set()
            th.join(timeout=1.0)
        self.assertEqual(rc, 0)
        self.assertIn("подтверждено", buf.getvalue())
        # тайм-аут без потребителя и без legacy-фолбэка → код 5
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc2 = lua_api.main(["--dir", str(self.d), "cmd", "pause", "--wait", "0.2", "--no-legacy-fallback"])
        self.assertEqual(rc2, 5)


class StatusFreshnessTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.d = Path(self.tmp.name)

    def _write(self, text: str) -> Path:
        p = self.d / "ai_status.txt"
        p.write_text(text, encoding="utf-8")
        return p

    def test_none_when_missing(self) -> None:
        info = lua_api.classify_status(self.d)
        self.assertEqual(info["state"], "none")
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lua_api.main(["--dir", str(self.d), "status"])
        self.assertEqual(rc, 3)
        self.assertIn("нет данных", buf.getvalue())

    def test_fresh_and_stale_by_updated_at(self) -> None:
        now = time.time()
        self._write(f"alive=1\nupdated_at={int(now)}\nautoroute=1\n")
        info = lua_api.classify_status(self.d, stale_after=5.0, now=now)
        self.assertEqual(info["state"], "ok")
        self.assertIn("актуальный", info["text"])
        self._write(f"alive=1\nupdated_at={int(now - 120)}\n")
        info = lua_api.classify_status(self.d, stale_after=5.0, now=now)
        self.assertEqual(info["state"], "stale")
        self.assertIn("устаревший", info["text"])
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lua_api.main(["--dir", str(self.d), "status", "--stale-after", "5"])
        self.assertEqual(rc, 4)

    def test_old_file_without_updated_at_handled(self) -> None:
        now = time.time()
        p = self._write("alive=1\nautoroute=1\npaused=0\n")
        os.utime(p, (now, now))
        info = lua_api.classify_status(self.d, stale_after=5.0, now=now)
        self.assertEqual(info["state"], "ok")
        self.assertIn("updated_at отсутствует", info["text"])
        os.utime(p, (now - 60, now - 60))
        info = lua_api.classify_status(self.d, stale_after=5.0, now=now)
        self.assertEqual(info["state"], "stale")
        # не падает и печатает старые ключи
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            lua_api.main(["--dir", str(self.d), "status", "--stale-after", "5"])
        self.assertIn("alive=1", buf.getvalue())
        self.assertIn("autoroute=1", buf.getvalue())

    def test_new_status_keys_printed(self) -> None:
        now = time.time()
        self._write(
            f"alive=1\nupdated_at={int(now)}\ncontract=2\nscan=error\nscan_error=пул недоступен\n"
            f"ores_soon_window=180\nmined_total=3\nstop_reason=admin_freeze\n"
        )
        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = lua_api.main(["--dir", str(self.d), "status", "--stale-after", "30"])
        out = buf.getvalue()
        self.assertEqual(rc, 0)
        for key in ("scan=error", "scan_error=пул недоступен", "ores_soon_window=180", "mined_total=3", "stop_reason=admin_freeze"):
            self.assertIn(key, out)


if __name__ == "__main__":
    unittest.main()
