"""Build docs/sample-map.en.png: the real screenshot docs/sample-map.png plus an English reading guide.

The map page (docs/sample-map.html) has a Vietnamese interface only. This script does NOT change the
screenshot and does NOT draw an English interface. It places the unchanged screenshot on top and adds a
hand-written English glossary BELOW it. The glossary is documentation: it is not program output and not
output of Grok or any other AI. All addresses in the screenshot are synthetic.

    pip install pillow
    python tools/make_sample_map_en.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

try:
    from PIL import Image, ImageDraw, ImageFont
    from PIL.Image import open as open_image
except ImportError:  # pragma: no cover
    sys.exit("Needs Pillow:  pip install pillow")

SRC = ROOT / "docs" / "sample-map.png"
OUT = ROOT / "docs" / "sample-map.en.png"

# (colour swatch, Vietnamese text as shown in the app, English meaning)
LEGEND = [
    ((255, 77, 109), "Ví dev (gốc)", "Developer wallet (the starting point)"),
    ((252, 196, 25), "Ví sàn CEX (dừng)", "Exchange (CEX) wallet - tracing stops here"),
    ((77, 171, 247), "Tầng 1 / 2 / 3 / 4+", "Intermediate wallet at hop depth 1 / 2 / 3 / 4+"),
    ((255, 255, 255), "Viền trắng ★", "White ring: wallet linked to 2 or more dev wallets"),
    ((255, 146, 43), "Viền cam nét đứt ✂ CHIA TIỀN", "Dashed orange ring: SPLIT, 5+ wallets funded within 10 minutes"),
    ((255, 77, 109), "Viền đỏ / cam / vàng", "Red / orange / yellow outline: flagged wallet"),
    ((139, 148, 158), "9.00 SOL (trên cạnh)", "Number on an arrow: SOL moved between the two wallets"),
]
LABELS = [
    ("Bản đồ ví dev", "Dev wallet map"),
    ("Thu gọn / Vừa khung", "Collapse side panels / Fit to view"),
    ("Số SOL trên cạnh", "Show SOL amounts on edges"),
    ("Ví có cờ (2)", "Flagged wallets (2)"),
    ("ghim tay", "pinned by hand"),
    ("Tổng quan", "Overview"),
    ("Độ sâu & lý do dừng", "Depth and why each branch stopped"),
    ("NẠP SÀN (nghi)", "Suspected deposit to an exchange"),
    ("Chú thích", "Legend"),
    ("Ví sàn gặp được theo từng ví dev", "Exchange wallets reached from each dev wallet"),
]
TITLE = "English reading guide (added outside the app)"
NOTE = ("The screenshot above is the real, unchanged map page, whose interface is Vietnamese. This glossary is "
        "hand-written documentation. It is not program output and not output of Grok or any other AI. "
        "Every address is synthetic.")
FONTS = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "C:/Windows/Fonts/segoeui.ttf",
         "C:/Windows/Fonts/arial.ttf", "/System/Library/Fonts/Helvetica.ttc"]


def font(size):
    for p in FONTS:
        if Path(p).exists():
            return ImageFont.truetype(p, size)
    return ImageFont.load_default()


def wrap(text, f, width):
    out, line = [], ""
    for w in text.split():
        t = (line + " " + w).strip()
        if f.getlength(t) <= width or not line:
            line = t
        else:
            out.append(line)
            line = w
    return out + ([line] if line else [])


def main() -> Path:
    shot = open_image(SRC).convert("RGB")
    W, pad, lh = shot.width, 26, 22
    f_t, f_r, f_h, f_n = font(21), font(15), font(16), font(14)
    col_w = (W - pad * 3) // 2
    sw = 22  # swatch width incl. gap
    leg = [(c, wrap(vi, f_r, col_w * 0.38 - sw), wrap(en, f_r, col_w * 0.62 - 12)) for c, vi, en in LEGEND]
    lab = [(wrap(vi, f_r, col_w * 0.42), wrap(en, f_r, col_w * 0.58 - 12)) for vi, en in LABELS]
    leg_h = [max(len(a), len(b)) * lh + 8 for _, a, b in leg]
    lab_h = [max(len(a), len(b)) * lh + 8 for a, b in lab]
    note = wrap(NOTE, f_n, W - pad * 2)
    body = max(sum(leg_h), sum(lab_h)) + 28
    H = shot.height + pad + 30 + body + len(note) * 20 + pad + 24
    bg = (16, 22, 34)
    im = Image.new("RGB", (W, H), bg)
    im.paste(shot, (0, 0))
    d = ImageDraw.Draw(im)
    y0 = shot.height
    d.rectangle([0, y0, W, y0 + 4], fill=(56, 139, 253))
    d.text((pad, y0 + pad), TITLE, font=f_t, fill=(121, 192, 255))
    top = y0 + pad + 40
    d.text((pad, top), "Map symbols", font=f_h, fill=(139, 148, 158))
    d.text((pad * 2 + col_w, top), "Interface labels (Vietnamese in the app -> English)", font=f_h, fill=(139, 148, 158))
    y = top + 28
    for (c, vi, en), h in zip(leg, leg_h):
        d.ellipse([pad, y + 3, pad + 14, y + 17], fill=c if c != (255, 255, 255) else bg,
                  outline=(255, 255, 255) if c == (255, 255, 255) else None, width=3)
        for k, t in enumerate(vi):
            d.text((pad + sw, y + k * lh), t, font=f_r, fill=(255, 211, 105))
        for k, t in enumerate(en):
            d.text((pad + sw + col_w * 0.38 - sw + 12, y + k * lh), t, font=f_r, fill=(230, 237, 243))
        y += h
    x2 = pad * 2 + col_w
    y = top + 28
    for (vi, en), h in zip(lab, lab_h):
        for k, t in enumerate(vi):
            d.text((x2, y + k * lh), t, font=f_r, fill=(255, 211, 105))
        for k, t in enumerate(en):
            d.text((x2 + col_w * 0.42 + 12, y + k * lh), t, font=f_r, fill=(230, 237, 243))
        y += h
    ny = top + 28 + body - 28 + 10
    d.rectangle([pad - 8, ny - 6, W - pad + 8, ny + len(note) * 20 + 8], outline=(56, 139, 253), width=1)
    for k, t in enumerate(note):
        d.text((pad, ny + k * 20), t, font=f_n, fill=(160, 190, 230))
    im.save(OUT, optimize=True)
    print("wrote", OUT, im.size)
    return OUT


if __name__ == "__main__":
    main()
