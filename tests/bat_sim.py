"""Mô phỏng tối giản cmd.exe cho run.bat (không có Windows/wine trên máy kiểm thử).
Hỗ trợ đúng tập lệnh run.bat dùng: @echo off, chcp, cd, rem, khối if not exist (...), echo, set, set /p,
if [/i] "a"=="b" goto, goto :label / :eof, exit /b, pause, lệnh chạy python (ghi lại, không thực thi)."""
from __future__ import annotations

import re


def run_bat(text: str, args: list[str], inputs: list[str], max_steps: int = 500):
    lines = text.split("\r\n")
    labels = {ln.strip()[1:].lower(): i for i, ln in enumerate(lines) if ln.strip().startswith(":")}
    env = {}
    out, cmds = [], []
    inputs = list(inputs)
    i, steps, depth = 0, 0, 0

    def expand(s):
        s = s.replace("%~1", args[0].strip('"') if args else "").replace("%*", " ".join(args))
        s = s.replace("%~dp0", "C:\\dev-tracer\\")
        s = re.sub(r'%(\w+):"=%', lambda m: env.get(m.group(1), "").replace('"', ""), s)  # v20: %X:"=% (bỏ dấu ")
        return re.sub(r"%(\w+)%", lambda m: env.get(m.group(1), ""), s)

    def goto(lbl):
        lbl = lbl.lstrip(":").lower()
        if lbl == "eof":
            return len(lines)
        if lbl not in labels:
            raise RuntimeError(f"Không tìm thấy nhãn: {lbl}")
        return labels[lbl] + 1

    while i < len(lines):
        steps += 1
        if steps > max_steps:
            raise RuntimeError("vòng lặp vô hạn?")
        raw = lines[i].strip()
        i += 1
        if depth:  # bỏ qua thân khối "if not exist .venv (" (giả định .venv đã có)
            if raw == ")":
                depth -= 1
            continue
        if not raw or raw.startswith(":") or raw.lower().startswith(("rem", "@echo off", "chcp", "cd /d")):
            continue
        if raw.lower().startswith("if not exist") and raw.endswith("("):
            depth = 1
            continue
        if raw.lower().startswith("if not exist"):
            continue
        if raw.lower() == "echo.":
            out.append("")
            continue
        if raw.lower().startswith("echo "):
            out.append(expand(raw[5:]))
            continue
        m = re.match(r'^set /p "(\w+)=(.*)"$', raw, re.I)
        if m:
            val = inputs.pop(0) if inputs else ""
            out.append(m.group(2) + val)
            env[m.group(1)] = val
            continue
        m = re.match(r'^if defined (\w+) (set ".*")$', raw, re.I)  # v20
        if m:
            if env.get(m.group(1)):
                raw = m.group(2)
            else:
                continue
        m = re.match(r'^set "(\w+)=(.*)"$', raw, re.I)
        if m:
            env[m.group(1)] = expand(m.group(2))
            continue
        m = re.match(r'^set (\w+)=(\S*)$', raw, re.I)  # v20.3: set PYTHONIOENCODING=utf-8
        if m:
            env[m.group(1)] = m.group(2)
            continue
        m = re.match(r'^if (/i )?"(.*?)"=="(.*?)" goto (\S+)$', raw, re.I)  # v20.9: if /i (không phân biệt hoa thường)
        if m:
            a_, b_ = expand(f'"{m.group(2)}"'), f'"{m.group(3)}"'
            if (a_.lower() == b_.lower()) if m.group(1) else (a_ == b_):
                i = goto(m.group(4))
            continue
        if re.match(r"^exit /b\b", raw, re.I):  # v20.9: thoát script (không pause)
            out.append("[exit /b]")
            break
        m = re.match(r"^goto (\S+)$", raw, re.I)
        if m:
            i = goto(m.group(1))
            continue
        if raw.lower() == "pause":
            out.append("Press any key to continue . . .")
            continue
        if raw.lower().startswith(".venv\\scripts\\python"):
            c = re.sub(r"\s+", " ", expand(raw)).strip()
            cmds.append(c)
            out.append(f"[chạy] {c}")
            continue
        raise RuntimeError(f"Lệnh chưa hỗ trợ trong mô phỏng: {raw}")
    return out, cmds
