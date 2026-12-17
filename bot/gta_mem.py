"""Чтение памяти GTA: San Andreas (SA-MP) для бота шахты.

Смещения взяты из логики MoonLoader-скрипта Ultimate Miner v2.1.1-opt (gta_sa.exe 1.0 US / Arizona):
- пул объектов 0xB7449C (CPool, шаг 0x19C): модель объекта +0x22, матрица +0x14, позиция в матрице +0x30;
- пул педов 0xB74490 (шаг 0x7C4) — чтобы не бежать к руде, которую уже копает другой игрок;
- указатель на педа игрока 0xB7CD98: матрица +0x14 (позиция +0x30, «вперёд» +0x10);
- камера 0xB6F028: единичный вектор взгляда +0x304, позиция +0x310.

Модуль только читает память процесса игры (OpenProcess + ReadProcessMemory), ничего не пишет и не внедряется.
"""
from __future__ import annotations

import ctypes
import math
import re
import struct
from dataclasses import dataclass

import win32gui
import win32process

ADDR_OBJECT_POOL = 0xB7449C
ADDR_PED_POOL = 0xB74490
ADDR_PLAYER_PED = 0xB7CD98
ADDR_CAMERA = 0xB6F028

OBJ_STRIDE = 0x19C
PED_STRIDE = 0x7C4
OFF_MODEL_INDEX = 0x22
OFF_MATRIX_PTR = 0x14
MATRIX_FWD = 0x10
MATRIX_POS = 0x30
CAM_DIR = 0x304
CAM_POS = 0x310
ORE_MODEL = 3930

PROCESS_VM_READ = 0x0010
PROCESS_QUERY_INFORMATION = 0x0400


class MemoryReadError(RuntimeError):
    """Не удалось прочитать пул/структуру памяти игры.

    Это ошибка чтения, а НЕ пустой результат: «объектов нет» бывает только при успешном скане.
    """


@dataclass(frozen=True)
class Vec3:
    x: float
    y: float
    z: float

    def dist(self, other: "Vec3") -> float:
        return math.dist((self.x, self.y, self.z), (other.x, other.y, other.z))

    def dist2d(self, other: "Vec3") -> float:
        return math.hypot(self.x - other.x, self.y - other.y)


@dataclass(frozen=True)
class PlayerState:
    pos: Vec3
    fwd: Vec3

    @property
    def yaw(self) -> float:
        return math.degrees(math.atan2(self.fwd.y, self.fwd.x)) % 360.0


@dataclass(frozen=True)
class CameraState:
    pos: Vec3
    dir: Vec3

    @property
    def yaw(self) -> float:
        return math.degrees(math.atan2(self.dir.y, self.dir.x)) % 360.0


class ProcessMemory:
    """Минимальная обёртка над OpenProcess/ReadProcessMemory (только чтение)."""

    def __init__(self, pid: int) -> None:
        k32 = ctypes.windll.kernel32
        k32.OpenProcess.restype = ctypes.c_void_p
        k32.OpenProcess.argtypes = [ctypes.c_uint32, ctypes.c_int, ctypes.c_uint32]
        k32.ReadProcessMemory.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_size_t, ctypes.POINTER(ctypes.c_size_t)
        ]
        k32.ReadProcessMemory.restype = ctypes.c_int
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle.restype = ctypes.c_int
        self._k32 = k32
        self.pid = pid
        self._handle = k32.OpenProcess(PROCESS_VM_READ | PROCESS_QUERY_INFORMATION, False, pid)
        if not self._handle:
            raise OSError(f"OpenProcess(pid={pid}) не удался, код {ctypes.GetLastError()}")

    @property
    def opened(self) -> bool:
        return bool(self._handle)

    def read(self, addr: int, size: int) -> bytes | None:
        if not self._handle:
            return None
        buf = ctypes.create_string_buffer(size)
        got = ctypes.c_size_t(0)
        ok = self._k32.ReadProcessMemory(
            self._handle, ctypes.c_void_p(addr), buf, size, ctypes.byref(got)
        )
        if not ok or got.value != size:
            return None
        return buf.raw

    def u32(self, addr: int) -> int | None:
        raw = self.read(addr, 4)
        return struct.unpack("<I", raw)[0] if raw else None

    def floats(self, addr: int, count: int) -> tuple[float, ...] | None:
        raw = self.read(addr, 4 * count)
        return struct.unpack(f"<{count}f", raw) if raw else None

    def close(self) -> None:
        handle, self._handle = self._handle, None
        if handle:
            try:
                self._k32.CloseHandle(handle)
            except Exception:
                pass

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass


_BROWSER_CLASS_PARTS = (
    "chrome_widgetwin", "mozillawindowclass", "applicationframewindow", "ieframe", "operawindowclass",
)
_GTA_CLASS_PARTS = ("grand theft auto", "gta", "samp")


def find_game_pid(title_regex: str) -> int | None:
    """PID процесса GTA, подходящего под регулярку.

    Учитываются окна игры (класс Grand theft auto San Andreas и т.п.) и отсекаются браузерные/Electron
    окна (например, окно лаунчера с тем же заголовком «Arizona»). Свёрнутое окно тоже подходит:
    чтение памяти процесса работает независимо от видимости и фокуса окна.
    """
    try:
        regex = re.compile(title_regex, re.IGNORECASE)
    except re.error:
        return None
    found: list[tuple[int, int, int]] = []  # (приоритет: 0 — класс GTA, 1 — прочее; свёрнуто; pid)

    def callback(hwnd: int, _param: object) -> bool:
        if not win32gui.IsWindowVisible(hwnd):
            return True
        try:
            cls = win32gui.GetClassName(hwnd).lower()
        except Exception:
            return True
        if any(part in cls for part in _BROWSER_CLASS_PARTS):
            return True
        title = win32gui.GetWindowText(hwnd)
        if not title:
            return True
        if not (regex.search(title) or regex.search(cls)):
            return True
        try:
            pid = int(win32process.GetWindowThreadProcessId(hwnd)[1])
            iconic = 1 if win32gui.IsIconic(hwnd) else 0
        except Exception:
            return True
        is_gta = any(part in cls for part in _GTA_CLASS_PARTS)
        found.append((0 if is_gta else 1, iconic, pid))
        return True

    win32gui.EnumWindows(callback, None)
    if not found:
        return None
    found.sort()
    return found[0][2]


