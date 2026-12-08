"""v20.9.3: --grok-explain (tuỳ chọn, MẶC ĐỊNH TẮT). Mọi HTTP đều giả (mock): test không dùng mạng và không dùng khóa thật."""
import json

import pytest

import trace as T
from tracer import grok_explain as ge

KEY = "xai-TESTKEY_NOT_REAL_0123456789abcdef"
SECRET_LABEL = "NHAN_RIENG_TU_KHONG_DUOC_GUI"
SECRET_PATH = "/home/nguoi_dung/rieng_tu/labels.json"


class FakeResp:
    def __init__(self, status=200, payload=None):
        self.status_code = status
        self._p = payload

    def json(self):
        if self._p is None:
            raise ValueError("no json")
        return self._p


class FakeSession:
    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = []

    def post(self, url, **kw):
        self.calls.append((url, kw))
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r


def ok(text="Giải thích thử"):
    return FakeResp(200, {"choices": [{"message": {"content": text}}]})


def make_payload(n_nodes=4, n_edges=3):
    nodes = [{"id": f"FakeNode{i:03d}", "label": f"{SECRET_LABEL}_{i}", "note": SECRET_LABEL,
              "source": SECRET_PATH, "type": "seed" if i == 0 else ("cex" if i == 1 else "wallet"),
              "exchange": SECRET_LABEL if i == 1 else "", "depth": i, "vol_in": float(i + 1), "vol_out": float(i),
              "paths": [[SECRET_LABEL]], "splits": [{"n": 3, "sol": 2.0, "dsts": [SECRET_LABEL]}] if i == 2 else [],
              "flag": {"level": "red", "reason": SECRET_LABEL, "date": "2026-01-01"} if i == 2 else None}
             for i in range(n_nodes)]
    edges = [{"id": f"e{i}", "from": f"FakeNode{i:03d}", "to": f"FakeNode{(i + 1) % n_nodes:03d}", "sol_eq": float(i + 1),
              "sol": float(i + 1), "count": i + 1, "first_time": 1700000000 + i, "last_time": 1700001000 + i,
              "txs": [{"sig": SECRET_LABEL}]} for i in range(n_edges)]
    return {"meta": {"seed_info": {"label": SECRET_LABEL, "dir": SECRET_PATH}, "params": {"out": SECRET_PATH},
                     "errors": [f"https://rpc.example/?api-key={SECRET_LABEL}"], "n_shared": 1},
            "seeds": [{"address": "FakeNode000", "label": SECRET_LABEL}], "nodes": nodes, "edges": edges}


def run(payload=None, lang="vi", session=None, env_file=None):
    out = []
    s = session or FakeSession(ok())
    text = ge.explain_payload(payload or make_payload(), lang, env_file, s, printer=out.append)
    return text, s, "\n".join(out)


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("XAI_MODEL", raising=False)


def test_flag_is_off_by_default_and_lang_default_vi():
    a = T.parse_args([])
    assert a.grok_explain is False and a.grok_lang == "vi"
    b = T.parse_args(["--grok-explain", "--grok-lang", "en"])
    assert b.grok_explain is True and b.grok_lang == "en"
    with pytest.raises(SystemExit):
        T.parse_args(["--grok-lang", "fr"])


