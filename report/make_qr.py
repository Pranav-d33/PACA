"""QR codes for the slides: the code repository and the dataset (report/qr_*.png)."""

from pathlib import Path

import segno

HERE = Path(__file__).resolve().parent
LINKS = {
    "qr_github.png": "https://github.com/Pranav-d33/PACA",
    "qr_dataset.png": "https://huggingface.co/datasets/luffy19/PACA-1",
}
for name, url in LINKS.items():
    segno.make(url, error="m").save(HERE / name, scale=12, border=2, dark="#23303b", light="#f3ede2")
    print(f"wrote {HERE / name} -> {url}")