class GtaMemory:
    """Высокоуровневое чтение состояния игры (игрок, камера, руда, педы)."""

    def __init__(self, pid: int) -> None:
        self.pm = ProcessMemory(pid)
        self.pid = pid

    @classmethod
    def connect(cls, window_title_regex: str) -> "GtaMemory | None":
        pid = find_game_pid(window_title_regex)
        if pid is None:
            return None
        try:
            return cls(pid)
        except OSError:
            return None

    def close(self) -> None:
        self.pm.close()

    def _matrix_pos(self, matrix_ptr: int) -> Vec3 | None:
        values = self.pm.floats(matrix_ptr + MATRIX_POS, 3)
        return Vec3(*values) if values else None

    def player(self) -> PlayerState | None:
        ped = self.pm.u32(ADDR_PLAYER_PED)
        if not ped:
            return None
        matrix = self.pm.u32(ped + OFF_MATRIX_PTR)
        if not matrix:
            return None
        values = self.pm.floats(matrix, 16)
        if not values:
            return None
        pos = Vec3(values[12], values[13], values[14])
        fwd = Vec3(values[4], values[5], values[6])
        if not (-4000.0 < pos.x < 4000.0 and -4000.0 < pos.y < 4000.0 and -500.0 < pos.z < 1000.0):
            return None
        if abs(fwd.x) + abs(fwd.y) < 0.01:
            return None
        return PlayerState(pos, fwd)

    def camera(self) -> CameraState | None:
        direction = self.pm.floats(ADDR_CAMERA + CAM_DIR, 3)
        position = self.pm.floats(ADDR_CAMERA + CAM_POS, 3)
        if not direction or not position:
            return None
        length = math.sqrt(direction[0] ** 2 + direction[1] ** 2 + direction[2] ** 2)
        if length < 0.1 or not math.isfinite(length):
            return None
        return CameraState(
            Vec3(*position),
            Vec3(direction[0] / length, direction[1] / length, direction[2] / length),
        )

    def _scan_pool(self, pool_addr: int, stride: int, model_filter: set[int] | None) -> list[tuple[Vec3, int, int]]:
        pool_ptr = self.pm.u32(pool_addr)
        if not pool_ptr:
            raise MemoryReadError(f"пул 0x{pool_addr:X}: нулевой указатель (игра ещё не загружена?)")
        header = self.pm.read(pool_ptr, 0x14)
        if header is None:
            raise MemoryReadError(f"пул 0x{pool_addr:X}: не прочитан заголовок")
        p_objects, p_bytemap, n_size, _first_free = struct.unpack("<IIii", header[:16])
        if not p_objects or not p_bytemap or not (0 < n_size <= 12000):
            raise MemoryReadError(
                f"пул 0x{pool_addr:X}: некорректный заголовок (objects=0x{p_objects:X}, bytemap=0x{p_bytemap:X}, n={n_size})"
            )
        flags = self.pm.read(p_bytemap, n_size)
        if flags is None:
            raise MemoryReadError(f"пул 0x{pool_addr:X}: не прочитана карта занятости")
        block = self.pm.read(p_objects, n_size * stride)
        if block is None:
            raise MemoryReadError(f"пул 0x{pool_addr:X}: не прочитан блок объектов ({n_size}x{stride})")
        out: list[tuple[Vec3, int, int]] = []
        unpack_model = struct.Struct("<H").unpack_from
        unpack_ptr = struct.Struct("<I").unpack_from
        for i in range(n_size):
            if flags[i] & 0x80:
                continue
            off = i * stride
            model = unpack_model(block, off + OFF_MODEL_INDEX)[0]
            if model_filter is not None and model not in model_filter:
                continue
            matrix = unpack_ptr(block, off + OFF_MATRIX_PTR)[0]
            if not matrix:
                continue
            pos = self._matrix_pos(matrix)
            if pos is None:
                if model_filter is not None:
                    raise MemoryReadError("координаты объекта руды не прочитаны")
                continue
            if pos.x == 0.0 and pos.y == 0.0:
                continue
            out.append((pos, int(model), p_objects + off))
        return out

    def objects(self) -> list[tuple[int, Vec3]]:
        """Все видимые объекты сервера: (модель, позиция)."""
        return [(model, pos) for pos, model, _ptr in self._scan_pool(ADDR_OBJECT_POOL, OBJ_STRIDE, None)]

    def ores(self, models: tuple[int, ...] = (ORE_MODEL,)) -> list[Vec3]:
        """Позиции видимых (заспавненных) объектов руды указанных моделей (по умолчанию 3930)."""
        wanted = set(models)
        return [pos for pos, model, _ptr in self._scan_pool(ADDR_OBJECT_POOL, OBJ_STRIDE, wanted)]

    def peds(self) -> list[Vec3]:
        """Позиции всех видимых педов (игроки, NPC) — для проверки занятости руды."""
        return [pos for pos, _model, _ptr in self._scan_pool(ADDR_PED_POOL, PED_STRIDE, None)]
