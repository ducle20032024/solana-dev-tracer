"""v20.6.1: khoá bot_summarized theo cả ví gửi (M-R2), ALTER TABLE chịu nâng cấp đồng thời, cửa sổ 14 ngày chỉ áp cho bot."""
import sqlite3

from tracer import alerts as al

from test_v19 import A
from test_v20_3 import C, Z, _split_checker


def _mem():
    c = sqlite3.connect(":memory:")
    c.executescript(al.SCHEMA)
    return c


def _n(chk):
    return sum(1 for r in chk.new if r["signal"] == "split_then_buy")


def _again(conn, chk, days, net=None):
    c2 = al.AlertChecker(conn, None, al.alert_rules({}), net or chk.net, None, chk.seeds, log=lambda *x: None)
    c2.group_of = chk.group_of
    c2.now = chk.now + days * 86400
    c2.group_signals()
    return c2


def _real_cluster(conn, chk, M, t, early=0):
    real = A(7, "R")
    rws = [A(i, "q") for i in range(3)]
    net = {"nodes": {**chk.net["nodes"], **{w: {"seeds": [Z, C]} for w in rws}},
           "splits": chk.net["splits"] + [{"seed": Z, "sender": real, "dsts": rws}]}
    for i, w in enumerate(rws):
        conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, M, f"rs{i}", int(t), 0.9 + i * 0.41, early))
    return real, rws, net


def test_mr2_probe_real_cluster_on_bot_summarized_mint():
    """Probe: bot mua M (đã tóm tắt); cụm THẬT R007 chia cho 3 ví cùng mua M.
    v20.6: 0 cảnh báo; v20.5: 1."""
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    M = "M000" + "m" * 40
    real, rws, net = _real_cluster(conn, chk, M, chk.now + 3600)
    c2 = _again(conn, chk, 0.1, net)
    rows = [r for r in c2.new if r["signal"] == "split_then_buy"]
    assert len(rows) == 1 and rows[0]["mint"] == M
    assert sorted(rows[0]["buyers"]) == sorted(rws)  # ví mua của cụm bot KHÔNG tính vào
    # bot vẫn không phát lại các token khác của nó (M-R1 giữ nguyên)
    for d in (20, 40):
        assert _n(_again(conn, chk, d, net)) == 0


def test_mr2_bot_buyers_still_excluded_from_strong():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 12, bot)
    chk.group_signals()
    M = "M000" + "m" * 40
    real, rws, net = _real_cluster(conn, chk, M, chk.now + 3600, early=1)
    c2 = _again(conn, chk, 20, net)  # nhãn bot đã hết hạn
    strong = [r for r in c2.new if r.get("strong") and r["signal"] == "early_buy"]
    assert len(strong) == 1 and strong[0]["note"].startswith("3 ví mạng lưới mua sớm")


def test_mr2_legacy_v20_6_key_without_sender_still_honoured():
    conn = _mem()
    bot = A(31, "K")
    chk = _split_checker(conn, 1, bot)
    M = "M000" + "m" * 40
    conn.execute("INSERT INTO bot_summarized VALUES (?,?,?,?)", (f"split_then_buy|{min(Z, C)}|{M}", bot, M, chk.now))
    for w in chk.net["splits"][0]["dsts"]:
        conn.execute("INSERT INTO bot_summarized VALUES (?,?,?,?)", (f"botbuy|{M}|{w}", bot, M, chk.now))
    chk.group_signals()
    assert _n(chk) == 0


def test_lb_window_not_applied_to_genuine_strong():
    conn = _mem()
    chk = _split_checker(conn, 0, A(5, "x"))
    M = "L000" + "l" * 40
    ws = [A(i, "g") for i in range(3)]
    for i, w in enumerate(ws):  # ví mạng lưới thật mua sớm 20 ngày trước, phát hiện muộn
        conn.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, M, f"g{i}", chk.now - 20 * 86400, 1.0, 1))
    chk.group_signals()
    assert any(r.get("strong") and r["mint"] == M for r in chk.new)
    # cùng tình huống nhưng là ví từng bị gắn nhãn bot -> cửa sổ vẫn chặn
    conn2 = _mem()
    chk2 = _split_checker(conn2, 0, A(5, "x"))
    for i, w in enumerate(ws):
        conn2.execute("INSERT INTO alert_buys VALUES (?,?,?,?,?,?)", (w, M, f"g{i}", chk2.now - 20 * 86400, 1.0, 1))
        conn2.execute("INSERT INTO bot_wallets VALUES (?,?,?,?,?)", (w, "buyer", A(31, "K"), 0, chk2.now - 30 * 86400))
    chk2.group_signals()
    assert not any(r.get("strong") and r["mint"] == M for r in chk2.new)


def test_la_alter_table_duplicate_column_tolerated(tmp_path, monkeypatch):
    from tracer import cache as cm
    db = tmp_path / "old.db"
    c = sqlite3.connect(db)
    c.execute("CREATE TABLE sig_hints (sig TEXT PRIMARY KEY, block_time INTEGER, is_swap INTEGER, legs TEXT)")
    c.commit()
    c.close()
    real_open = cm.open_db

    def racing_open(path, **kw):  # tiến trình khác thêm cột ngay sau khi ta đọc PRAGMA
        conn = real_open(path, **kw)

        class W:
            def __init__(self, c_):
                self._c, self._raced = c_, False

            def execute(self, q, *a):
                if q.startswith("ALTER TABLE sig_hints") and not self._raced:
                    self._raced = True
                    o = sqlite3.connect(path)
                    o.execute(q)
                    o.commit()
                    o.close()
                return self._c.execute(q, *a)

            def __getattr__(self, n):
                return getattr(self._c, n)
        return W(conn)
    monkeypatch.setattr(cm, "open_db", racing_open)
    ch = cm.Cache(db)
    assert "pump" in {r[1] for r in ch.conn.execute("PRAGMA table_info(sig_hints)")}
    ch.close()


def test_version_20_6_1():
    import tracer
    assert tuple(int(x) for x in tracer.__version__.split(".")) >= (20, 6)  # v20.7+: không kém hơn