def test_off_means_no_call_at_all(tmp_path, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("không được gọi Grok khi cờ tắt")
    monkeypatch.setattr(ge, "explain_to_file", boom)
    T._grok_explain(T.parse_args([]), make_payload(), tmp_path / "x.md")
    assert not list(tmp_path.iterdir())


def test_missing_key_skips_without_http(monkeypatch):
    text, s, out = run()
    assert text is None and s.calls == [] and "XAI_API_KEY" in out


def test_summary_has_only_public_fields():
    blob = json.dumps(ge.build_summary(make_payload()), ensure_ascii=False)
    assert SECRET_LABEL not in blob and SECRET_PATH not in blob and "api-key" not in blob
    assert "FakeNode000" in blob and "FakeNode001" in blob
    s = ge.build_summary(make_payload())
    kinds = {w["kind"] for w in s["wallets"]}
    assert kinds == {"seed", "cex", "wallet"}
    assert any(w["flag"] == "red" and w["split_to_wallets"] == 3 for w in s["wallets"])


def test_request_body_never_contains_private_strings_or_key(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    text, s, out = run()
    assert text == "Giải thích thử"
    url, kw = s.calls[0]
    sent = json.dumps(kw["json"], ensure_ascii=False)
    assert SECRET_LABEL not in sent and SECRET_PATH not in sent and KEY not in sent
    assert KEY not in out
    assert kw["headers"]["Authorization"] == f"Bearer {KEY}"


def test_endpoint_timeout_no_redirects_default_model(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    _, s, _ = run()
    url, kw = s.calls[0]
    assert url == "https://api.x.ai/v1/chat/completions"
    assert kw["allow_redirects"] is False and 0 < kw["timeout"] <= 120
    assert kw["json"]["model"] == "grok-4.7" == ge.DEFAULT_MODEL


def test_model_override_by_env(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    monkeypatch.setenv("XAI_MODEL", "grok-custom")
    _, s, _ = run()
    assert s.calls[0][1]["json"]["model"] == "grok-custom"


def test_key_and_model_from_dotenv_file(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"HELIUS_API_KEY=KHONG_LIEN_QUAN\nXAI_API_KEY={KEY}\nXAI_MODEL=grok-from-file\n", encoding="utf-8")
    text, s, out = run(env_file=env)
    assert text and s.calls[0][1]["json"]["model"] == "grok-from-file"
    assert KEY not in out and "KHONG_LIEN_QUAN" not in json.dumps(s.calls[0][1]["json"])


def test_environment_wins_over_dotenv(tmp_path, monkeypatch):
    env = tmp_path / ".env"
    env.write_text("XAI_API_KEY=xai-FROM_FILE_NOT_REAL_000000\n", encoding="utf-8")
    monkeypatch.setenv("XAI_API_KEY", KEY)
    _, s, _ = run(env_file=env)
    assert s.calls[0][1]["headers"]["Authorization"] == f"Bearer {KEY}"


def test_payload_capped_at_12kb(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    big = make_payload(n_nodes=800, n_edges=2000)
    _, s, _ = run(big)
    size = len(json.dumps(s.calls[0][1]["json"], ensure_ascii=False).encode("utf-8"))
    assert size <= 12 * 1024
    sent = json.loads(s.calls[0][1]["json"]["messages"][1]["content"].split("\n\n", 1)[1])
    assert sent["truncated"]["wallets"] > 0 and sent["truncated"]["transfers"] > 0
    assert sent["counts"]["wallets"] == 800 and sent["counts"]["transfers"] == 2000


def test_build_request_does_not_mutate_summary():
    summ = ge.build_summary(make_payload(300, 300))
    before = json.dumps(summ)
    ge.build_request(summ, "en", max_bytes=3000)
    assert json.dumps(summ) == before


def test_notice_is_printed_once_before_sending(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    order = []

    class S(FakeSession):
        def post(self, url, **kw):
            order.append("post")
            return super().post(url, **kw)

    ge.explain_payload(make_payload(), "en", None, S(ok()), printer=lambda m: order.append(m))
    notices = [m for m in order if m != "post" and "PUBLIC" in m]
    assert len(notices) == 1 and "api.x.ai" in notices[0]
    assert order.index(notices[0]) < order.index("post")


@pytest.mark.parametrize("lang,marker", [("en", "plain-English"), ("vi", "bằng tiếng Việt")])
def test_language_option_changes_prompt(monkeypatch, lang, marker):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    _, s, _ = run(lang=lang)
    user = s.calls[0][1]["json"]["messages"][1]["content"]
    assert marker in user
    assert "no investment advice" in s.calls[0][1]["json"]["messages"][0]["content"].lower() or lang == "vi"


@pytest.mark.parametrize("resp", [FakeResp(401, {"error": "x"}), FakeResp(200, {"choices": []}),
                                  FakeResp(200, None), FakeResp(200, {"choices": [{"message": {"content": " "}}]}),
                                  ConnectionError("boom")])
def test_any_error_is_a_graceful_skip(monkeypatch, resp):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    text, s, out = run(session=FakeSession(resp))
    assert text is None and KEY not in out and "skipped" in out


def test_error_text_never_leaks_key(monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    text, _, out = run(session=FakeSession(ConnectionError(f"failed with Bearer {KEY}")))
    assert text is None and KEY not in out and "xai-***" in out


def test_mask_and_redact():
    assert ge.mask_key(KEY) == "xai-***" and ge.mask_key("") == "(none)" and ge.mask_key("abc") == "***"
    assert KEY not in ge.redact(f"x {KEY} y", KEY)
    assert "xai-ABCDEFGHIJKL" not in ge.redact("x xai-ABCDEFGHIJKL y")


def test_only_xai_host_allowed():
    ge.assert_xai_url(ge.XAI_URL)
    for bad in ("http://api.x.ai/v1", "https://api.x.ai.evil.example/v1", "https://example.com"):
        with pytest.raises(ValueError):
            ge.assert_xai_url(bad)


@pytest.mark.parametrize("lang", ["en", "vi"])
def test_explain_to_file_saves_next_to_map(tmp_path, monkeypatch, lang):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    out = tmp_path / f"map.grok-{lang}.md"
    msgs = []
    p = ge.explain_to_file(make_payload(), out, lang, None, FakeSession(ok("Nội dung thử")), msgs.append)
    assert p == out and "Nội dung thử" in out.read_text(encoding="utf-8")
    assert KEY not in out.read_text(encoding="utf-8")


def test_failed_call_leaves_no_file(tmp_path, monkeypatch):
    monkeypatch.setenv("XAI_API_KEY", KEY)
    out = tmp_path / "map.md"
    assert ge.explain_to_file(make_payload(), out, "en", None, FakeSession(ConnectionError("x")), lambda m: None) is None
    assert not out.exists()


def test_trace_hook_swallows_errors(tmp_path, monkeypatch, capsys):
    def boom(*a, **k):
        raise RuntimeError(f"lỗi {KEY}")
    monkeypatch.setattr(ge, "explain_to_file", boom)
    T._grok_explain(T.parse_args(["--grok-explain"]), make_payload(), tmp_path / "x.md")
    assert KEY not in capsys.readouterr().out


def test_version_bumped():
    from tracer import __version__
    assert __version__ == "20.9.3"


def test_hook_is_wired_into_both_map_flows():
    src = (T.ROOT / "trace.py").read_text(encoding="utf-8")
    assert src.count("_grok_explain(a, payload,") == 3   # định nghĩa + bản đồ từng ví dev + bản đồ chung
