"""Import/update students and TAs from CSV.

Students CSV columns: student_id,name,email (email optional)
TA CSV columns:        ta_id,name,email (optional)

Usage:
    python scripts/import_students.py data/students_template.csv
    python scripts/import_students.py data/students.csv --role student
    python scripts/import_students.py data/tas.csv --role ta
"""

from __future__ import annotations

import argparse
import csv
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import db


def import_csv(path, role="student", verbose=True):
    conn = db.get_connection()
    try:
        db.create_schema(conn)
        rows = []
        with open(path, "r", encoding="utf-8-sig", newline="") as fh:
            for r in csv.DictReader(fh):
                sid = (r.get("student_id") or r.get("ta_id") or r.get("id") or "").strip()
                name = (r.get("name") or "").strip()
                email = (r.get("email") or "").strip() or None
                salutation = (r.get("salutation") or r.get("title") or "").strip() or None
                program = (r.get("program") or "").strip().upper() or None
                if sid and name:
                    rows.append({"student_id": sid, "name": name, "email": email,
                                 "salutation": salutation, "program": program})
        if role == "student":
            added, updated = db.upsert_students(conn, rows)
        elif role == "ta":
            added = updated = 0
            for r in rows:
                existing = db.get_user(conn, r["student_id"])
                if existing is None:
                    db.create_user(conn, r["student_id"], r["name"], "ta",
                                   config.DEFAULT_STAFF_PASSWORD, email=r["email"])
                    added += 1
                else:
                    conn.execute("UPDATE users SET name = ?, email = ?, role = 'ta' WHERE user_id = ?",
                                 (r["name"], r["email"], r["student_id"]))
                    updated += 1
            conn.commit()
        else:
            raise ValueError("role must be student or ta")
        if verbose:
            print(f"Imported {len(rows)} rows from {path}: {added} added, {updated} updated (role={role})")
        return added, updated
    finally:
        conn.close()


def main():
    ap = argparse.ArgumentParser(description="Import students or TAs into the quiz database")
    ap.add_argument("csv_path")
    ap.add_argument("--role", choices=["student", "ta"], default="student")
    args = ap.parse_args()
    import_csv(args.csv_path, role=args.role)


if __name__ == "__main__":
    main()
