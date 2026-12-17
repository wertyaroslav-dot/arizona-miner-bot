"""Перезапуск SA-MP (Arizona RP) через лаунчер: kill gta_sa.exe -> клик ИГРАТЬ -> OK в диалоге."""
from __future__ import annotations

import ctypes
import subprocess
import time

import win32api
import win32con
import win32gui
import win32process


def find_window(title: str):
    res = []

    def cb(h, _):
        if win32gui.IsWindowVisible(h) and win32gui.GetWindowText(h) == title:
            res.append(h)
        return True

    win32gui.EnumWindows(cb, None)
    return res[0] if res else None


def find_any(class_name: str | None = None, title_part: str | None = None, visible: bool = True):
    res = []

    def cb(h, _):
        if visible and not win32gui.IsWindowVisible(h):
            return True
        if class_name and win32gui.GetClassName(h) != class_name:
            return True
        if title_part and title_part.lower() not in win32gui.GetWindowText(h).lower():
            return True
        res.append(h)
        return True

    win32gui.EnumWindows(cb, None)
    return res[0] if res else None


def force_foreground(h) -> bool:
    if win32gui.GetForegroundWindow() == h:
        return True
    win32api.keybd_event(win32con.VK_MENU, 0, 0, 0)
    try:
        win32gui.ShowWindow(h, win32con.SW_RESTORE)
        win32gui.SetForegroundWindow(h)
    except Exception as exc:  # noqa: BLE001
        print("force_foreground error:", exc)
    win32api.keybd_event(win32con.VK_MENU, 0, win32con.KEYEVENTF_KEYUP, 0)
    time.sleep(0.3)
    return win32gui.GetForegroundWindow() == h


def click(x: int, y: int) -> None:
    win32api.SetCursorPos((x, y))
    time.sleep(0.08)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTDOWN, 0, 0, 0, 0)
    time.sleep(0.06)
    win32api.mouse_event(win32con.MOUSEEVENTF_LEFTUP, 0, 0, 0, 0)


def find_play_button(h):
    """Ищем зелёную кнопку «ИГРАТЬ» в правом нижнем углу окна лаунчера."""
    import cv2
    import mss
    import numpy as np

    l, t, r, b = win32gui.GetWindowRect(h)
    w, hgt = r - l, b - t
    if w <= 0 or hgt <= 0:
        return None
    s = mss.mss()
    img = np.array(s.grab({"left": l, "top": t, "width": w, "height": hgt}))
    bgr = cv2.cvtColor(img, cv2.COLOR_BGRA2BGR)
    hsv = cv2.cvtColor(bgr, cv2.COLOR_BGR2HSV)
    # ярко-зелёный (кнопка ИГРАТЬ) либо оранжево-зелёная полоса прогресса
    mask = cv2.inRange(hsv, (35, 90, 90), (85, 255, 255))
    mask[: int(hgt * 0.70), :] = 0
    mask[:, : int(w * 0.55)] = 0
    ys, xs = np.where(mask > 0)
    if len(xs) < 300:
        return None
    cx = int(l + xs.mean())
    cy = int(t + ys.mean())
    return cx, cy


def game_process(pid: int) -> bool:
    try:
        handle = win32api.OpenProcess(0x0400 | 0x0010, False, pid)  # QUERY_INFORMATION | VM_READ
        try:
            path = win32process.GetModuleFileNameEx(handle, 0)
            return path.rsplit("\\", 1)[-1].lower() == "gta_sa.exe"
        finally:
            win32api.CloseHandle(handle)
    except Exception:
        return False


def main() -> None:
    game = find_any(class_name="Grand theft auto San Andreas", visible=False)
    if game:
        _, pid = win32process.GetWindowThreadProcessId(game)
        if not game_process(pid):
            print("game process could not be verified")
            return
        result = subprocess.run(["taskkill", "/PID", str(pid), "/F"], capture_output=True)
        if result.returncode:
            print("could not stop game process")
            return
    print("waiting launcher...")
    launcher = None
    for _ in range(40):
        launcher = find_window("Arizona")
        if launcher:
            break
        time.sleep(0.5)
    if not launcher:
        print("launcher not found")
        return
    print("launcher:", launcher, win32gui.GetWindowRect(launcher))
    fg = force_foreground(launcher)
    print("launcher foreground:", fg)
    if not fg:
        return
    _, launcher_pid = win32process.GetWindowThreadProcessId(launcher)
    time.sleep(0.8)
    btn = find_play_button(launcher)
    if btn:
        print("play button:", btn)
        click(*btn)
    else:
        l, t, r, b = win32gui.GetWindowRect(launcher)
        w, hgt = r - l, b - t
        px, py = int(l + w * 0.858), int(t + hgt * 0.909)
        print("play button fallback:", px, py)
        click(px, py)

    # диалог «Выбор устройства» (#32770) с кнопкой OK
    deadline = time.time() + 40
    ok_done = False
    while time.time() < deadline and not ok_done:
        time.sleep(0.5)
        dlg = None
        def find_device_dialog(h, _):
            nonlocal dlg
            if win32gui.IsWindowVisible(h) and win32gui.GetClassName(h) == "#32770":
                _, pid = win32process.GetWindowThreadProcessId(h)
                title = win32gui.GetWindowText(h).strip().lower()
                if (pid == launcher_pid or game_process(pid)) and title in ("выбор устройства", "device selection", "select device"):
                    if dlg is None:
                        dlg = h
            return True

        win32gui.EnumWindows(find_device_dialog, None)
        if dlg:
            def child_cb(ch, _):
                nonlocal ok_done
                if win32gui.GetClassName(ch) == "Button":
                    txt = win32gui.GetWindowText(ch).replace("&", "").strip().lower()
                    if txt in ("ок", "ok"):
                        win32gui.SendMessage(ch, win32con.BM_CLICK, 0, 0)
                        ok_done = True
                        print("device dialog OK clicked")
                return True

            try:
                win32gui.EnumChildWindows(dlg, child_cb, None)
            except Exception as exc:  # noqa: BLE001
                print("dialog enum error:", exc)
        if find_window("Arizona RP"):
            break
    gw = None
    for _ in range(140):
        gw = find_window("Arizona RP")
        if gw:
            break
        # в текущей установке окно игры называется «Arizona» (класс Grand theft auto San Andreas)
        cand = find_any(class_name="Grand theft auto San Andreas")
        if cand:
            gw = cand
            break
        time.sleep(0.5)
    print("game window:", gw)
    if gw:
        print("waiting for script load...")
        time.sleep(26)
        log_path = r"D:\SteamLibrary\Arizona Games Launcher\bin\arizona\moonloader\moonloader.log"
        try:
            data = open(log_path, "rb").read().decode("cp1251", "replace")
            lines = [x for x in data.splitlines() if "Arizona Miner" in x or "az_miner" in x or "error" in x.lower()]
            print("\n".join(lines[-12:]))
        except OSError as exc:
            print("log read error:", exc)


if __name__ == "__main__":
    main()
