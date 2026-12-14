"""Render the one-page cards (report/card_track*.md) to PDF with headless Chrome.

Usage: python report/make_cards.py   -> report/PACA Track3 one-page card.pdf, report/PACA Track2 one-page card.pdf
"""

import html
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
CARDS = {"card_track3.md": "PACA Track3 one-page card.pdf", "card_track2.md": "PACA Track2 one-page card.pdf"}
CSS = """
@page { size: A4; margin: 14mm 15mm; }
body { font-family: 'Old Standard TT', Georgia, serif; font-size: 9.6pt; line-height: 1.36; color: #23303b; }
h1 { font-family: 'Instrument Serif', Georgia, serif; font-weight: 400; font-size: 21pt; line-height: 1.05; margin: 0 0 3pt; }
h1 + p { font-family: 'JetBrains Mono', monospace; font-size: 7.6pt; color: #6f675c; margin: 0 0 6pt; padding-bottom: 6pt; border-bottom: 0.8pt solid #23303b; }
h2 { font-family: 'JetBrains Mono', monospace; font-weight: 400; font-size: 7.8pt; letter-spacing: 1.2pt; text-transform: uppercase; color: #b23a33; margin: 7pt 0 2pt; }
p { margin: 0 0 3pt; }
ul { margin: 0 0 3pt; padding-left: 12pt; }
li { margin: 0 0 1.6pt; }
code { font-family: 'JetBrains Mono', monospace; font-size: 8pt; }
"""


def inline(text: str) -> str:
    text = html.escape(text)
    text = re.sub(r"\*\*(.+?)\*\*", r"<b>\1</b>", text)
    return re.sub(r"`(.+?)`", r"<code>\1</code>", text)


def to_html(md: str) -> str:
    out, in_list = [], False
    for line in md.splitlines():
        if line.startswith("- "):
            if not in_list:
                out.append("<ul>"); in_list = True
            out.append(f"<li>{inline(line[2:])}</li>"); continue
        if in_list:
            out.append("</ul>"); in_list = False
        if line.startswith("# "):
            out.append(f"<h1>{inline(line[2:])}</h1>")
        elif line.startswith("## "):
            out.append(f"<h2>{inline(line[3:])}</h2>")
        elif line.strip():
            out.append(f"<p>{inline(line)}</p>")
    if in_list:
        out.append("</ul>")
    return f"<!doctype html><html><head><meta charset='utf-8'><style>{CSS}</style></head><body>{''.join(out)}</body></html>"


def main() -> None:
    chrome = shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    with tempfile.TemporaryDirectory() as tmp:
        for src, out in CARDS.items():
            page = Path(tmp) / (src + ".html")
            page.write_text(to_html((HERE / src).read_text(encoding="utf-8")), encoding="utf-8")
            subprocess.run([chrome, "--headless=new", "--disable-gpu", "--no-sandbox", "--no-pdf-header-footer",
                            f"--print-to-pdf={HERE / out}", page.as_uri()], check=True, capture_output=True, timeout=120)
            print(f"wrote {HERE / out}")


if __name__ == "__main__":
    main()
