"""v20: ghi file an toàn – ghi file tạm cùng thư mục rồi đổi tên (tắt cửa sổ / mất điện giữa lúc ghi không làm hỏng file cũ)."""
from __future__ import annotations

import os
import threading
import time
import uuid
from pathlib import Path


def atomic_write_text(path, text: str, encoding: str = "utf-8", newline: str | None = "") -> Path:
    """newline="" -> giữ nguyên '\\n' (json/html); newline=None -> xuống dòng kiểu hệ điều hành (CRLF trên Windows,
    như write_text trước v20 – dùng cho watch.txt). v20.1: tên file tạm riêng cho từng tiến trình + luồng + lần ghi."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex[:8]}.tmp")
    try:
        with open(tmp, "w", encoding=encoding, newline=newline) as f:
            f.write(text)
            f.flush()
            try:
                os.fsync(f.fileno())
            except OSError:
                pass
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise
    for i in range(5):  # Windows: file đang bị đọc (antivirus / trình duyệt) -> thử lại vài lần
        try:
            os.replace(tmp, path)
            return path
        except PermissionError:
            if i == 4:
                try:
                    tmp.unlink()
                except OSError:
                    pass
                raise
            time.sleep(0.2 * (i + 1))
    return path
