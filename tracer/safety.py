"""v20.8: an toàn khi gửi kết quả + dọn bản đồ HTML cũ.

1) env_guard: tìm .env* / *.db* / bản sao dự án lạc trong output -> cảnh báo to đầu + cuối lượt và ghi
   output/_CANH_BAO_ENV.txt (KHÔNG từ chối chạy: run_task.bat chạy không người trông sẽ dừng âm thầm).
2) pack_results: nén kết quả theo DANH SÁCH CHO PHÉP (allowlist), quét nội dung từng file (api-key= / key dạng UUID)
   -> bỏ file nghi chứa key. Có .env trong output thì TỪ CHỐI nén cho tới khi xoá. Zip có MANIFEST.txt.
3) archive_old_html: mỗi ví dev giữ html_keep bản HTML mới nhất + bản *_khoi_phuc mới nhất, bản cũ hơn CHUYỂN vào
   output/_archive/<thư mục ví dev>/ (HTML là nguồn khôi phục – tools/restore_maps.py đọc được), xoá chỉ khi
   map.html_archive = false. Không đụng data.json / data_pruned.json / data.json.truoc_khoi_phuc_*.
Không in nội dung .env. v20.9: .env.example được QUÉT nội dung (không in) để phân biệt mẫu sạch / có key;
.env.example mẫu không làm pack từ chối nữa (luôn loại khỏi zip); bản sao dự án lạc ở gốc output bị loại hết."""
from __future__ import annotations

import fnmatch
import re
import shutil
import zipfile
from datetime import datetime
from pathlib import Path

WARN_FILE = "_CANH_BAO_ENV.txt"
ARCHIVE_DIR = "_archive"

# luôn loại (tên file hoặc thư mục ở bất kỳ tầng nào)
DENY_FILES = (".env", ".env.*", "*.env", "*.db", "*.db-*", "*.db.*", "*.sqlite", "*.sqlite3", "*.py", "*.pyc",
              "*.bat", "*.cmd", "*.ps1", "*.sh", "*with-key*", "*.zip", "flag_rules.json")
DENY_DIRS = {".venv", "venv", "vendor", "tests", "tracer", "__pycache__", ".git", ARCHIVE_DIR, "output", "screens"}
# cho phép (đường dẫn tương đối trong output, dùng '/')
ALLOW = ("*.csv", "*/data.json", "*/data_pruned.json", "*/bao_cao*.json", "so_sanh_chon.json", "*.md", "*.txt",
         "holders/*/*.json")
TOP_HTML = ("tong_hop.html", "index.html", "ho_so_dev.html", "so_sanh.html")

# v20.8.1 (L4): UUID chỉ tính là key khi đứng sau 'key' / 'secret' / 'token' (không bắt nhầm URI metadata token
# kiểu example.com/metadata/<uuid>); api-key=… và HELIUS_KEY=… vẫn bắt như cũ
UUID = r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}"
SECRET_RES = (re.compile(r"api[-_]?key\s*[=:]\s*[\"']?(?!X\b|KEY\b|\*{3}|<|\.\.\.|YOUR)([A-Za-z0-9-]{8,})", re.I),
              re.compile(r"(?:key|secret|token)[\"']?\s*[=:]\s*[\"']?(" + UUID + ")", re.I),
              re.compile(r"HELIUS_(?:API_)?KEY\s*=\s*[\"']?(\S{8,})", re.I))
# v20.9 (P0-4): giá trị MẪU trong README / .env.example không phải key (key_cua_ban, your_key, xxx, <…>, rỗng).
# UUID không bao giờ là giá trị mẫu.
PLACEHOLDER_RE = re.compile(r"^(?:<[^>]*>?|x{3,}|\*{3,}|\.{3,}|key_cua_ban\w*|your[\w-]*|dien_key\w*|chua_co\w*|changeme"
                            r"|placeholder|example|none|null)$", re.I)
UUID_RE = re.compile(UUID, re.I)


def _is_placeholder(val: str) -> bool:
    v = (val or "").strip().strip("\"'`,;)")
    if not v:
        return True
    if UUID_RE.search(v):
        return False
    return bool(PLACEHOLDER_RE.match(v))


def has_secret(text: str) -> bool:
    """v20.9: True nếu text có chuỗi giống key THẬT (bỏ qua giá trị mẫu). Không bao giờ in nội dung."""
    for r in SECRET_RES:
        for m in r.finditer(text):
            if not _is_placeholder(m.group(1)):
                return True
    return False


