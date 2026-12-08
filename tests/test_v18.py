"""v18: chạy tất cả (lựa chọn 5 / --all)."""
import csv
import signal
import sys
from pathlib import Path

import trace as tr

ROOT = Path(__file__).resolve().parents[1]
CA1 = "Fake8A8jYPedUazdQDeNJinLZXopy2ojV48XN5y5kFeX"
CA2 = "FakenPtV5gtg1DQrh5hRhe3snwUFi5URG9NgRXSZpump"


def test_split_cas():
    assert tr.split_cas([f'"{CA1}, {CA2}"']) == [CA1, CA2]
    assert tr.split_cas([CA1, f"{CA2},{CA1}"]) == [CA1, CA2]
    assert tr.split_cas([]) == [] and tr.split_cas("") == []
    a = tr.parse_args(["--holders", f"{CA1} {CA2}"])
    assert a.holders == CA1 and a.holders_list == [CA1, CA2]  # lệnh cũ (1 CA) vẫn như trước


def _run(tmp_path, argv, rcs):
    calls = []

    def fake(cmd):
        calls.append(cmd)
        rc = rcs[len(calls) - 1]
        if rc == "boom":
            raise OSError("không chạy được")
        return rc
    out = tmp_path / "out"
    a = tr.parse_args(["--all", "--out", str(out), "--wallets", str(tmp_path / "w.json"), *argv])
    rc = tr.run_all(a, runner=fake)
    return rc, calls, out


def test_run_all_sequence_and_args(tmp_path, capsys):
    rc, calls, out = _run(tmp_path, ["--holders", f"{CA1},{CA2}", "--hours", "48"], [0, 0, 0, 0])
    assert rc == 0 and len(calls) == 4
    steps = [c[2:] for c in calls]
    # v19: thứ tự 1 (bản đồ, không cảnh báo) -> 3 (từng CA) -> 2 (cảnh báo)
    assert steps[0][:4] == ["--resume", "--total-budget", "45", "--menu-choice"] and steps[0][4] == "1"
    assert steps[1][:6] == ["--holders", CA1, "--hours", "48", "--menu-choice", "3"] and steps[2][1] == CA2
    assert steps[3][:4] == ["--merge-only", "--alerts", "--menu-choice", "2"]
    assert all("--out" in c and str(out) in c and "--open" not in c for c in calls)  # chỉ mở trang chủ ở cuối
    assert calls[0][0] == sys.executable and calls[0][1].endswith("trace.py")
    assert (out / "index.html").exists()
    rows = list(csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))
    assert rows[-1]["lua_chon"] == "5" and rows[-1]["trang_thai"] == "ok" and "holder Fake…kFeX" in rows[-1]["ghi_chu"]
    assert "TÓM TẮT CHẠY TẤT CẢ" in capsys.readouterr().out


def test_run_all_continues_after_fail_and_ctrl_c(tmp_path, capsys):
    rc, calls, out = _run(tmp_path, ["--holders", CA1, CA2], [1, 130, "boom", 2])
    assert rc == 1 and len(calls) == 4  # mọi bước vẫn chạy
    o = capsys.readouterr().out
    assert "lỗi" in o and "bị dừng (Ctrl+C)" in o and "bỏ qua" in o
    row = list(csv.DictReader((out / "run_log.csv").read_text(encoding="utf-8-sig").splitlines()))[-1]
    assert row["trang_thai"] == "xong, 4/4 bước không ok" and row["so_loi"] == "4"


def test_run_all_without_ca_skips_option3(tmp_path):
    rc, calls, _ = _run(tmp_path, ["--offline"], [0, 0])
    assert len(calls) == 2 and all("--offline" in c for c in calls) and not any("--holders" in c for c in calls)


def test_main_dispatches_all(tmp_path, monkeypatch):
    seen = []
    monkeypatch.setattr(tr, "run_all", lambda a: seen.append(a) or 0)
    assert tr.main(["--all", "--holders", CA1]) == 0 and seen[0].holders_list == [CA1]


def test_run_step_parent_survives_ctrl_c_child_does_not_ignore(tmp_path):
    """Tiến trình cha không dừng khi Ctrl+C, nhưng KHÔNG dùng SIG_IGN (bị kế thừa -> tiến trình con không dừng được)."""
    code = "import signal,sys; sys.exit(0 if signal.getsignal(signal.SIGINT) is signal.default_int_handler else 5)"
    before = signal.getsignal(signal.SIGINT)
    assert tr._run_step([sys.executable, "-c", code]) == 0
    assert signal.getsignal(signal.SIGINT) is before


def test_run_scripts_item5():
    b = (ROOT / "run.bat").read_bytes()
    assert b"\n" not in b.replace(b"\r\n", b"")  # CRLF
    assert b'if "%CHON%"=="5" goto everything' in b and b':everything' in b
    assert b'trace.py --all --holders "%CAS%" --hours "%GIO%" --open' in b and b'set "CAS=%CAS:"=%"' in b
    for old in (b'if "%CHON%"=="1" goto all', b'if "%CHON%"=="4" goto home', b'--holders "%CA%" --hours "%GIO%" --menu-choice 3 --open',
                b"trace.py --merge-only --alerts --menu-choice 2 --open"):
        assert old in b  # mục cũ giữ nguyên
    s = (ROOT / "run.sh").read_text(encoding="utf-8")
    assert '5) read -r -p' in s and 'trace.py --all --holders "$cas"' in s and "0|q|Q) exit 0" in s
