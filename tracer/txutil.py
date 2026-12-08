"""Hàm đọc giao dịch dùng chung (bản đồ / cảnh báo / quét holder) – v15 gộp các bản trùng lặp."""
from __future__ import annotations

from .known import WSOL_MINT as WSOL


def account_keys(tx) -> list[str]:
    ks = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    return [k.get("pubkey") if isinstance(k, dict) else k for k in ks]


def keys_with_signer(tx) -> list[tuple[str, bool]]:
    ks = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    return [(k.get("pubkey"), bool(k.get("signer"))) if isinstance(k, dict) else (k, False) for k in ks]


def signers(tx) -> list[str]:
    ks = ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys") or []
    return [k.get("pubkey") for k in ks if isinstance(k, dict) and k.get("signer")]


def ui(b) -> float:
    t = b.get("uiTokenAmount") or {}
    return float(t.get("uiAmountString") or t.get("uiAmount") or 0)


def token_bal(lst, mint, owner) -> float:
    return sum(ui(b) for b in lst or [] if b.get("mint") == mint and b.get("owner") == owner)


def token_delta(tx, mint, owner) -> float:
    m = tx.get("meta") or {}
    return token_bal(m.get("postTokenBalances"), mint, owner) - token_bal(m.get("preTokenBalances"), mint, owner)


def lamport_delta(tx, owner) -> float:
    ks, m = account_keys(tx), tx.get("meta") or {}
    if owner not in ks:
        return 0.0
    i = ks.index(owner)
    pre, post = m.get("preBalances") or [], m.get("postBalances") or []
    return (post[i] - pre[i]) / 1e9 if i < len(pre) and i < len(post) else 0.0


def sol_delta(tx, owner) -> float:
    """SOL thay đổi của ví = lamports + WSOL (swap AMM trả bằng WSOL)."""
    return lamport_delta(tx, owner) + token_delta(tx, WSOL, owner)


def owner_deltas(tx, mint) -> dict:
    m = tx.get("meta") or {}
    out: dict[str, float] = {}
    for lst, sg in ((m.get("preTokenBalances"), -1), (m.get("postTokenBalances"), 1)):
        for b in lst or []:
            if b.get("mint") == mint and b.get("owner"):
                out[b["owner"]] = out.get(b["owner"], 0) + sg * ui(b)
    return out


def wsol_by_owner(tx) -> dict:
    return owner_deltas(tx, WSOL)


def counterparts(tx, mint, owner, sign) -> dict:
    """Ví phía bên kia của lệnh chuyển token: sign=-1 -> ví GỬI (số dư giảm), +1 -> ví NHẬN."""
    return {o: abs(d) for o, d in owner_deltas(tx, mint).items() if o != owner and d * sign > 0}


def router_trade(tx, mint, owner, pools=frozenset(), pool_price: float = 0.0) -> tuple[int, float, list]:
    """Mua/bán qua bot/router: token của ví đi thẳng từ/tới POOL trong khi SOL của ví (gần như) không đổi.
    Pool = ví pool đã biết, HOẶC ví bên kia KHÔNG ký giao dịch và có WSOL đổi NGƯỢC chiều token (v15: bỏ ví cùng ký để tránh
    nhầm giao dịch OTC giữa 2 ví thường; nếu biết giá pool thì giá ngầm định phải trong khoảng ×5).
    Trả (+1 mua / -1 bán / 0 không phải, SOL pool nhận/trả, danh sách pool)."""
    d = token_delta(tx, mint, owner)
    if not d:
        return 0, 0.0, []
    cp = counterparts(tx, mint, owner, -1 if d > 0 else 1)
    wd = wsol_by_owner(tx)
    sg = set(signers(tx))
    pl = []
    for o, amt in cp.items():
        if o in pools:
            pl.append(o)
            continue
        w = wd.get(o, 0) * (1 if d > 0 else -1)
        if w > 0 and o not in sg:
            if pool_price:
                px = w / max(amt, 1e-12) * 1e6
                if not (pool_price / 5 <= px <= pool_price * 5):
                    continue
            pl.append(o)
    if not pl:
        return 0, 0.0, []
    return (1 if d > 0 else -1), sum(abs(wd.get(o, 0)) for o in pl), pl
