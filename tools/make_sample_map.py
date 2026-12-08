"""Render docs/sample-map.html from SYNTHETIC data (no network, no API key).

EXAMPLE DATA ONLY: every address below is generated from a fixed seed string and
does not belong to any real person. Run:  python tools/make_sample_map.py
"""
from __future__ import annotations

import hashlib
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from tracer.engine import GraphBuilder, Params  # noqa: E402
from tracer.flags import apply_flags  # noqa: E402
from tracer.labels import Label, LabelBook  # noqa: E402
from tracer.output import build_payload, compute_cex_hits, write_html  # noqa: E402
from tracer.parser import Transfer  # noqa: E402

_B58 = "123456789ABCDEFGHJKLMNPQRSTUVWXYZabcdefghijkmnopqrstuvwxyz"


def fake_addr(name: str) -> str:
    """Deterministic, valid-looking base58 address derived from a label (synthetic)."""
    n = int.from_bytes(hashlib.sha256(b"solana-dev-tracer-example:" + name.encode()).digest(), "big")
    s = ""
    while n:
        n, r = divmod(n, 58)
        s = _B58[r] + s
    return s


SYSTEM = "11111111111111111111111111111111"
DEV1, DEV2 = fake_addr("dev-1"), fake_addr("dev-2")
FUNDER, CEX = fake_addr("shared-funder"), fake_addr("exchange-hot-wallet")
SPLIT = [fake_addr(f"split-{i}") for i in range(6)]
SINK, MIDDLE = fake_addr("cash-out"), fake_addr("relay")
T0 = 1_760_000_000


def _t(src, dst, sol, i, asset="SOL"):
    return Transfer(f"example-sig-{i}", "0", src, dst, sol, asset, T0 + i * 60)


def transfers() -> list[Transfer]:
    tx = [_t(CEX, FUNDER, 120, 1), _t(FUNDER, DEV1, 40, 2), _t(FUNDER, DEV2, 25, 3),
          _t(DEV1, MIDDLE, 30, 10), _t(MIDDLE, SINK, 29, 11), _t(SINK, CEX, 28.5, 12)]
    tx += [_t(DEV2, w, 1.5, 20 + k) for k, w in enumerate(SPLIT)]  # fan-out to 6 wallets in minutes
    return tx


def build_example(params: Params | None = None):
    tx = transfers()
    seeds = {DEV1: {"label": "EXAMPLE Dev 1", "depth": 0}, DEV2: {"label": "EXAMPLE Dev 2", "depth": 0}}
    labels = LabelBook({CEX: Label("EXAMPLE Exchange", "cex", "ExampleEx", "synthetic")}, {})
    g = GraphBuilder(params or Params(max_depth=4, min_sol=0.1), labels, seeds,
                     transfers_fn=lambda a: [t for t in tx if a in (t.src, t.dst)],
                     ensure_fn=lambda *a, **k: None,
                     accounts_fn=lambda addrs: {a: {"exists": True, "owner": SYSTEM, "executable": False} for a in addrs},
                     log=lambda *x: None)
    g.run()
    return g


def main(out: Path = ROOT / "docs" / "sample-map.html") -> Path:
    g = build_example()
    payload = build_payload(g, {"note": "EXAMPLE DATA"}, [], {}, "combined")
    payload["cex_hits"] = compute_cex_hits(payload, 5)
    flags = {SINK: {"level": "orange", "source": "ghim tay", "rule_names": [], "reason": "EXAMPLE: cash-out path to exchange"},
             DEV2: {"level": "red", "source": "ghim tay", "rule_names": [], "reason": "EXAMPLE: split funds to 6 wallets"}}
    apply_flags(payload, flags)
    write_html(payload, out, ROOT / "tracer" / "template.html")
    return out


if __name__ == "__main__":
    print(main())
