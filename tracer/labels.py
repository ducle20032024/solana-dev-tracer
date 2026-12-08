"""Nạp danh sách ví dev (seed), ví sàn CEX và nhãn tuỳ chỉnh."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

from .known import IGNORE_ADDRESSES

B58_RE = re.compile(r"^[1-9A-HJ-NP-Za-km-z]{32,44}$")


def is_valid_address(addr: str) -> bool:
    return bool(B58_RE.match(addr or ""))


@dataclass
class Label:
    label: str
    type: str  # cex | stop | service | ignore | wallet
    exchange: str = ""
    source: str = ""


class LabelBook:
    def __init__(self, cex: dict[str, Label], custom: dict[str, Label],
                 services: dict[str, Label] | None = None):
        self.cex = cex
        self.custom = custom
        self.services = services or {}

    @classmethod
    def load(cls, data_dir: Path, services_path: Path | None = None) -> "LabelBook":
        cex: dict[str, Label] = {}
        p = data_dir / "cex_wallets.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            for addr, info in (raw.get("wallets") or {}).items():
                if is_valid_address(addr):
                    cex[addr] = Label(info.get("label") or info.get("exchange", "CEX"), "cex",
                                      info.get("exchange", "CEX"), info.get("source", ""))
        custom: dict[str, Label] = {}
        p = data_dir / "custom_labels.json"
        if p.exists():
            raw = json.loads(p.read_text(encoding="utf-8"))
            items = raw.get("labels", raw) if isinstance(raw, dict) else {}
            for addr, info in items.items():
                if not is_valid_address(addr):
                    continue
                if isinstance(info, str):
                    info = {"label": info, "type": "wallet"}
                t = (info.get("type") or "wallet").lower()
                if t not in ("cex", "stop", "ignore", "wallet"):
                    t = "wallet"
                custom[addr] = Label(info.get("label", ""), t, info.get("exchange", ""), "custom")
        services: dict[str, Label] = {}
        sp = services_path or (data_dir.parent / "labels" / "services.json")
        if sp.exists():
            raw = json.loads(sp.read_text(encoding="utf-8"))
            for addr, info in (raw.get("wallets") or {}).items():
                # bắt buộc có nguồn công khai, HOẶC ghi chú "tự phát hiện, cần xác minh"
                src = info.get("source") or ""
                note = (info.get("note") or "").strip()
                if not src and note.lower().startswith("tự phát hiện"):
                    src = note
                if is_valid_address(addr) and src:
                    services[addr] = Label(info.get("label") or "Dịch vụ", "service",
                                           info.get("kind", ""), src)
        # v15: ví dịch vụ / bot phát tiền hàng loạt do lựa chọn 3 tự phát hiện (bảng funder_kind trong cache.db) -> dùng chung
        db = data_dir / "cache.db"
        if db.exists():
            try:
                import sqlite3
                c = sqlite3.connect(f"file:{db.as_posix()}?mode=ro", uri=True, timeout=10)
                try:
                    for addr, note in c.execute("SELECT addr, note FROM funder_kind WHERE kind='service'"):
                        if is_valid_address(addr) and addr not in services:
                            services[addr] = Label("Dịch vụ/bot (tự phát hiện)", "service", "", "tự phát hiện: " + (note or ""))
                finally:
                    c.close()
            except Exception:  # noqa: BLE001 – chưa có bảng / db cũ
                pass
        return cls(cex, custom, services)

    def get(self, addr: str) -> Label | None:
        """Nhãn tuỳ chỉnh của người dùng được ưu tiên hơn danh sách CEX có sẵn."""
        if addr in self.custom:
            return self.custom[addr]
        if addr in self.cex:
            return self.cex[addr]
        if addr in self.services:
            return self.services[addr]
        if addr in IGNORE_ADDRESSES:
            return Label(IGNORE_ADDRESSES[addr], "ignore")
        return None

    def is_stop(self, addr: str) -> bool:
        lb = self.get(addr)
        return bool(lb and lb.type in ("cex", "stop", "service"))

    def is_ignored(self, addr: str) -> bool:
        lb = self.get(addr)
        return bool(lb and lb.type == "ignore")


def load_seeds(path: Path) -> dict[str, dict]:
    """Đọc dev_wallets.json: {"<address>": {"label": "...", "depth": 0}, ...}."""
    if not path.exists():
        raise FileNotFoundError(f"Không thấy file ví dev: {path}")
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    seeds: dict[str, dict] = {}
    if isinstance(raw, list):  # hỗ trợ cả dạng list địa chỉ
        raw = {a: {} for a in raw}
    for addr, info in raw.items():
        addr = addr.strip()
        if not is_valid_address(addr):
            print(f"  [!] Bỏ qua địa chỉ không hợp lệ trong {path.name}: {addr}")
            continue
        info = info if isinstance(info, dict) else {"label": str(info)}
        seeds[addr] = {"label": info.get("label") or f"Dev {addr[:4]}", "depth": info.get("depth", 0)}
    return seeds
