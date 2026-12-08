import json
from pathlib import Path

from tracer.parser import parse_transaction
from helpers import (A, ATA_A, ATA_B, B, PUMP, SYS, TOKEN, USDC, WSOL, make_tx, sys_transfer)

FIX = Path(__file__).parent / "fixtures"


def test_plain_sol_transfer():
    tx = make_tx("sig1", [sys_transfer(A, B, 2_500_000_000)], keys=[A, B, SYS])
    p = parse_transaction(tx)
    assert not p.is_swap and not p.err
    assert len(p.transfers) == 1
    t = p.transfers[0]
    assert (t.src, t.dst, t.asset) == (A, B, "SOL")
    assert abs(t.amount - 2.5) < 1e-9
    assert t.block_time == 1700000000


def test_inner_instruction_transfer_is_found():
    outer = [{"programId": "Fake8bUGh1tz8SmVHiwMVJGMfdgpZgFQwLvDfJmzPg6z", "accounts": [], "data": ""}]
    inner = [{"index": 0, "instructions": [sys_transfer(A, B, 1_000_000_000)]}]
    p = parse_transaction(make_tx("sig2", outer, keys=[A, B], inner=inner))
    assert [(t.src, t.dst, t.amount) for t in p.transfers] == [(A, B, 1.0)]
    assert p.transfers[0].ix == "0.0"


def test_failed_tx_has_no_transfers():
    p = parse_transaction(make_tx("sig3", [sys_transfer(A, B, 10**9)], keys=[A, B], err={"InstructionError": [0, "x"]}))
    assert p.err and p.transfers == []


def test_swap_program_marks_tx_as_swap():
    ins = [sys_transfer(A, B, 10**9), {"programId": PUMP, "accounts": [], "data": ""}]
    p = parse_transaction(make_tx("sig4", ins, keys=[A, B, PUMP]))
    assert p.is_swap and p.swap_program == "pump.fun"


def test_wrap_sol_into_own_wsol_account_is_ignored():
    bal = [{"accountIndex": 1, "mint": WSOL, "owner": A, "uiTokenAmount": {"decimals": 9}}]
    p = parse_transaction(make_tx("sig5", [sys_transfer(A, ATA_A, 10**9)], keys=[A, ATA_A], token_balances=bal))
    assert p.transfers == []


def test_wsol_token_transfer_between_owners_counts_as_sol():
    bal = [{"accountIndex": 1, "mint": WSOL, "owner": A, "uiTokenAmount": {"decimals": 9}},
           {"accountIndex": 2, "mint": WSOL, "owner": B, "uiTokenAmount": {"decimals": 9}}]
    ins = [{"program": "spl-token", "programId": TOKEN, "parsed": {"type": "transferChecked", "info": {
        "source": ATA_A, "destination": ATA_B, "mint": WSOL, "authority": A,
        "tokenAmount": {"amount": "3000000000", "decimals": 9, "uiAmount": 3.0, "uiAmountString": "3"}}}}]
    p = parse_transaction(make_tx("sig6", ins, keys=[A, ATA_A, ATA_B], token_balances=bal))
    assert [(t.src, t.dst, t.amount, t.asset) for t in p.transfers] == [(A, B, 3.0, "SOL")]


def test_usdc_plain_transfer_uses_token_balance_mint_and_decimals():
    bal = [{"accountIndex": 1, "mint": USDC, "owner": A, "uiTokenAmount": {"decimals": 6}},
           {"accountIndex": 2, "mint": USDC, "owner": B, "uiTokenAmount": {"decimals": 6}}]
    ins = [{"program": "spl-token", "programId": TOKEN, "parsed": {"type": "transfer", "info": {
        "source": ATA_A, "destination": ATA_B, "amount": "250000000", "authority": A}}}]
    p = parse_transaction(make_tx("sig7", ins, keys=[A, ATA_A, ATA_B], token_balances=bal))
    assert [(t.src, t.dst, t.amount, t.asset) for t in p.transfers] == [(A, B, 250.0, "USDC")]
    p2 = parse_transaction(make_tx("sig7", ins, keys=[A, ATA_A, ATA_B], token_balances=bal), include_stables=False)
    assert p2.transfers == []


def test_other_tokens_are_ignored():
    bal = [{"accountIndex": 1, "mint": "FakeoVHChEUtVQq2qQMrsCBXTtVjbrXtvbyxrrS4KfU9", "owner": A, "uiTokenAmount": {"decimals": 6}},
           {"accountIndex": 2, "mint": "FakeoVHChEUtVQq2qQMrsCBXTtVjbrXtvbyxrrS4KfU9", "owner": B, "uiTokenAmount": {"decimals": 6}}]
    ins = [{"program": "spl-token", "programId": TOKEN, "parsed": {"type": "transfer", "info": {
        "source": ATA_A, "destination": ATA_B, "amount": "1000", "authority": A}}}]
    assert parse_transaction(make_tx("sig8", ins, keys=[A, ATA_A, ATA_B], token_balances=bal)).transfers == []


def test_create_account_only_counts_for_system_owned():
    mk = lambda owner: {"program": "system", "programId": SYS, "parsed": {"type": "createAccount", "info": {
        "source": A, "newAccount": B, "lamports": 2_000_000_000, "owner": owner, "space": 0}}}
    assert len(parse_transaction(make_tx("s9", [mk(SYS)], keys=[A, B])).transfers) == 1
    assert parse_transaction(make_tx("s10", [mk(TOKEN)], keys=[A, B])).transfers == []


def test_synthetic_pumpfun_transaction_detected_as_swap():
    tx = json.loads((FIX / "synthetic_pumpfun_tx.json").read_text(encoding="utf-8"))
    p = parse_transaction(tx)
    assert p.is_swap
    assert p.swap_program in ("pump.fun", "PumpSwap", "pump.fun fees")
    assert p.sig == tx["transaction"]["signatures"][0]
