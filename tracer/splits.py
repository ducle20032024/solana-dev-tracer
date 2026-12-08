"""Phát hiện "chia tiền": 1 ví gửi cho >= N ví khác nhau trong vòng X phút (mỗi lệnh >= Y SOL)."""
from __future__ import annotations


def find_splits(events, min_wallets: int = 5, window_s: int = 600, min_sol: float = 0.05) -> list[dict]:
    """events: [(time, dst, amount_sol, sig)] – các lệnh chuyển RA của một ví.
    Trả về các cụm (đã gộp cụm chồng lấn): {dsts, sol, start, end, sigs}."""
    ev = sorted((e for e in events if e[0] and e[2] >= min_sol), key=lambda e: e[0])
    clusters: list[dict] = []
    j = 0
    for i in range(len(ev)):
        # cửa sổ trượt [ev[i].time, ev[i].time + window]
        j = max(j, i)
        while j + 1 < len(ev) and ev[j + 1][0] - ev[i][0] <= window_s:
            j += 1
        win = ev[i:j + 1]
        if len({e[1] for e in win}) >= min_wallets:
            start, end = win[0][0], win[-1][0]
            if clusters and start <= clusters[-1]["end"]:
                c = clusters[-1]
                c["end"] = max(c["end"], end)
                c["_ev"].update(win)
            else:
                clusters.append({"start": start, "end": end, "_ev": set(win)})
    out = []
    for c in clusters:
        evs = c.pop("_ev")
        c["dsts"] = sorted({e[1] for e in evs})
        c["sol"] = round(sum(e[2] for e in evs), 6)
        c["sigs"] = sorted({e[3] for e in evs})
        out.append(c)
    return out