SCAN_MAX_BYTES = 500_000_000  # v20.8.1 (L4): quét theo khúc (không đọc cả file vào bộ nhớ); lớn hơn -> bỏ, lý do "quá lớn"
STAMP_RE = re.compile(r"^\d{8}_\d{4,6}(_khoi_phuc)?\.html$")


def _match(name: str, pats) -> bool:
    return any(fnmatch.fnmatch(name.lower(), p.lower()) for p in pats)


TEMPLATE_ENV_NAMES = {".env.example"}  # v20.9 (P0-1): file MẪU – không từ chối nén nếu nội dung sạch, luôn loại khỏi zip
# v20.9 (P0-2): file/thư mục của bản sao dự án lạc ở GỐC output – pack luôn loại, cảnh báo liệt kê đường dẫn
STRAY_ROOT_FILES = ("trace.py", "run.bat", "run_*.bat", "run.sh", "requirements.txt", "README.md", "AUDIT_*.md",
                    "CHANGELOG*.md", "*.example.json", "*.example.csv", "*.example.txt")
STRAY_ROOT_DIRS = ("tracer", "tools", "tests", ".venv", "venv", "output", "data", "vendor")


def _env_like(name: str) -> bool:
    n = name.lower()
    return n == ".env" or n.startswith(".env") or n.endswith(".env") or "with-key" in n


def _env_scan(out_dir: Path) -> tuple[list[str], list[str]]:
    """(từ_chối, mẫu_sạch). Mẫu .env.example chỉ 'sạch' khi quét nội dung KHÔNG thấy key thật (không in nội dung)."""
    refuse: list[str] = []
    templ: list[str] = []
    if not out_dir.is_dir():
        return refuse, templ
    for p in out_dir.rglob("*"):
        if not p.is_file():
            continue
        rp = p.relative_to(out_dir)
        if any(x in (".venv", "venv") for x in rp.parts[:-1]):
            continue
        if not _env_like(p.name):
            continue
        if p.name.lower() in TEMPLATE_ENV_NAMES and not scan_reason(p):
            templ.append(rp.as_posix())
        else:
            refuse.append(rp.as_posix())
    return sorted(refuse), sorted(templ)


def env_findings(out_dir: Path) -> list[str]:
    """File .env/key THẬT trong output (=> pack từ chối): .env, .env.box, *.env, *with-key*, và .env.example có chuỗi
    giống key. v20.9: .env.example mẫu sạch KHÔNG nằm trong danh sách này (xem env_templates)."""
    return _env_scan(out_dir)[0]


def env_templates(out_dir: Path) -> list[str]:
    """v20.9: .env.example mẫu (không có key) trong output – chỉ nhắc xoá, pack vẫn chạy và luôn loại file này."""
    return _env_scan(out_dir)[1]


def is_stray_root(rel_parts: tuple[str, ...]) -> bool:
    """v20.9 (P0-2): đường dẫn (tương đối output) thuộc bản sao dự án lạc ở gốc output?"""
    if not rel_parts:
        return False
    if len(rel_parts) == 1:
        return _match(rel_parts[0], STRAY_ROOT_FILES)
    return rel_parts[0].lower() in STRAY_ROOT_DIRS


def stray_project_files(out_dir: Path) -> list[str]:
    """Bản sao dự án lạc trong output (trace.py, run.bat, tracer/…) – dấu hiệu từng chạy / giải nén sai chỗ."""
    if not out_dir.is_dir():
        return []
    res = []
    for x in sorted(out_dir.iterdir(), key=lambda q: q.name.lower()):
        if (x.is_dir() and x.name.lower() in STRAY_ROOT_DIRS) or (x.is_file() and _match(x.name, STRAY_ROOT_FILES)):
            res.append(x.name + ("/" if x.is_dir() else ""))
    return res


