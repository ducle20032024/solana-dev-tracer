"""v20.3: giữ máy KHÔNG ngủ (sleep) trong lúc chạy – người dùng đã duyệt.

Windows: SetThreadExecutionState(ES_CONTINUOUS | ES_SYSTEM_REQUIRED) lúc bắt đầu, trả lại ES_CONTINUOUS khi xong
(kể cả lỗi / Ctrl+C – dùng `with keep_awake():` hoặc gọi release() trong finally). Màn hình vẫn được tắt bình thường
(không đặt ES_DISPLAY_REQUIRED). Máy khác (Linux / macOS) hoặc không gọi được -> không làm gì.
Chỉ đổi trạng thái nguồn của CHÍNH tiến trình này; tiến trình thoát thì Windows tự trả lại."""
from __future__ import annotations

import sys

ES_CONTINUOUS = 0x80000000
ES_SYSTEM_REQUIRED = 0x00000001

_STATE = {"active": False, "depth": 0}


def _api():
    if not sys.platform.startswith("win"):
        return None
    try:
        import ctypes
        return ctypes.windll.kernel32.SetThreadExecutionState  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001
        return None


def acquire(api=None) -> bool:
    """Bật giữ máy thức. Trả về True nếu đã gọi được Windows API (False = không phải Windows / lỗi)."""
    _STATE["depth"] += 1
    if _STATE["active"]:
        return True
    f = api or _api()
    if f is None:
        return False
    try:
        ok = bool(f(ES_CONTINUOUS | ES_SYSTEM_REQUIRED))
    except Exception:  # noqa: BLE001
        ok = False
    _STATE["active"] = ok
    return ok


def release(api=None) -> bool:
    """Trả máy về chế độ ngủ bình thường (lần release cuối cùng mới thật sự trả)."""
    _STATE["depth"] = max(0, _STATE["depth"] - 1)
    if _STATE["depth"] or not _STATE["active"]:
        return False
    f = api or _api()
    _STATE["active"] = False
    if f is None:
        return False
    try:
        return bool(f(ES_CONTINUOUS))
    except Exception:  # noqa: BLE001
        return False


class keep_awake:
    """with keep_awake(): ...  – bật khi vào, LUÔN trả lại khi ra (kể cả KeyboardInterrupt / lỗi)."""

    def __init__(self, api=None, log=None):
        self.api, self.log, self.on = api, log, False

    def __enter__(self):
        self.on = acquire(self.api)
        if self.on and self.log:
            self.log("💡 Giữ máy không ngủ trong lúc chạy (tự trả lại khi xong)")
        return self

    def __exit__(self, *exc):
        release(self.api)
        return False
