"""Tạo giao dịch jsonParsed giả lập (đúng cấu trúc RPC trả về) cho test."""
SYS = "11111111111111111111111111111111"
TOKEN = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
WSOL = "So11111111111111111111111111111111111111112"
USDC = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
PUMP = "6EF8rrecthR5Dkzon8Nwu78hRvfCKubJ14M5uBEwF6P"

# địa chỉ hợp lệ base58 (giả)
A = "FakehAKpXnB8v1iwoSW1SuHNDHBhUjiQozRVpCP9bf7Z"
B = "Fake5CSniCEFexqmFjLtC4y7XKan1wLoSTSLBbWSVoqY"
C = "FakeroDcFfJZYtgbivik9X1eGjyQdHrM4LdWqaVWsHyY"
D = "FakesesUKAgotc6S4gg4v93SPbbb4E5QXSmkY2DLcb7S"
E = "FakeDr7DR5kRDKu5yDdHBhCJqAZXjtkzxts871APA8jH"
F = "Fake3Y3D5EvX28hf9B9BJ62AqxE852EvSekj1bLkEVN3"
ATA_A = "FakefSMNa8iaL8k8J2h1jEfouEyLiS3hdHbdMEUh4d6i"
ATA_B = "FakewTgxi9sndUXBDJb61jer4gV2UeAD54KjEuEMuxvi"


def sys_transfer(src, dst, lamports):
    return {"program": "system", "programId": SYS, "stackHeight": None,
            "parsed": {"type": "transfer", "info": {"source": src, "destination": dst, "lamports": lamports}}}


def make_tx(sig, instructions, keys=None, inner=None, err=None, token_balances=None, block_time=1700000000):
    keys = keys or []
    return {
        "blockTime": block_time, "slot": 1, "version": 0,
        "meta": {"err": err, "innerInstructions": inner or [], "preTokenBalances": token_balances or [],
                 "postTokenBalances": token_balances or [], "logMessages": []},
        "transaction": {"signatures": [sig], "message": {
            "accountKeys": [{"pubkey": k, "signer": i == 0, "writable": True, "source": "transaction"}
                            for i, k in enumerate(keys)],
            "instructions": instructions}},
    }