def env_guard(out_dir: Path, log=print, write_file: bool = True) -> list[str]:
    """Cảnh báo to nếu output có .env THẬT (KHÔNG từ chối chạy). Trả về danh sách file đó. Không in nội dung file."""
    found, templ = _env_scan(out_dir)
    stray = stray_project_files(out_dir)
    wf = out_dir / WARN_FILE
    if found:
        msg = ("!" * 70 + "\n[!!!] CẢNH BÁO BẢO MẬT: thư mục kết quả có file chứa KEY (.env):\n"
               + "\n".join(f"      - output/{x}" for x in found)
               + "\n      XOÁ các file này (key thật chỉ nằm ở thư mục gốc dev-tracer\\.env). Đừng nén/gửi thư mục output"
               "\n      bằng tay – dùng: run.bat --pack-results (tự loại .env, *.db, mã nguồn).\n" + "!" * 70)
        log(msg)
        if write_file:
            try:
                wf.write_text(f"{datetime.now():%Y-%m-%d %H:%M:%S}\n" + msg + "\n", encoding="utf-8")
            except OSError:
                pass
    elif wf.exists():
        try:
            wf.unlink()
        except OSError:
            pass
    if templ:  # v20.9 (P0-1)
        log("[i] output có file mẫu " + ", ".join(f"output/{x}" for x in templ)
            + " (mẫu, không có key – nên xoá; --pack-results tự loại).")
    if stray:  # v20.9 (P0-2): liệt kê đường dẫn + hướng dẫn xoá tay (chương trình KHÔNG tự xoá)
        base = out_dir.resolve()
        log("[!] Thư mục output có bản sao dự án lạc – --pack-results tự bỏ qua. Nên xoá TAY các mục sau"
            " (KHÔNG đụng dev-tracer\\data\\ ở thư mục gốc – đó là bộ nhớ thật):\n"
            + "\n".join(f"      - {base / x.rstrip('/')}" + (" (thư mục)" if x.endswith("/") else "") for x in stray))
    dbs = db_findings(out_dir)
    if dbs:  # v20.8.1 (L5)
        log("[!] Thư mục output có file bộ nhớ *.db (" + ", ".join(dbs[:5]) + (" …" if len(dbs) > 5 else "")
            + ") – đừng gửi kèm (lớn, chứa lịch sử ví). Bộ nhớ thật nằm ở dev-tracer\\data\\; --pack-results tự loại *.db.")
    return found


def db_findings(out_dir: Path) -> list[str]:
    """v20.8.1 (L5): file *.db / *.sqlite* trong output (bỏ .venv)."""
    out: list[str] = []
    if not out_dir.is_dir():
        return out
    for p in out_dir.rglob("*"):
        if p.is_file() and _match(p.name, ("*.db", "*.db-*", "*.sqlite", "*.sqlite3")):
            rp = p.relative_to(out_dir)
            if not any(x in (".venv", "venv") for x in rp.parts[:-1]):
                out.append(rp.as_posix())
    return sorted(out)


def scan_reason(p: Path, max_bytes: int = SCAN_MAX_BYTES) -> str:
    """'' nếu an toàn; ngược lại lý do bỏ file: 'có chuỗi giống key' / 'quá lớn để quét (N MB)' / 'không đọc được'.
    v20.8.1 (L4): đọc theo khúc 4 MB (chồng 256 byte giữa 2 khúc) -> file data.json lớn vẫn quét được."""
    try:
        size = p.stat().st_size
        if size > max_bytes:
            return f"quá lớn để quét ({size / 1e6:.0f} MB)"
        tail = ""
        with p.open("r", encoding="utf-8", errors="ignore") as f:
            while True:
                chunk = f.read(4_000_000)
                if not chunk:
                    return ""
                t = tail + chunk
                if has_secret(t):
                    return "có chuỗi giống key"
                tail = t[-256:]
    except OSError:
        return "không đọc được"


def scan_secret(p: Path, max_bytes: int = SCAN_MAX_BYTES) -> bool:
    """True nếu file KHÔNG được đưa vào zip (giống key / quá lớn / không đọc được)."""
    return bool(scan_reason(p, max_bytes))


def _latest_html(d: Path) -> list[Path]:
    hs = sorted([p for p in d.glob("*.html") if STAMP_RE.match(p.name) and not p.name.endswith("_khoi_phuc.html")],
                key=lambda p: p.name)
    return hs[-1:]


def pack_candidates(out_dir: Path, logs_dir: Path | None = None, n_logs: int = 3) -> list[tuple[Path, str]]:
    """[(file, tên trong zip)] theo allowlist (chưa quét nội dung)."""
    res: list[tuple[Path, str]] = []
    for p in sorted(out_dir.rglob("*")):
        if not p.is_file():
            continue
        relp = p.relative_to(out_dir)
        if any(x.lower() in DENY_DIRS for x in relp.parts[:-1]) or _match(p.name, DENY_FILES):
            continue
        if is_stray_root(relp.parts):  # v20.9 (P0-2): requirements.txt, README.md… của bản sao lạc
            continue
        rel = relp.as_posix()
        if p.name.lower().startswith(".env") or p.name == WARN_FILE:
            continue
        if len(relp.parts) == 1 and p.name in TOP_HTML:
            res.append((p, "output/" + rel))
        elif _match(rel, ALLOW) or (len(relp.parts) == 1 and _match(p.name, ("*.csv", "*.json", "*.md", "*.txt"))):
            if len(relp.parts) == 1 and p.suffix.lower() == ".json" and p.name not in ("so_sanh_chon.json",):
                continue  # json gốc (dev_wallets.json…) không cần
            res.append((p, "output/" + rel))
    for d in sorted(x for x in out_dir.iterdir() if x.is_dir() and x.name.lower() not in DENY_DIRS
                    and x.name.lower() not in STRAY_ROOT_DIRS) if out_dir.is_dir() else []:
        for h in _latest_html(d):
            res.append((h, "output/" + h.relative_to(out_dir).as_posix()))
    if logs_dir and logs_dir.is_dir():
        for lg in sorted(logs_dir.glob("*.log"), key=lambda p: p.stat().st_mtime)[-n_logs:]:
            res.append((lg, "logs/" + lg.name))
    seen, out = set(), []
    for p, a in res:
        if a not in seen:
            seen.add(a)
            out.append((p, a))
    return out


