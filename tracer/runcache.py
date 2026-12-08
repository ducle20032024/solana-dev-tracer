"""v20: kho giao dịch dùng chung giữa các bước của 1 lượt chạy (bước 1 bản đồ -> 3 holder -> 2 cảnh báo).

Mỗi giao dịch (jsonParsed, đã xác nhận – không bao giờ đổi) chỉ tải 1 lần: bước sau đọc lại từ data/run_cache.db (file riêng, không tranh khoá với cache.db)
thay vì gọi getTransaction lần nữa. Chỉ giữ giao dịch gần đây (keep_hours) và xoá sau ttl_hours để file không phình.
Chỉ lưu dữ liệu on-chain công khai – không lưu key / cấu hình RPC.
"""
from __future__ import annotations

import json
import threading
import time
import zlib
from pathlib import Path

from .db import open_db

SCHEMA = """
CREATE TABLE IF NOT EXISTS run_tx (sig TEXT PRIMARY KEY, block_time INTEGER, saved REAL, tx BLOB);
CREATE INDEX IF NOT EXISTS idx_run_tx_saved ON run_tx(saved);
"""
DEFAULTS = {"enabled": True, "keep_hours": 72.0, "ttl_hours": 12.0}


class TxStore:
    def __init__(self, path, keep_hours: float = 72.0, ttl_hours: float = 12.0, now=None):
        self.conn = open_db(Path(path) if str(path) != ":memory:" else ":memory:", check_same_thread=False)
        self.conn.executescript(SCHEMA)
        try:  # v20.2: chỉ là kho tạm -> không cần fsync mỗi lần ghi (máy Windows/ổ chậm: đỡ vài chục ms mỗi lô)
            self.conn.execute("PRAGMA synchronous=OFF")
        except Exception:  # noqa: BLE001
            pass
        self.lock = threading.Lock()
        self.keep_s = float(keep_hours or 0) * 3600
        self.ttl_s = float(ttl_hours or 0) * 3600
        self.now = now
        self.hits = 0
        self.saved = 0
        self.prune()

    def _now(self) -> float:
        return self.now or time.time()

    def prune(self) -> int:
        if not self.ttl_s:
            return 0
        with self.lock:
            n = self.conn.execute("DELETE FROM run_tx WHERE saved < ?", (self._now() - self.ttl_s,)).rowcount
            self.conn.commit()
        return n or 0

    def get_many(self, sigs: list[str]) -> dict[str, dict]:
        out: dict[str, dict] = {}
        if not sigs:
            return out
        with self.lock:
            for i in range(0, len(sigs), 500):
                chunk = sigs[i:i + 500]
                q = "SELECT sig, tx FROM run_tx WHERE saved >= ? AND sig IN (%s)" % ",".join("?" * len(chunk))
                for sig, blob in self.conn.execute(q, [self._now() - self.ttl_s if self.ttl_s else 0, *chunk]):
                    try:
                        out[sig] = json.loads(zlib.decompress(blob).decode("utf-8"))
                    except Exception:  # noqa: BLE001 – bản ghi hỏng -> tải lại
                        continue
        self.hits += len(out)
        return out

    def put_many(self, items: list[tuple[str, dict]]) -> int:
        """Chỉ lưu giao dịch có blockTime trong keep_hours gần đây (các bước khác cần đúng phần này)."""
        cut = self._now() - self.keep_s if self.keep_s else 0
        rows = []
        for sig, tx in items:
            if not tx or not sig:
                continue
            bt = tx.get("blockTime") or 0
            if cut and bt and bt < cut:
                continue
            rows.append((sig, bt, self._now(), zlib.compress(json.dumps(tx, separators=(",", ":")).encode("utf-8"), 6)))
        if not rows:
            return 0
        with self.lock:
            self.conn.executemany("INSERT OR REPLACE INTO run_tx VALUES (?,?,?,?)", rows)
            self.conn.commit()
        self.saved += len(rows)
        return len(rows)

    def count(self) -> int:
        with self.lock:
            return self.conn.execute("SELECT COUNT(*) FROM run_tx").fetchone()[0]

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001
            pass


def attach_store(rpc, rules: dict | None, db_path) -> "TxStore | None":
    """Gắn kho dùng chung vào client RPC (flag_rules.json -> run_cache). Lỗi -> chạy như cũ (không kho)."""
    cfg = dict(DEFAULTS, **(((rules or {}).get("run_cache")) or {}))
    if not cfg.get("enabled", True) or rpc is None:
        return None
    try:
        st = TxStore(db_path, float(cfg.get("keep_hours") or 0), float(cfg.get("ttl_hours") or 0))
    except Exception:  # noqa: BLE001
        return None
    rpc.tx_store = st
    return st
