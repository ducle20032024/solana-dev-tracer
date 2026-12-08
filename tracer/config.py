"""Cấu hình: đọc .env / biến môi trường. KHÔNG bao giờ in hay lưu API key."""
from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
OUTPUT_DIR = ROOT / "output"
VENDOR_DIR = ROOT / "vendor"

PUBLIC_RPC = "https://api.mainnet-beta.solana.com"
# Các endpoint công khai (không cần key) của Solana; luân phiên để giảm bị giới hạn.
PUBLIC_RPCS = [PUBLIC_RPC, "https://api.mainnet.solana.com"]

try:  # python-dotenv là tuỳ chọn
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:  # pragma: no cover
    pass


@dataclass
class RpcConfig:
    url: str
    kind: str  # "helius" | "custom" | "public"
    rps: float
    workers: int
    batch_size: int
    secrets: list = field(default_factory=list)  # chuỗi cần che khi in lỗi
    alt_urls: list = field(default_factory=list)  # endpoint luân phiên thêm (cùng loại)

    @property
    def display(self) -> str:
        """Tên hiển thị an toàn (không lộ key)."""
        if self.kind == "helius":
            return "Helius RPC"
        if self.kind == "public":
            return "RPC công khai Solana (api.mainnet-beta / api.mainnet)"
        return "RPC tuỳ chỉnh (RPC_URL)"


def load_rpc_config(rps: float | None = None, workers: int | None = None) -> RpcConfig:
    helius = os.environ.get("HELIUS_API_KEY", "").strip()
    rpc_url = os.environ.get("RPC_URL", "").strip()
    if helius:
        cfg = RpcConfig(
            url=f"https://mainnet.helius-rpc.com/?api-key={helius}",
            kind="helius", rps=8.0, workers=6, batch_size=10, secrets=[helius],
        )
    elif rpc_url:
        cfg = RpcConfig(url=rpc_url, kind="custom", rps=5.0, workers=4, batch_size=10,
                        secrets=_secrets_in_url(rpc_url))
    else:
        cfg = public_config()
    if rps:
        cfg.rps = rps
    if workers:
        cfg.workers = workers
    env_rps = os.environ.get("RPC_RPS", "").strip()
    if env_rps and not rps:
        try:
            cfg.rps = float(env_rps)
        except ValueError:
            pass
    return _cap(cfg)


# v20.1: gói Helius FREE = 10 req/s -> mặc định 8, TRẦN CỨNG 10 (kể cả khi .env/--rps đặt cao hơn)
HARD_MAX_RPS = 10.0


def _cap(cfg: "RpcConfig") -> "RpcConfig":
    if cfg.kind != "public" and cfg.rps > HARD_MAX_RPS:
        cfg.rps = HARD_MAX_RPS
    return cfg


def public_config() -> RpcConfig:
    return RpcConfig(url=PUBLIC_RPC, kind="public", rps=0.3, workers=2, batch_size=1,
                     alt_urls=PUBLIC_RPCS[1:])


def load_rpc_chain(rps: float | None = None, workers: int | None = None) -> list[RpcConfig]:
    """Chuỗi RPC dự phòng: Helius -> RPC_URL -> RPC công khai.
    Nếu key hết hạn mức / bị từ chối, tự chuyển sang RPC kế tiếp."""
    chain = []
    helius = os.environ.get("HELIUS_API_KEY", "").strip()
    rpc_url = os.environ.get("RPC_URL", "").strip()
    if helius:
        chain.append(RpcConfig(url=f"https://mainnet.helius-rpc.com/?api-key={helius}",
                               kind="helius", rps=8.0, workers=6, batch_size=10, secrets=[helius]))
    if rpc_url:
        chain.append(RpcConfig(url=rpc_url, kind="custom", rps=5.0, workers=4, batch_size=10,
                               secrets=_secrets_in_url(rpc_url)))
    chain.append(public_config())
    env_rps = os.environ.get("RPC_RPS", "").strip()
    for c in chain:
        if rps:
            c.rps = rps
        elif env_rps and c.kind != "public":
            try:
                c.rps = float(env_rps)
            except ValueError:
                pass
        if workers:
            c.workers = workers
        _cap(c)
    return chain


def _secrets_in_url(url: str) -> list:
    """Lấy các phần nhạy cảm trong URL (query, path dài) để che khi in log."""
    from urllib.parse import urlparse, parse_qsl

    p = urlparse(url)
    out = [v for _, v in parse_qsl(p.query) if len(v) >= 8]
    for part in p.path.split("/"):
        if len(part) >= 16:
            out.append(part)
    return out
