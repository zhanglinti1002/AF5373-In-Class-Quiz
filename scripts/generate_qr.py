"""Generate QR code PNGs for the In-Class Quiz app.

Usage:
    python scripts/generate_qr.py --base-url https://your-app.streamlit.app --lecture 1
    python scripts/generate_qr.py --base-url https://your-app.streamlit.app --lecture 1 --universal-only
    python scripts/generate_qr.py --base-url http://localhost:8501 --lecture 1

Outputs (in qr_codes/):
    QR_Lecture1.png              -> <base-url>/?lecture=1
    QR_L01_1_1.png ...           -> <base-url>/?lecture=1&ex=1.1 ...
    qr_index.csv                 -> mapping of ex_id / url / file
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path
from urllib.parse import urlencode, urlparse, urlunparse, parse_qsl

SCRIPT_DIR = Path(__file__).resolve().parent
ROOT = SCRIPT_DIR.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import db


def _join_url(base_url: str, params: dict) -> str:
    base = base_url.strip()
    parsed = urlparse(base)
    q = dict(parse_qsl(parsed.query))
    q.update({k: str(v) for k, v in params.items() if v is not None})
    query = urlencode(q)
    path = parsed.path or "/"
    return urlunparse((parsed.scheme, parsed.netloc, path, parsed.params, query, parsed.fragment))


def _safe_ex_id(ex_id: str) -> str:
    return str(ex_id).replace(".", "_").replace(" ", "_").replace("/", "_")


def make_qr(url: str, path: Path, box_size: int = 12, border: int = 4):
    import qrcode
    qr = qrcode.QRCode(error_correction=qrcode.constants.ERROR_CORRECT_H,
                       box_size=box_size, border=border)
    qr.add_data(url)
    qr.make(fit=True)
    img = qr.make_image(fill_color="black", back_color="white")
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(str(path))
    return path


def generate(base_url: str, lecture="1", universal_only=False, out_dir=None):
    if not base_url or not base_url.strip():
        raise ValueError("--base-url is required (e.g. https://your-app.streamlit.app)")
    out_dir = Path(out_dir or config.QR_DIR)
    out_dir.mkdir(parents=True, exist_ok=True)
    exercises = [e for e in db.load_exercises_json()[0]
                 if str(e.get("lecture", config.DEFAULT_LECTURE)) == str(lecture)]
    lecture_tag = str(lecture).replace(" ", "_")
    universal_url = _join_url(base_url, {"lecture": lecture})
    universal_file = out_dir / f"QR_Lecture{lecture_tag}.png"
    make_qr(universal_url, universal_file)
    rows = [{"lecture": lecture, "ex_id": "", "title": "All exercises (universal QR)",
             "url": universal_url, "file": str(universal_file.name)}]
    print(f"Universal QR: {universal_file} -> {universal_url}")
    if not universal_only:
        for ex in exercises:
            ex_id = str(ex["ex_id"])
            url = _join_url(base_url, {"lecture": lecture, "ex": ex_id})
            fname = out_dir / f"QR_L{lecture_tag}_Ex{_safe_ex_id(ex_id)}.png"
            make_qr(url, fname)
            rows.append({"lecture": lecture, "ex_id": ex_id,
                         "title": ex.get("title", ""), "url": url,
                         "file": str(fname.name)})
            print(f"Exercise {ex_id}: {fname} -> {url}")
    index_file = out_dir / "qr_index.csv"
    # merge with existing index entries for other lectures, if any
    old_rows = []
    if index_file.exists():
        try:
            with open(index_file, "r", encoding="utf-8", newline="") as fh:
                old_rows = [r for r in csv.DictReader(fh)
                            if str(r.get("lecture")) != str(lecture)]
        except Exception:
            old_rows = []
    with open(index_file, "w", encoding="utf-8", newline="") as fh:
        writer = csv.DictWriter(fh, fieldnames=["lecture", "ex_id", "title", "url", "file"])
        writer.writeheader()
        for r in old_rows + rows:
            writer.writerow(r)
    print(f"Index saved: {index_file} ({len(rows)} rows for lecture {lecture})")
    return rows


def main():
    ap = argparse.ArgumentParser(description="Generate QR codes for In-Class Quiz exercises")
    ap.add_argument("--base-url", required=True,
                    help="deployed app base URL, e.g. https://your-app.streamlit.app")
    ap.add_argument("--lecture", default=config.DEFAULT_LECTURE)
    ap.add_argument("--universal-only", action="store_true",
                    help="only generate the universal lecture QR (all exercises)")
    ap.add_argument("--out-dir", default=None)
    args = ap.parse_args()
    generate(args.base_url, args.lecture, universal_only=args.universal_only,
             out_dir=args.out_dir)


if __name__ == "__main__":
    main()
