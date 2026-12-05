"""Print-ready QR tent cards, one per table, into ./qr/.

    uv run python scripts/make_qr.py

Each QR opens the Guest Concierge chat (GUEST_CHAT_URL). The 5-character join
code is printed under it. Codes rotate every time a table is cleaned, so in a
real deployment the tent card would be a small e-ink label or the staff would
read the code from the console; for the demo, re-run this script after cleaning.
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import qrcode  # noqa: E402
from dotenv import load_dotenv  # noqa: E402
from PIL import Image, ImageDraw, ImageFont  # noqa: E402

load_dotenv(ROOT / ".env")

from agents.staff_logic import join_link  # noqa: E402
from core import db as D  # noqa: E402


def font(size: int):
    for path in ("/System/Library/Fonts/Helvetica.ttc", "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"):
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            continue
    return ImageFont.load_default()


def main():
    conn = D.connect()
    D.seed(conn)
    name = D.get_meta(conn, "restaurant", {}).get("name", "Restaurant")
    out = ROOT / "qr"
    out.mkdir(exist_ok=True)
    for t in D.rows(conn, "SELECT * FROM tables ORDER BY CAST(SUBSTR(id, 2) AS INTEGER)"):
        qr = qrcode.QRCode(border=2, box_size=12)
        qr.add_data(join_link(t["join_code"]))
        qr.make(fit=True)
        img = qr.make_image(fill_color="black", back_color="white").convert("RGB")
        w = max(img.width, 520)
        card = Image.new("RGB", (w, img.height + 260), "white")
        card.paste(img, ((w - img.width) // 2, 110))
        d = ImageDraw.Draw(card)
        d.text((w // 2, 30), name, font=font(34), fill="black", anchor="mt")
        d.text((w // 2, 72), f"Table {t['id']}", font=font(26), fill="#444", anchor="mt")
        d.text((w // 2, img.height + 122), "Scan, then send this code:", font=font(22), fill="#444", anchor="mt")
        d.text((w // 2, img.height + 158), t["join_code"], font=font(64), fill="black", anchor="mt")
        card.save(out / f"{t['id']}.png")
        print(f"{t['id']}: code {t['join_code']} -> qr/{t['id']}.png")


if __name__ == "__main__":
    main()
