"""Tùy chọn --grok-explain (MẶC ĐỊNH TẮT): nhờ Grok (xAI) giải thích bản đồ bằng lời thường.

Optional, OFF by default. Sends ONLY a compact summary of PUBLIC on-chain data (wallet addresses, SOL amounts,
hop depth, counts) to https://api.x.ai/v1/chat/completions. Never sent: label files, node labels/notes, local
paths, run parameters, error text, API keys. The key is read from the environment / .env, never printed.
Any error (no key, network, bad reply) just skips the explanation; the map is already saved."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path
from urllib.parse import urlparse

XAI_URL = "https://api.x.ai/v1/chat/completions"
XAI_HOST = "api.x.ai"
DEFAULT_MODEL = "grok-4.7"
MAX_PAYLOAD_BYTES = 12 * 1024   # whole request body
TIMEOUT_S = 60
LANGS = ("en", "vi")
DEFAULT_LANG = "vi"
NOTICE = {
    "en": "[Grok] --grok-explain: sending a compact summary of PUBLIC on-chain data (wallet addresses, SOL amounts) "
          "to xAI (api.x.ai). No labels, no files, no keys.",
    "vi": "[Grok] --grok-explain: đang gửi bản tóm tắt gọn của dữ liệu on-chain CÔNG KHAI (địa chỉ ví, số SOL) "
          "sang xAI (api.x.ai). Không gửi nhãn, file hay khóa.",
}
SYSTEM = {
    "en": "You explain Solana on-chain fund-flow maps to a non-technical reader. Describe only what the data shows. "
          "Do not accuse anyone, do not predict prices, and give no investment advice.",
    "vi": "Bạn giải thích bản đồ dòng tiền on-chain Solana cho người không rành kỹ thuật. Chỉ mô tả những gì dữ liệu "
          "cho thấy. Không buộc tội ai, không dự đoán giá, không đưa lời khuyên đầu tư.",
}
INSTRUCTION = {
    "en": "Below is a compact summary of a fund-flow map (JSON). 'wallets' and 'transfers' are the largest items only "
          "(see 'truncated'). 'hop' is the number of steps from a developer wallet; 'kind' is seed (the traced "
          "wallet), exchange, stop (known service/hub) or wallet. Write a short plain-English explanation: "
          "(1) where the money seems to come from and go to; (2) the notable wallets or patterns; "
          "(3) the limits of this data (a person can split funds across wallets; the map may be incomplete). "
          "This is research, not proof of wrongdoing and not advice.",
    "vi": "Dưới đây là bản tóm tắt gọn của một bản đồ dòng tiền (JSON). 'wallets' và 'transfers' chỉ gồm các mục lớn "
          "nhất (xem 'truncated'). 'hop' là số bước tính từ ví dev; 'kind' là seed (ví được truy vết), exchange, "
          "stop (dịch vụ/hub đã biết) hoặc wallet. Hãy viết lời giải thích ngắn bằng tiếng Việt dễ hiểu: "
          "(1) tiền có vẻ đến từ đâu và đi đâu; (2) các ví hoặc dấu hiệu đáng chú ý; "
          "(3) hạn chế của dữ liệu (một người có thể chia tiền ra nhiều ví; bản đồ có thể chưa đầy đủ). "
          "Đây là nghiên cứu, không phải bằng chứng sai phạm và không phải lời khuyên.",
}


def mask_key(key: str) -> str:
    """Che khóa khi cần nhắc tới: không bao giờ trả về quá 'xai-***'."""
    key = (key or "").strip()
    if not key:
        return "(none)"
    return "xai-***" if key.startswith("xai-") else "***"


def redact(text, key: str = "") -> str:
    """Xóa khóa (nếu có) và mọi chuỗi giống khóa xAI khỏi một đoạn lỗi trước khi in."""
    s = str(text)
    if key:
        s = s.replace(key, mask_key(key))
    return re.sub(r"xai-[A-Za-z0-9_\-]{8,}", "xai-***", s)


def _dotenv_value(name: str, env_file: Path) -> str:
    """Đọc ĐÚNG một biến từ .env (không nạp, không in phần còn lại)."""
    try:
        for line in env_file.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            if k.strip() == name:
                return v.strip().strip("\"'")
    except OSError:
        pass
    return ""


def load_api_key(env_file: Path | None = None) -> str:
    key = os.environ.get("XAI_API_KEY", "").strip()
    if not key and env_file is not None:
        key = _dotenv_value("XAI_API_KEY", env_file)
    return key


def load_model(env_file: Path | None = None) -> str:
    m = os.environ.get("XAI_MODEL", "").strip()
    if not m and env_file is not None:
        m = _dotenv_value("XAI_MODEL", env_file)
    return m or DEFAULT_MODEL


def build_summary(payload: dict, top_wallets: int = 25, top_transfers: int = 30) -> dict:
    """Bản tóm tắt CÔNG KHAI của bản đồ. Chỉ lấy trường số/địa chỉ; bỏ nhãn, ghi chú, đường dẫn, tham số, lỗi."""
    nodes = payload.get("nodes") or []
    edges = payload.get("edges") or []
    meta = payload.get("meta") or {}
    seeds = [s.get("address") for s in (payload.get("seeds") or []) if s.get("address")]
    ranked = sorted(nodes, key=lambda n: -((n.get("vol_in") or 0) + (n.get("vol_out") or 0)))
    wallets = []
    for n in ranked[:top_wallets]:
        fl = n.get("flag") or {}
        wallets.append({
            "address": n.get("id"),
            "kind": n.get("type") if n.get("type") in ("seed", "cex", "stop") else "wallet",
            "hop": n.get("depth", 0),
            "sol_in": round(float(n.get("vol_in") or 0), 3),
            "sol_out": round(float(n.get("vol_out") or 0), 3),
            "split_to_wallets": sum(int(c.get("n", 0)) for c in (n.get("splits") or [])),
            "flag": fl.get("level") if fl else None,   # red / orange / yellow; lý do cờ (chữ tự do) không gửi
        })
    top_edges = sorted(edges, key=lambda e: -(e.get("sol_eq") or 0))
    transfers = [{"from": e.get("from"), "to": e.get("to"), "sol": round(float(e.get("sol_eq") or 0), 3),
                  "transfers": e.get("count"), "first": e.get("first_time"), "last": e.get("last_time")}
                 for e in top_edges[:top_transfers]]
    return {
        "counts": {"wallets": len(nodes), "transfers": len(edges), "exchange_wallets": sum(
            1 for n in nodes if n.get("type") == "cex"), "shared_wallets": meta.get("n_shared", 0)},
        "traced_wallets": seeds,
        "wallets": wallets,
        "transfers": transfers,
        "truncated": {"wallets": max(0, len(nodes) - len(wallets)), "transfers": max(0, len(edges) - len(transfers))},
    }


def build_request(summary: dict, lang: str = DEFAULT_LANG, model: str = DEFAULT_MODEL,
                  max_bytes: int = MAX_PAYLOAD_BYTES) -> dict:
    """Thân request, đảm bảo tổng kích thước JSON <= max_bytes bằng cách bỏ dần mục nhỏ nhất."""
    lang = lang if lang in LANGS else DEFAULT_LANG
    summary = json.loads(json.dumps(summary))   # bản sao: không sửa bản gốc

    def body():
        return {"model": model, "temperature": 0.2, "stream": False, "messages": [
            {"role": "system", "content": SYSTEM[lang]},
            {"role": "user", "content": INSTRUCTION[lang] + "\n\n" + json.dumps(summary, ensure_ascii=False)}]}

    def size():
        return len(json.dumps(body(), ensure_ascii=False).encode("utf-8"))

    while size() > max_bytes:
        w, t = summary.get("wallets") or [], summary.get("transfers") or []
        if not w and not t:
            summary["traced_wallets"] = (summary.get("traced_wallets") or [])[:3]
            break
        if len(t) >= len(w):
            t.pop()
            summary["truncated"]["transfers"] += 1
        else:
            w.pop()
            summary["truncated"]["wallets"] += 1
    return body()


def assert_xai_url(url: str) -> None:
    p = urlparse(url)
    if p.scheme != "https" or (p.hostname or "").lower() != XAI_HOST:
        raise ValueError("only https://api.x.ai is allowed")


def explain_payload(payload: dict, lang: str = DEFAULT_LANG, env_file: Path | None = None, session=None,
                    printer=print):
    """Trả về văn bản giải thích hoặc None (bỏ qua êm khi có lỗi). Không bao giờ ném lỗi, không in khóa."""
    lang = lang if lang in LANGS else DEFAULT_LANG
    key = load_api_key(env_file)
    if not key:
        printer("[Grok] --grok-explain: thiếu XAI_API_KEY (trong .env hoặc biến môi trường) - bỏ qua. / "
                "XAI_API_KEY missing - skipped.")
        return None
    try:
        body = build_request(build_summary(payload), lang, load_model(env_file))
        printer(NOTICE[lang])
        assert_xai_url(XAI_URL)
        if session is None:
            import requests
            session = requests.Session()
        resp = session.post(XAI_URL, json=body, timeout=TIMEOUT_S, allow_redirects=False,
                            headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
        if getattr(resp, "status_code", 200) != 200:
            raise RuntimeError(f"HTTP {getattr(resp, 'status_code', '?')}")
        text = (resp.json()["choices"][0]["message"]["content"] or "").strip()
        if not text:
            raise RuntimeError("empty reply")
        return text
    except Exception as e:  # noqa: BLE001 - phần phụ: lỗi gì cũng chỉ bỏ qua
        printer(f"[Grok] bỏ qua giải thích / skipped: {type(e).__name__}: {redact(e, key)[:200]}")
        return None


def explain_to_file(payload: dict, out_path: Path, lang: str = DEFAULT_LANG, env_file: Path | None = None,
                    session=None, printer=print):
    """Gọi Grok rồi lưu văn bản cạnh bản đồ. Trả về đường dẫn hoặc None."""
    text = explain_payload(payload, lang, env_file, session, printer)
    if not text:
        return None
    head = {"en": "# Plain-language explanation (Grok)\n\n> Research only, not advice and not proof of "
                  "wrongdoing. Generated from a compact public on-chain summary.\n\n",
            "vi": "# Giải thích bằng lời thường (Grok)\n\n> Chỉ để nghiên cứu, không phải lời khuyên hay bằng chứng "
                  "sai phạm. Tạo từ bản tóm tắt dữ liệu on-chain công khai.\n\n"}[lang if lang in LANGS else DEFAULT_LANG]
    try:
        out_path.write_text(head + text + "\n", encoding="utf-8")
    except OSError as e:
        printer(f"[Grok] không ghi được file: {type(e).__name__}")
        return None
    printer(f"    Giải thích Grok: {out_path}")
    return out_path