def _rule_reason(rel_parts: tuple[str, ...], name: str) -> str:
    """v20.9.1 (P1-3): lý do một file trong output KHÔNG được đưa vào zip (để MANIFEST ghi đủ)."""
    low = name.lower()
    if low.startswith(".env") or _match(name, (".env", ".env.*", "*.env")):
        return "bỏ (file .env)"
    if name == WARN_FILE:
        return "bỏ (file cảnh báo .env tự tạo)"
    if name == "flag_rules.json":
        return "bỏ (file luật lạc – file đang dùng nằm ở thư mục gốc dev-tracer)"
    if _match(name, ("*with-key*",)):
        return "bỏ (gói có key)"
    if _match(name, ("*.zip",)):
        return "bỏ (file nén)"
    if _match(name, ("*.db", "*.db-*", "*.db.*", "*.sqlite", "*.sqlite3")):
        return "bỏ (bộ nhớ *.db)"
    if _match(name, ("*.py", "*.pyc", "*.bat", "*.cmd", "*.ps1", "*.sh")):
        return "bỏ (mã nguồn / script)"
    if low.endswith(".html"):
        return "bỏ (bản đồ HTML cũ – chỉ lấy bản mới nhất mỗi ví dev)"
    if len(rel_parts) == 1 and low.endswith(".json"):
        return "bỏ (json gốc – không cần)"
    return "bỏ (không thuộc danh sách cho phép)"


def rule_skipped(out_dir: Path, included: set[str], logs_dir: Path | None = None) -> list[tuple[str, str]]:
    """v20.9.1 (P1-3): MỌI file/thư mục bị bỏ theo luật (mẫu tên, thư mục cấm, ngoài allowlist, HTML cũ, log cũ) –
    [(đường dẫn trong zip, lý do)]. Thư mục cấm (vd _archive/) ghi 1 dòng kèm số file. Không gồm bản sao dự án lạc /
    mẫu .env (đã ghi riêng). Chỉ đọc TÊN file, không đọc nội dung."""
    out: list[tuple[str, str]] = []
    if out_dir.is_dir():
        dirs: dict[str, int] = {}
        for p in sorted(out_dir.rglob("*")):
            if not p.is_file():
                continue
            relp = p.relative_to(out_dir)
            arc = "output/" + relp.as_posix()
            if arc in included or is_stray_root(relp.parts):
                continue
            if relp.parts and relp.parts[0].lower() in STRAY_ROOT_DIRS:
                continue
            if len(relp.parts) == 1 and (p.name.lower().startswith(".env")) and p.name in TEMPLATE_ENV_NAMES:
                continue  # mẫu .env – đã ghi ở mục riêng
            bad = next((i for i, x in enumerate(relp.parts[:-1]) if x.lower() in DENY_DIRS), None)
            if bad is not None:
                k = "/".join(relp.parts[: bad + 1]) + "/"
                dirs[k] = dirs.get(k, 0) + 1
                continue
            out.append((arc, _rule_reason(relp.parts, p.name)))
        for k, n in sorted(dirs.items()):
            nm = k.rstrip("/").split("/")[-1].lower()
            why = ("bỏ (lưu trữ HTML cũ)" if nm == ARCHIVE_DIR else "bỏ (thư mục không gửi)") + f", {n} file"
            out.append(("output/" + k, why))
    if logs_dir and logs_dir.is_dir():
        for lg in sorted(logs_dir.iterdir(), key=lambda q: q.name):
            if lg.is_file() and "logs/" + lg.name not in included:
                out.append(("logs/" + lg.name, "bỏ (log cũ – chỉ lấy 3 log mới nhất)" if lg.suffix == ".log"
                            else "bỏ (không phải file log)"))
    return out


