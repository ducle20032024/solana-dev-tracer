"""Tách các lệnh chuyển SOL / WSOL / USDC / USDT từ giao dịch jsonParsed."""
from __future__ import annotations

from dataclasses import dataclass

from .known import STABLE_MINTS, SWAP_PROGRAMS, SYSTEM_PROGRAM, WSOL_MINT

LAMPORTS = 1_000_000_000


@dataclass
class Transfer:
    sig: str
    ix: str
    src: str
    dst: str
    amount: float
    asset: str  # SOL | USDC | USDT
    block_time: int | None


@dataclass
class ParsedTx:
    sig: str
    slot: int | None
    block_time: int | None
    err: bool
    is_swap: bool
    swap_program: str
    transfers: list[Transfer]


def _key_list(tx: dict) -> list[str]:
    keys = tx.get("transaction", {}).get("message", {}).get("accountKeys", []) or []
    out = []
    for k in keys:
        out.append(k.get("pubkey") if isinstance(k, dict) else k)
    # loadedAddresses (nếu RPC trả riêng, không gộp vào accountKeys)
    meta = tx.get("meta") or {}
    la = meta.get("loadedAddresses") or {}
    if la and len(out) == len(keys) and not any(isinstance(k, dict) and k.get("source") == "lookupTable" for k in keys):
        out += list(la.get("writable") or []) + list(la.get("readonly") or [])
    return out


def _token_accounts(tx: dict, keys: list[str]) -> dict[str, tuple[str, str, int]]:
    """token account -> (owner, mint, decimals) từ pre/postTokenBalances."""
    meta = tx.get("meta") or {}
    out: dict[str, tuple[str, str, int]] = {}
    for bal in (meta.get("preTokenBalances") or []) + (meta.get("postTokenBalances") or []):
        idx = bal.get("accountIndex")
        if idx is None or idx >= len(keys):
            continue
        owner = bal.get("owner")
        if not owner:
            continue
        dec = (bal.get("uiTokenAmount") or {}).get("decimals", 0)
        out[keys[idx]] = (owner, bal.get("mint", ""), int(dec or 0))
    return out


def _iter_instructions(tx: dict):
    msg = tx.get("transaction", {}).get("message", {})
    outer = msg.get("instructions", []) or []
    inner_map: dict[int, list] = {}
    for grp in (tx.get("meta") or {}).get("innerInstructions") or []:
        inner_map[grp.get("index")] = grp.get("instructions") or []
    for i, ins in enumerate(outer):
        yield f"{i}", ins
        for j, sub in enumerate(inner_map.get(i, [])):
            yield f"{i}.{j}", sub


def parse_transaction(tx: dict, sig: str | None = None, include_stables: bool = True) -> ParsedTx | None:
    if not tx:
        return None
    sig = sig or (tx.get("transaction", {}).get("signatures") or [None])[0]
    meta = tx.get("meta") or {}
    block_time = tx.get("blockTime")
    err = meta.get("err") is not None
    keys = _key_list(tx)
    token_accts = _token_accounts(tx, keys)

    programs = set()
    for _, ins in _iter_instructions(tx):
        pid = ins.get("programId")
        if pid:
            programs.add(pid)
    swap_prog = next((SWAP_PROGRAMS[p] for p in programs if p in SWAP_PROGRAMS), "")

    transfers: list[Transfer] = []
    if not err:
        for ix, ins in _iter_instructions(tx):
            parsed = ins.get("parsed")
            if not isinstance(parsed, dict):
                continue
            prog = ins.get("program")
            typ = parsed.get("type")
            info = parsed.get("info") or {}
            if prog == "system" and typ in ("transfer", "transferWithSeed"):
                lam = int(info.get("lamports") or 0)
                src, dst = info.get("source"), info.get("destination")
                # chuyển SOL vào token account WSOL -> quy về chủ sở hữu
                if src in token_accts:
                    src = token_accts[src][0]
                if dst in token_accts:
                    dst = token_accts[dst][0]
                if src and dst and src != dst and lam > 0:
                    transfers.append(Transfer(sig, ix, src, dst, lam / LAMPORTS, "SOL", block_time))
            elif prog == "system" and typ in ("createAccount", "createAccountWithSeed"):
                # chỉ tính khi tạo tài khoản ví thường (owner = System Program)
                if info.get("owner") == SYSTEM_PROGRAM:
                    lam = int(info.get("lamports") or 0)
                    src, dst = info.get("source"), info.get("newAccount")
                    if src and dst and src != dst and lam > 0:
                        transfers.append(Transfer(sig, ix, src, dst, lam / LAMPORTS, "SOL", block_time))
            elif prog in ("spl-token", "spl-token-2022") and typ in ("transfer", "transferChecked"):
                s_acc, d_acc = info.get("source"), info.get("destination")
                s = token_accts.get(s_acc)
                d = token_accts.get(d_acc)
                mint = info.get("mint") or (s[1] if s else (d[1] if d else ""))
                if mint == WSOL_MINT:
                    asset = "SOL"
                elif include_stables and mint in STABLE_MINTS:
                    asset = STABLE_MINTS[mint]
                else:
                    continue
                if typ == "transferChecked":
                    ta = info.get("tokenAmount") or {}
                    amount = float(ta.get("uiAmountString") or ta.get("uiAmount") or 0)
                else:
                    dec = (s or d or ("", "", 9 if asset == "SOL" else 6))[2]
                    amount = int(info.get("amount") or 0) / (10 ** dec)
                src_owner = s[0] if s else info.get("authority") or info.get("multisigAuthority")
                dst_owner = d[0] if d else None
                if src_owner and dst_owner and src_owner != dst_owner and amount > 0:
                    transfers.append(Transfer(sig, ix, src_owner, dst_owner, amount, asset, block_time))
    return ParsedTx(sig=sig, slot=tx.get("slot"), block_time=block_time, err=err,
                    is_swap=bool(swap_prog), swap_program=swap_prog, transfers=transfers)
