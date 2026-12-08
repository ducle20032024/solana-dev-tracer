"""v20.3: chương trình TỰ ghi bản sao UTF-8 của mọi dòng in ra màn hình vào file log (vẫn in ra cửa sổ như cũ).

Lý do: chạy qua Task Scheduler + PowerShell `Tee-Object` (PowerShell 5.1) ghi file UTF-16 – khó đọc / khó gửi. Giờ
không cần Tee nữa: trace.py --log-file logs\\xxx.log (lựa chọn 5 tự đặt logs\\run_<giờ>.log). Tiến trình con (các bước
của lựa chọn 5) ghi NỐI vào cùng file qua biến môi trường DEV_TRACER_LOG_FILE.
An toàn: chuỗi dạng api-key=... / khoá Helius trong biến môi trường bị che (***) trước khi ghi (cả màn hình lẫn file)."""
from __future__ import annotations

import os
import re
import sys
import threading
import time
from pathlib import Path

LOG_ENV = "DEV_TRACER_LOG_FILE"
_KEY_RE = re.compile(r"(api[-_]?key=)[A-Za-z0-9_\-]+", re.I)
_KEY_ENVS = ("HELIUS_API_KEY", "HELIUS_API_KEY_NEW", "HELIUS_API_KEY_NEW2", "HELIUS_API_KEY_2", "HELIUS_API_KEY_3")


def _secrets() -> list[str]:
    out = []
    for k, v in os.environ.items():
        if (k in _KEY_ENVS or k.startswith("HELIUS_API_KEY")) and v and len(v.strip()) >= 8:
            out.append(v.strip())
        elif k == "RPC_URL" and v and "key" in v.lower():
            out.append(v.strip())
    return out


def redact(text: str, secrets: list[str] | None = None) -> str:
    t = _KEY_RE.sub(r"\1***", text)
    for s in secrets if secrets is not None else _secrets():
        if s and s in t:
            t = t.replace(s, "***")
    return t


class Tee:
    def __init__(self, stream, fh, lock):
        self.stream, self.fh, self.lock = stream, fh, lock
        self.encoding = "utf-8"
        self._sec, self._n_env = _secrets(), len(os.environ)

    def write(self, s):
        if len(os.environ) != self._n_env:  # .env được nạp sau khi cài -> cập nhật danh sách khoá cần che
            self._sec, self._n_env = _secrets(), len(os.environ)
        s = redact(str(s), self._sec)
        with self.lock:
            try:
                n = self.stream.write(s) if self.stream is not None else len(s)
            except Exception:  # noqa: BLE001 – cửa sổ đã đóng: vẫn ghi file
                n = len(s)
            try:
                self.fh.write(s)
                if "\n" in s:
                    self.fh.flush()
            except Exception:  # noqa: BLE001
                pass
        return n

    def flush(self):
        for x in (self.stream, self.fh):
            try:
                x.flush()
            except Exception:  # noqa: BLE001
                pass

    def isatty(self):
        try:
            return self.stream.isatty()
        except Exception:  # noqa: BLE001
            return False

    def __getattr__(self, k):
        return getattr(self.stream, k)


_INSTALLED: dict = {}


def install(path, header: str = "") -> Path | None:
    """Ghi nối (UTF-8) mọi thứ in ra stdout/stderr vào `path`. Gọi lại nhiều lần chỉ cài 1 lần."""
    if _INSTALLED.get("path"):
        return _INSTALLED["path"]
    try:
        p = Path(path)
        p.parent.mkdir(parents=True, exist_ok=True)
        fh = open(p, "a", encoding="utf-8", errors="replace", newline="")
    except Exception:  # noqa: BLE001 – không mở được file log: chạy tiếp như cũ
        return None
    lock = threading.Lock()
    _INSTALLED.update(path=p, fh=fh, out=sys.stdout, err=sys.stderr, prev_env=os.environ.get(LOG_ENV))
    if header:
        fh.write(f"\n===== {time.strftime('%Y-%m-%d %H:%M:%S')} · {redact(header)} =====\n")
    sys.stdout = Tee(sys.stdout, fh, lock)
    sys.stderr = Tee(sys.stderr, fh, lock)
    os.environ[LOG_ENV] = str(p.resolve())
    return p


def uninstall() -> None:
    if not _INSTALLED.get("path"):
        return
    sys.stdout, sys.stderr = _INSTALLED["out"], _INSTALLED["err"]
    if _INSTALLED.get("prev_env") is None:
        os.environ.pop(LOG_ENV, None)
    else:
        os.environ[LOG_ENV] = _INSTALLED["prev_env"]
    try:
        _INSTALLED["fh"].close()
    except Exception:  # noqa: BLE001
        pass
    _INSTALLED.clear()


def prune_logs(folder, keep: int = 30, pattern: str = "run_*.log") -> int:
    """Chỉ giữ `keep` file log tự động mới nhất."""
    try:
        fs = sorted(Path(folder).glob(pattern), key=lambda f: f.stat().st_mtime, reverse=True)
    except Exception:  # noqa: BLE001
        return 0
    n = 0
    for f in fs[keep:]:
        try:
            f.unlink()
            n += 1
        except OSError:
            pass
    return n