def pack_results(out_dir: Path, dest: Path, logs_dir: Path | None = None, log=print) -> dict:
    """Nén kết quả an toàn. Từ chối nếu output có .env. Trả về {'ok', 'zip', 'files', 'skipped_secret', 'refused'}."""
    found = env_findings(out_dir)
    if found:
        log("[!!!] TỪ CHỐI NÉN: output có file .env/key: " + ", ".join(found) + " – xoá rồi chạy lại --pack-results.")
        return {"ok": False, "refused": found, "zip": None, "files": [], "skipped_secret": []}
    templ = env_templates(out_dir)  # v20.9 (P0-1): mẫu sạch -> không từ chối, luôn loại, ghi MANIFEST
    stray = stray_project_files(out_dir)
    cands = pack_candidates(out_dir, logs_dir)
    keep, skipped, why = [], [], {}
    for p, arc in cands:
        r_ = scan_reason(p)
        if r_:
            skipped.append(arc)
            why[arc] = r_
        else:
            keep.append((p, arc))
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(".tmp")
    total = 0
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
        for p, arc in keep:
            z.write(p, arc)
            total += p.stat().st_size
        man = [f"dev-tracer --pack-results {datetime.now():%Y-%m-%d %H:%M:%S} (giờ máy)",
               f"{len(keep)} file, {total / 1e6:.1f} MB trước nén; luôn loại .env*, *.db*, mã nguồn, .venv, vendor, tests",
               ""] + [arc for _, arc in keep]
        ruled = rule_skipped(out_dir, {a_ for _, a_ in cands}, logs_dir)  # v20.9.1 (P1-3): ghi đủ MỌI file bị bỏ
        if skipped or templ or stray or ruled:
            man += ["", "BỎ (không đưa vào zip):"] + [f"{a_}  – {why[a_]}" for a_ in skipped]
            man += [f"output/{t_}  – bỏ (mẫu .env)" for t_ in templ]
            man += [f"output/{x_}  – bỏ (bản sao dự án lạc)" for x_ in stray]
            man += [f"{a_}  – {w_}" for a_, w_ in ruled]
        z.writestr("MANIFEST.txt", "\n".join(man) + "\n")
    tmp.replace(dest)
    if skipped:
        log("[!] Bỏ " + str(len(skipped)) + " file: " + ", ".join(f"{a_} ({why[a_]})" for a_ in skipped[:10]))
    log(f"📦 Đã nén {len(keep)} file -> {dest} (an toàn để gửi: không .env, không *.db, không mã nguồn)")
    return {"ok": True, "refused": [], "zip": dest, "files": [a for _, a in keep], "skipped_secret": skipped,
            "skipped_why": why, "skipped_template": templ, "skipped_stray": stray, "skipped_rule": ruled}


def archive_old_html(out_dir: Path, keep: int = 3, archive: bool = True, log=print) -> dict:
    """Mỗi thư mục ví dev: giữ `keep` HTML mới nhất (YYYYMMDD_HHMM.html) + bản *_khoi_phuc.html mới nhất; còn lại chuyển
    vào output/_archive/<thư mục>/ (archive=False -> xoá). keep <= 0 -> không làm gì."""
    st = {"moved": 0, "deleted": 0, "kept": 0}
    if keep <= 0 or not out_dir.is_dir():
        return st
    for d in sorted(x for x in out_dir.iterdir() if x.is_dir() and x.name.lower() not in DENY_DIRS):
        hs = sorted((p for p in d.glob("*.html") if STAMP_RE.match(p.name)), key=lambda p: p.name)
        if not hs:
            continue
        normal = [p for p in hs if not p.name.endswith("_khoi_phuc.html")]
        rest = [p for p in hs if p.name.endswith("_khoi_phuc.html")]
        keep_set = set(normal[-keep:]) | set(rest[-1:])
        for p in hs:
            if p in keep_set:
                st["kept"] += 1
                continue
            try:
                if archive:
                    dst = out_dir / ARCHIVE_DIR / d.name / p.name
                    dst.parent.mkdir(parents=True, exist_ok=True)
                    shutil.move(str(p), str(dst))
                    st["moved"] += 1
                else:
                    p.unlink()
                    st["deleted"] += 1
            except OSError as e:
                log(f"[!] không chuyển được {p.name}: {e}")
    if st["moved"] or st["deleted"]:
        log(f"🗄  Bản đồ HTML cũ: giữ {st['kept']} · " + (f"chuyển {st['moved']} vào output/{ARCHIVE_DIR}/" if st["moved"]
                                                        else f"xoá {st['deleted']}") + " (data.json không đổi)")
    return st
