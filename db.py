"""SQLite / PostgreSQL database helpers for the AF5373 In-Class Quiz app.

- Local / testing: SQLite file `data/quiz.db`
- Cloud (Streamlit Community Cloud + Neon): set DATABASE_URL in the environment,
  `.env.local`, or Streamlit Cloud Secrets.  A small sqlite3-like wrapper translates
  `?` placeholders for PostgreSQL.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

import config

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS users (
    user_id         TEXT PRIMARY KEY,
    name            TEXT NOT NULL,
    role            TEXT NOT NULL,
    password_hash   TEXT,
    email           TEXT,
    salutation      TEXT,
    program         TEXT,
    active          INTEGER NOT NULL DEFAULT 1,
    is_test         INTEGER NOT NULL DEFAULT 0,
    created_at      TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS exercises (
    ex_id                 TEXT PRIMARY KEY,
    lecture               TEXT NOT NULL,
    order_no              INTEGER,
    title                 TEXT,
    qtype                 TEXT NOT NULL,
    question              TEXT,
    items_json            TEXT,
    options_json          TEXT,
    correct_json          TEXT,
    points_participation  INTEGER NOT NULL DEFAULT 1,
    points_correct_bonus  INTEGER NOT NULL DEFAULT 1,
    active                INTEGER NOT NULL DEFAULT 1,
    raise_hand_open       INTEGER NOT NULL DEFAULT 1,
    grading_note          TEXT,
    reference_answer      TEXT
);

CREATE TABLE IF NOT EXISTS responses (
    response_id    INTEGER PRIMARY KEY AUTOINCREMENT,
    ex_id          TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    student_name   TEXT,
    answer_json    TEXT,
    answer_text    TEXT,
    notes          TEXT,
    handwriting    TEXT,
    handwriting_file_id TEXT,
    is_correct     INTEGER,
    base_points    INTEGER NOT NULL DEFAULT 0,
    bonus_points   INTEGER NOT NULL DEFAULT 0,
    total_points   INTEGER NOT NULL DEFAULT 0,
    submitted_at   TEXT NOT NULL,
    is_test        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ex_id, user_id)
);

CREATE TABLE IF NOT EXISTS hand_raises (
    raise_id       INTEGER PRIMARY KEY AUTOINCREMENT,
    ex_id          TEXT NOT NULL,
    user_id        TEXT NOT NULL,
    student_name   TEXT,
    raised_at      TEXT NOT NULL,
    raise_order    INTEGER NOT NULL,
    status         TEXT NOT NULL DEFAULT 'waiting',
    awarded_points INTEGER NOT NULL DEFAULT 0,
    is_test        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (ex_id, user_id)
);

CREATE TABLE IF NOT EXISTS point_events (
    event_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT NOT NULL,
    student_name  TEXT,
    lecture       TEXT,
    ex_id         TEXT,
    points        INTEGER NOT NULL,
    reason        TEXT NOT NULL,
    note          TEXT,
    awarded_by    TEXT,
    raise_id      INTEGER,
    created_at    TEXT NOT NULL,
    is_test       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS issues (
    issue_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id       TEXT,
    student_name  TEXT,
    lecture       TEXT,
    ex_id         TEXT,
    category      TEXT,
    message       TEXT,
    status        TEXT NOT NULL DEFAULT 'pending',
    ta_reply      TEXT,
    resolution    TEXT,
    approved_by   TEXT,
    approved_at   TEXT,
    resolved_by   TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT,
    resolved_at   TEXT,
    is_test       INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS issue_replies (
    reply_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    issue_id      INTEGER NOT NULL,
    sender_role   TEXT NOT NULL,
    sender_id     TEXT,
    sender_name   TEXT,
    message       TEXT NOT NULL,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS response_photos (
    photo_id      INTEGER PRIMARY KEY AUTOINCREMENT,
    ex_id         TEXT NOT NULL,
    user_id       TEXT NOT NULL,
    filename      TEXT,
    mime          TEXT,
    size_bytes    INTEGER,
    data_b64      TEXT NOT NULL,
    drive_file_id TEXT,
    uploaded_at   TEXT NOT NULL,
    is_test       INTEGER NOT NULL DEFAULT 0
);
"""

SCHEMA_SQL_POSTGRES = re.sub(
    r"INTEGER\s+PRIMARY KEY\s+AUTOINCREMENT", "SERIAL PRIMARY KEY", SCHEMA_SQL
)


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


# ---------------------------------------------------------------------------
# Password hashing
# ---------------------------------------------------------------------------
def hash_password(password: str) -> str:
    salt = os.urandom(16).hex()
    dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                             bytes.fromhex(salt), 100_000).hex()
    return f"pbkdf2_sha256${salt}${dk}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt, expected = str(stored).split("$", 2)
        if algo != "pbkdf2_sha256":
            return False
        dk = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"),
                                 bytes.fromhex(salt), 100_000).hex()
        return dk == expected
    except Exception:
        return False


# ---------------------------------------------------------------------------
# SQLite / PostgreSQL connection
# ---------------------------------------------------------------------------
def _get_database_url():
    url = os.environ.get("DATABASE_URL")
    if url:
        return url
    try:
        import streamlit as st
        return st.secrets.get("DATABASE_URL")
    except Exception:
        return None


class PostgresConnection:
    """Thin sqlite3-like wrapper around psycopg2 for our SQL statements."""

    dialect = "postgres"

    def __init__(self, url=None, conn=None, pool=None):
        import psycopg2
        import psycopg2.extras
        self._psycopg2 = psycopg2
        self._pool = pool
        if conn is not None:
            self._conn = conn
        else:
            self._conn = psycopg2.connect(url, cursor_factory=psycopg2.extras.DictCursor)

    def _translate(self, sql):
        s = str(sql)
        if re.search(r"INSERT\s+OR\s+IGNORE\s+INTO", s, flags=re.I):
            s = re.sub(r"INSERT\s+OR\s+IGNORE\s+INTO", "INSERT INTO", s, flags=re.I)
            s = s.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
        s = s.replace("?", "%s")
        return s

    def execute(self, sql, params=None):
        cur = self._conn.cursor()
        if params is None:
            cur.execute(self._translate(sql))
        else:
            cur.execute(self._translate(sql), params)
        return cur

    def executemany(self, sql, seq_of_params):
        cur = self._conn.cursor()
        cur.executemany(self._translate(sql), seq_of_params)
        return cur

    def commit(self):
        self._conn.commit()

    def rollback(self):
        self._conn.rollback()

    def close(self):
        if self._pool is not None:
            try:
                if not self._conn.closed:
                    self._conn.rollback()
            except Exception:
                pass
            try:
                self._pool.putconn(self._conn, close=bool(self._conn.closed))
            except Exception:
                try:
                    if not self._conn.closed:
                        self._conn.close()
                except Exception:
                    pass
        else:
            self._conn.close()


_PG_POOL = None
_PG_POOL_URL = None
_PG_POOL_LOCK = threading.Lock()


def _get_pg_pool(url: str):
    global _PG_POOL, _PG_POOL_URL
    with _PG_POOL_LOCK:
        if _PG_POOL is None or _PG_POOL_URL != url:
            try:
                from psycopg2.pool import ThreadedConnectionPool
                import psycopg2.extras
                _PG_POOL = ThreadedConnectionPool(1, 20, url,
                                                  cursor_factory=psycopg2.extras.DictCursor)
                _PG_POOL_URL = url
            except Exception:
                _PG_POOL = None
        return _PG_POOL


def get_connection(db_path=None):
    if db_path is None:
        url = _get_database_url()
        if url:
            pool = _get_pg_pool(url)
            if pool is not None:
                try:
                    conn = pool.getconn()
                    if getattr(conn, "closed", 0):
                        pool.putconn(conn, close=True)
                        conn = pool.getconn()
                    return PostgresConnection(conn=conn, pool=pool)
                except Exception:
                    pass
            return PostgresConnection(url)
        path = config.DB_PATH
    else:
        path = Path(db_path)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    return conn


def _rowdict(row):
    if row is None:
        return None
    return {k: row[k] for k in row.keys()}


def _rows(rows):
    return [_rowdict(r) for r in rows]


def create_schema(conn, drop=False):
    is_pg = getattr(conn, "dialect", "sqlite") == "postgres"
    if drop:
        for t in ["response_photos", "issue_replies", "issues", "point_events", "hand_raises",
                  "responses", "exercises", "users"]:
            conn.execute(f"DROP TABLE IF EXISTS {t}")
    schema = SCHEMA_SQL_POSTGRES if is_pg else SCHEMA_SQL
    for stmt in schema.split(";"):
        stmt = stmt.strip()
        if stmt:
            conn.execute(stmt)
    # lightweight migrations for existing databases
    try:
        if is_pg:
            conn.execute("ALTER TABLE responses ADD COLUMN IF NOT EXISTS notes TEXT")
            conn.execute("ALTER TABLE responses ADD COLUMN IF NOT EXISTS handwriting TEXT")
            conn.execute("ALTER TABLE responses ADD COLUMN IF NOT EXISTS handwriting_file_id TEXT")
            conn.execute("ALTER TABLE response_photos ADD COLUMN IF NOT EXISTS drive_file_id TEXT")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS salutation TEXT")
            conn.execute("ALTER TABLE users ADD COLUMN IF NOT EXISTS program TEXT")
            conn.execute("ALTER TABLE issues ADD COLUMN IF NOT EXISTS ta_reply TEXT")
            conn.execute("ALTER TABLE issues ADD COLUMN IF NOT EXISTS updated_at TEXT")
            conn.execute("ALTER TABLE issues ADD COLUMN IF NOT EXISTS approved_by TEXT")
            conn.execute("ALTER TABLE issues ADD COLUMN IF NOT EXISTS approved_at TEXT")
            conn.execute("ALTER TABLE exercises ADD COLUMN IF NOT EXISTS reference_answer TEXT")
        else:
            cols = [r[1] for r in conn.execute("PRAGMA table_info(responses)").fetchall()]
            if "notes" not in cols:
                conn.execute("ALTER TABLE responses ADD COLUMN notes TEXT")
            if "handwriting" not in cols:
                conn.execute("ALTER TABLE responses ADD COLUMN handwriting TEXT")
            if "handwriting_file_id" not in cols:
                conn.execute("ALTER TABLE responses ADD COLUMN handwriting_file_id TEXT")
            pcols = [r[1] for r in conn.execute("PRAGMA table_info(response_photos)").fetchall()]
            if pcols and "drive_file_id" not in pcols:
                conn.execute("ALTER TABLE response_photos ADD COLUMN drive_file_id TEXT")
            ucols = [r[1] for r in conn.execute("PRAGMA table_info(users)").fetchall()]
            if "salutation" not in ucols:
                conn.execute("ALTER TABLE users ADD COLUMN salutation TEXT")
            if "program" not in ucols:
                conn.execute("ALTER TABLE users ADD COLUMN program TEXT")
            icols = [r[1] for r in conn.execute("PRAGMA table_info(issues)").fetchall()]
            if "ta_reply" not in icols:
                conn.execute("ALTER TABLE issues ADD COLUMN ta_reply TEXT")
            if "updated_at" not in icols:
                conn.execute("ALTER TABLE issues ADD COLUMN updated_at TEXT")
            if "approved_by" not in icols:
                conn.execute("ALTER TABLE issues ADD COLUMN approved_by TEXT")
            if "approved_at" not in icols:
                conn.execute("ALTER TABLE issues ADD COLUMN approved_at TEXT")
            ecols = [r[1] for r in conn.execute("PRAGMA table_info(exercises)").fetchall()]
            if "reference_answer" not in ecols:
                conn.execute("ALTER TABLE exercises ADD COLUMN reference_answer TEXT")
    except Exception:
        pass
    conn.commit()


# ---------------------------------------------------------------------------
# Users / login
# ---------------------------------------------------------------------------
def get_user(conn, user_id):
    return _rowdict(conn.execute(
        "SELECT * FROM users WHERE user_id = ?", (str(user_id),)).fetchone())


def create_user(conn, user_id, name, role, password=None, email=None,
                is_test=0, active=1, salutation=None, program=None):
    exists = get_user(conn, user_id)
    pw_hash = hash_password(password) if password else None
    if exists:
        return exists
    conn.execute(
        "INSERT INTO users (user_id, name, role, password_hash, email, salutation, program, "
        "active, is_test, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, name, role, pw_hash, email, salutation, program,
         int(active), int(is_test), now_iso()))
    conn.commit()
    return get_user(conn, user_id)


def staff_login(conn, user_id, password):
    row = get_user(conn, user_id)
    if not row:
        return None
    if row["role"] not in ("instructor", "ta") or not int(row["active"]):
        return None
    if verify_password(password, row.get("password_hash") or ""):
        return row
    return None


def student_login(conn, student_id, name):
    row = get_user(conn, student_id)
    if not row:
        return None
    if row["role"] not in ("student", "test_student") or not int(row["active"]):
        return None
    if str(row["name"]).strip().lower() == str(name).strip().lower():
        return row
    return None


def _norm_salutation(val):
    s = str(val or "").strip()
    if not s:
        return None
    low = s.lower().replace(".", "")
    if low in ("mr", "m", "male", "sir"):
        return "Mr."
    if low in ("ms", "mrs", "miss", "f", "female"):
        return "Ms."
    return s


def upsert_students(conn, rows):
    """rows: iterable of dicts with student_id, name, optional email, salutation, program."""
    added, updated = 0, 0
    for r in rows:
        sid = str(r.get("student_id") or r.get("id") or "").strip()
        name = str(r.get("name") or "").strip()
        email = str(r.get("email") or "").strip() or None
        salutation = _norm_salutation(r.get("salutation") or r.get("title"))
        program = str(r.get("program") or "").strip().upper() or None
        if not sid or not name:
            continue
        existing = get_user(conn, sid)
        if existing is None:
            conn.execute(
                "INSERT INTO users (user_id, name, role, password_hash, email, salutation, "
                "program, active, is_test, created_at) "
                "VALUES (?, ?, 'student', NULL, ?, ?, ?, 1, 0, ?)",
                (sid, name, email, salutation, program, now_iso()))
            added += 1
        elif existing["role"] == "student":
            old_sal = existing.get("salutation")
            old_prog = existing.get("program")
            conn.execute(
                "UPDATE users SET name = ?, email = ?, salutation = ?, program = ?, active = 1 "
                "WHERE user_id = ?",
                (name, email, salutation if salutation is not None else old_sal,
                 program if program is not None else old_prog, sid))
            updated += 1
    conn.commit()
    return added, updated


def update_student_profile(conn, user_id, salutation=None, program=None, email=None):
    user = get_user(conn, user_id)
    if not user:
        raise ValueError("User not found")
    new_sal = _norm_salutation(salutation) if salutation is not None else user.get("salutation")
    new_prog = (str(program).strip().upper() or None) if program is not None else user.get("program")
    new_email = (str(email).strip() or None) if email is not None else user.get("email")
    conn.execute(
        "UPDATE users SET salutation = ?, program = ?, email = ? WHERE user_id = ?",
        (new_sal, new_prog, new_email, str(user_id)))
    conn.commit()
    return get_user(conn, user_id)


def list_students(conn, include_test=False):
    sql = ("SELECT user_id, name, email, salutation, program, role, is_test, active FROM users "
           "WHERE role IN ('student', 'test_student')")
    if not include_test:
        sql += " AND is_test = 0"
    sql += " ORDER BY user_id"
    return _rows(conn.execute(sql).fetchall())


# ---------------------------------------------------------------------------
# Exercises
# ---------------------------------------------------------------------------
def load_exercises_json(path=None):
    path = Path(path or config.EXERCISES_JSON)
    data = json.loads(path.read_text(encoding="utf-8"))
    exercises = data["exercises"] if isinstance(data, dict) else data
    lecture_title = data.get("lecture_title", "") if isinstance(data, dict) else ""
    return exercises, lecture_title


def _ex_row_to_dict(row):
    d = _rowdict(row)
    if d is None:
        return None
    for key in ("items", "options", "correct"):
        src = {"items": "items_json", "options": "options_json", "correct": "correct_json"}[key]
        raw = d.pop(src, None)
        try:
            d[key] = json.loads(raw) if raw else ([] if key != "correct" else None)
        except Exception:
            d[key] = [] if key != "correct" else None
    return d


def upsert_exercises(conn, exercises, overwrite=False):
    added, updated = 0, 0
    for ex in exercises:
        ex_id = str(ex["ex_id"])
        exists = conn.execute("SELECT ex_id FROM exercises WHERE ex_id = ?", (ex_id,)).fetchone()
        vals = (
            ex.get("lecture", config.DEFAULT_LECTURE), ex.get("order_no"),
            ex.get("title", ""), ex.get("qtype", "text"), ex.get("question", ""),
            json.dumps(ex.get("items", []), ensure_ascii=False),
            json.dumps(ex.get("options", []), ensure_ascii=False),
            json.dumps(ex.get("correct"), ensure_ascii=False),
            int(ex.get("points_participation", config.PARTICIPATION_POINTS)),
            int(ex.get("points_correct_bonus", config.CORRECT_BONUS)),
            int(ex.get("active", 0)), int(ex.get("raise_hand_open", 1)),
            ex.get("grading_note", ""), ex.get("reference_answer", ""),
        )
        if exists is None:
            conn.execute(
                "INSERT INTO exercises (ex_id, lecture, order_no, title, qtype, question, "
                "items_json, options_json, correct_json, points_participation, "
                "points_correct_bonus, active, raise_hand_open, grading_note, reference_answer) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (ex_id,) + vals)
            added += 1
        elif overwrite:
            conn.execute(
                "UPDATE exercises SET lecture=?, order_no=?, title=?, qtype=?, question=?, "
                "items_json=?, options_json=?, correct_json=?, points_participation=?, "
                "points_correct_bonus=?, active=?, raise_hand_open=?, grading_note=?, "
                "reference_answer=? WHERE ex_id=?",
                vals + (ex_id,))
            updated += 1
        else:
            # Keep teacher's open/close state, but refresh reference answer / grading note text
            if ex.get("reference_answer"):
                conn.execute("UPDATE exercises SET reference_answer=?, grading_note=? WHERE ex_id=?",
                             (ex.get("reference_answer"), ex.get("grading_note", ""), ex_id))
    conn.commit()
    return added, updated


def list_exercises(conn, lecture=None, active_only=False):
    sql = "SELECT * FROM exercises"
    cond, params = [], []
    if lecture is not None:
        cond.append("lecture = ?")
        params.append(str(lecture))
    if active_only:
        cond.append("active = 1")
    if cond:
        sql += " WHERE " + " AND ".join(cond)
    sql += " ORDER BY CAST(order_no AS INTEGER), ex_id"
    return [_ex_row_to_dict(r) for r in conn.execute(sql, params).fetchall()]


def get_exercise(conn, ex_id):
    row = conn.execute("SELECT * FROM exercises WHERE ex_id = ?", (str(ex_id),)).fetchone()
    return _ex_row_to_dict(row)


def set_exercise_flag(conn, ex_id, field, value):
    if field not in ("active", "raise_hand_open"):
        raise ValueError("invalid field")
    conn.execute(f"UPDATE exercises SET {field} = ? WHERE ex_id = ?",
                 (int(bool(value)), str(ex_id)))
    conn.commit()


def set_exercise_open(conn, ex_id, is_open):
    """Teacher gate: open/close an exercise for students (active + raise hand)."""
    conn.execute("UPDATE exercises SET active = ?, raise_hand_open = ? WHERE ex_id = ?",
                 (int(bool(is_open)), int(bool(is_open)), str(ex_id)))
    conn.commit()


def close_all_exercises(conn, lecture=None):
    if lecture is None:
        conn.execute("UPDATE exercises SET active = 0, raise_hand_open = 0")
    else:
        conn.execute("UPDATE exercises SET active = 0, raise_hand_open = 0 WHERE lecture = ?",
                     (str(lecture),))
    conn.commit()


# ---------------------------------------------------------------------------
# Grading and response submission
# ---------------------------------------------------------------------------
def grade_answer(qtype, correct, answer):
    """Return True/False for auto-graded types, None for manual (text) types."""
    if qtype in ("text", "multi_text"):
        return None
    if correct is None:
        return None
    if qtype in ("mcq", "dropdown"):
        return str(answer).strip() == str(correct).strip()
    if qtype == "multi":
        try:
            return sorted(set(map(str, answer))) == sorted(set(map(str, correct)))
        except Exception:
            return False
    if qtype == "tf_multi":
        try:
            if not isinstance(answer, list) or len(answer) != len(correct):
                return False
            return all(bool(a) == bool(c) for a, c in zip(answer, correct))
        except Exception:
            return False
    if qtype == "matching":
        try:
            return [str(a) for a in answer] == [str(c) for c in correct]
        except Exception:
            return False
    return None


def _option_text(options, key):
    for o in options or []:
        if str(o.get("key")) == str(key):
            return f"{o.get('key')}. {o.get('text')}"
    return str(key)


def format_answer_text(exercise, answer):
    qtype = exercise.get("qtype")
    options = exercise.get("options") or []
    items = exercise.get("items") or []
    if qtype in ("mcq", "dropdown"):
        return _option_text(options, answer)
    if qtype == "multi":
        if not isinstance(answer, list):
            return str(answer)
        return "; ".join(_option_text(options, k) for k in answer)
    if qtype == "tf_multi":
        if not isinstance(answer, list):
            return str(answer)
        return "; ".join(f"{i+1}. {'True' if bool(v) else 'False'}" for i, v in enumerate(answer))
    if qtype == "matching":
        if not isinstance(answer, list):
            return str(answer)
        parts = []
        for i, k in enumerate(answer):
            item = items[i] if i < len(items) else f"Item {i+1}"
            parts.append(f"{item} -> {_option_text(options, k)}")
        return " | ".join(parts)
    if qtype == "text":
        return str(answer)
    if qtype == "multi_text":
        if not isinstance(answer, list):
            return str(answer)
        return " | ".join(f"{i+1}. {a}" for i, a in enumerate(answer))
    return str(answer)


def _insert_point_event(conn, user_id, student_name, lecture, ex_id, points,
                        reason, note=None, awarded_by=None, raise_id=None,
                        is_test=0, created_at=None):
    conn.execute(
        "INSERT INTO point_events (user_id, student_name, lecture, ex_id, points, reason, "
        "note, awarded_by, raise_id, created_at, is_test) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (user_id, student_name, lecture, ex_id, int(points), reason, note,
         awarded_by, raise_id, created_at or now_iso(), int(is_test)))


def get_response(conn, ex_id, user_id):
    row = conn.execute("SELECT * FROM responses WHERE ex_id = ? AND user_id = ?",
                       (str(ex_id), str(user_id))).fetchone()
    return _rowdict(row)


def submit_response(conn, ex_id, user_row, answer, photos=None, notes=None, handwriting=None,
                    handwriting_file_id=None):
    """Create or update a student's answer.

    Photos may be stored either as base64 (data_b64, legacy) or Google Drive file ids
    (drive_file_id). Handwriting can be stored as data URL (handwriting) or Drive file id
    (handwriting_file_id).

    Rules:
    - First submission (no existing response): requires the exercise to be OPEN;
      grades the answer and awards submit + correct-bonus points.
    - Normal student updating after first submission: allowed even when the exercise
      is closed; overwrites answer/notes/photos/handwriting but KEEPS the original
      grade and points (credit bonus is fixed from the first submitted answer).
    - Testing student (`test_student` / is_test=1): may submit again unlimited times;
      each submission is re-graded and points are recalculated (test data only).
    """
    exercise = get_exercise(conn, ex_id)
    if not exercise:
        raise ValueError("Exercise not found")
    active = int(exercise.get("active", 0))
    existing = get_response(conn, ex_id, user_row["user_id"])
    is_test = int(user_row.get("is_test", 0) or 0)
    is_test_role = (str(user_row.get("role", "")) == "test_student") or (is_test == 1)
    if existing is None and not active:
        raise ValueError("This question is not open for submission yet")
    qtype = exercise["qtype"]
    uid = user_row["user_id"]
    now = now_iso()
    notes_val = notes if notes is not None else (existing.get("notes") if existing else None)
    if notes_val is not None:
        notes_val = str(notes_val).strip()

    # handwriting: base64 data URL vs Drive file_id
    if handwriting_file_id is not None:
        hw_file = str(handwriting_file_id).strip() or None
        hw_val = None
    elif handwriting is not None:
        hw_val = str(handwriting).strip() or None
        hw_file = None
    elif existing is not None:
        hw_val = existing.get("handwriting")
        hw_file = existing.get("handwriting_file_id")
    else:
        hw_val = None
        hw_file = None

    answer_json = json.dumps(answer, ensure_ascii=False)
    answer_text = format_answer_text(exercise, answer).strip()
    if not answer_text:
        if photos:
            answer_text = "[Photo answer]"
        elif hw_val or hw_file:
            answer_text = "[Handwriting answer]"

    if existing is not None and not is_test_role:
        # Normal student update: keep the grade / points from the first submission.
        conn.execute(
            "UPDATE responses SET student_name = ?, answer_json = ?, answer_text = ?, "
            "notes = ?, handwriting = ?, handwriting_file_id = ? WHERE response_id = ?",
            (user_row["name"], answer_json, answer_text, notes_val, hw_val, hw_file,
             existing["response_id"]))
        if photos:
            conn.execute("DELETE FROM response_photos WHERE ex_id = ? AND user_id = ?",
                         (str(ex_id), uid))
            for p in photos[:3]:
                conn.execute(
                    "INSERT INTO response_photos (ex_id, user_id, filename, mime, size_bytes, "
                    "data_b64, drive_file_id, uploaded_at, is_test) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (str(ex_id), uid, p.get("filename", "photo.jpg"), p.get("mime", "image/jpeg"),
                     int(p.get("size_bytes", 0) or 0), p.get("data_b64", "") or "",
                     p.get("drive_file_id") or None, now, is_test))
        conn.commit()
        existing_correct = existing.get("is_correct")
        existing_correct = (None if existing_correct is None else bool(existing_correct))
        return {"ex_id": str(ex_id), "is_correct": existing_correct,
                "base_points": existing.get("base_points", 0),
                "bonus_points": existing.get("bonus_points", 0),
                "total_points": existing.get("total_points", 0),
                "submitted_at": existing.get("submitted_at") or now,
                "answer_text": answer_text, "notes": notes_val,
                "handwriting": hw_val, "handwriting_file_id": hw_file, "is_test": is_test,
                "updated": True, "n_photos": len(photos or []), "points_locked": True}

    # ---- first submission OR testing student resubmission: grade & set points ----
    is_correct = grade_answer(qtype, exercise.get("correct"), answer)
    base = int(exercise.get("points_participation", config.PARTICIPATION_POINTS))
    bonus = int(exercise.get("points_correct_bonus", config.CORRECT_BONUS)) if is_correct is True else 0
    total = base + bonus
    if existing is not None:
        # testing student resubmission: replace previous submit / correct-bonus events
        conn.execute(
            "DELETE FROM point_events WHERE user_id = ? AND ex_id = ? "
            "AND reason IN ('submit', 'correct_bonus')", (uid, str(ex_id)))
        conn.execute(
            "UPDATE responses SET student_name = ?, answer_json = ?, answer_text = ?, "
            "notes = ?, handwriting = ?, handwriting_file_id = ?, is_correct = ?, "
            "base_points = ?, bonus_points = ?, total_points = ?, submitted_at = ?, "
            "is_test = ? WHERE response_id = ?",
            (user_row["name"], answer_json, answer_text, notes_val, hw_val, hw_file,
             None if is_correct is None else int(bool(is_correct)),
             base, bonus, total, now, is_test, existing["response_id"]))
    else:
        conn.execute(
            "INSERT INTO responses (ex_id, user_id, student_name, answer_json, answer_text, "
            "notes, handwriting, handwriting_file_id, is_correct, base_points, bonus_points, "
            "total_points, submitted_at, is_test) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (str(ex_id), uid, user_row["name"], answer_json, answer_text, notes_val,
             hw_val, hw_file,
             None if is_correct is None else int(bool(is_correct)),
             base, bonus, total, now, is_test))
    if photos:
        conn.execute("DELETE FROM response_photos WHERE ex_id = ? AND user_id = ?",
                     (str(ex_id), uid))
        for p in photos[:3]:
            conn.execute(
                "INSERT INTO response_photos (ex_id, user_id, filename, mime, size_bytes, "
                "data_b64, drive_file_id, uploaded_at, is_test) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (str(ex_id), uid, p.get("filename", "photo.jpg"), p.get("mime", "image/jpeg"),
                 int(p.get("size_bytes", 0) or 0), p.get("data_b64", "") or "",
                 p.get("drive_file_id") or None, now, is_test))
    if base > 0:
        _insert_point_event(conn, uid, user_row["name"],
                            exercise.get("lecture"), str(ex_id), base, "submit",
                            "Answer submitted", None, None, is_test, now)
    if bonus > 0:
        _insert_point_event(conn, uid, user_row["name"],
                            exercise.get("lecture"), str(ex_id), bonus, "correct_bonus",
                            "Auto-graded correct answer", None, None, is_test, now)
    conn.commit()
    return {"ex_id": str(ex_id), "is_correct": is_correct, "base_points": base,
            "bonus_points": bonus, "total_points": total, "submitted_at": now,
            "answer_text": answer_text, "notes": notes_val, "handwriting": hw_val,
            "is_test": is_test, "updated": bool(existing), "n_photos": len(photos or []),
            "points_locked": False}


def update_response_materials(conn, ex_id, user_id, photos=None, handwriting=None,
                              handwriting_file_id=None):
    """Update ONLY photos/handwriting materials of an existing response (no answer/grade changes).

    photos: list of dicts (drive_file_id or data_b64) — if non-empty, replaces current photos.
    handwriting / handwriting_file_id: same semantics as submit_response.
    Returns True on success.
    """
    existing = get_response(conn, ex_id, user_id)
    if not existing:
        raise ValueError("Please submit your answer first, then upload materials")
    now = now_iso()
    uid = str(user_id)
    eid = str(ex_id)
    is_test = int(existing.get("is_test", 0) or 0)
    if photos:
        conn.execute("DELETE FROM response_photos WHERE ex_id = ? AND user_id = ?", (eid, uid))
        for p in photos[:3]:
            conn.execute(
                "INSERT INTO response_photos (ex_id, user_id, filename, mime, size_bytes, "
                "data_b64, drive_file_id, uploaded_at, is_test) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (eid, uid, p.get("filename", "photo.jpg"), p.get("mime", "image/jpeg"),
                 int(p.get("size_bytes", 0) or 0), p.get("data_b64", "") or "",
                 p.get("drive_file_id") or None, now, is_test))
    if handwriting_file_id is not None:
        hw_file = str(handwriting_file_id).strip() or None
        hw_val = None
    elif handwriting is not None:
        hw_val = str(handwriting).strip() or None
        hw_file = None
    else:
        hw_val = existing.get("handwriting")
        hw_file = existing.get("handwriting_file_id")
    conn.execute("UPDATE responses SET handwriting = ?, handwriting_file_id = ? WHERE response_id = ?",
                 (hw_val, hw_file, existing["response_id"]))
    conn.commit()
    return True


def clear_hand_raises(conn, ex_id):
    """Teacher/TA clears all raise-hand records for an exercise so students can raise again."""
    conn.execute("DELETE FROM hand_raises WHERE ex_id = ?", (str(ex_id),))
    conn.commit()
    return True


def get_response_photos(conn, ex_id, user_id):
    rows = _rows(conn.execute(
        "SELECT * FROM response_photos WHERE ex_id = ? AND user_id = ? ORDER BY photo_id",
        (str(ex_id), str(user_id))).fetchall())
    return rows


def photos_all(conn, include_test=False):
    sql = ("SELECT photo_id, ex_id, user_id, filename, mime, size_bytes, drive_file_id, "
           "uploaded_at, is_test FROM response_photos WHERE 1=1")
    if not include_test:
        sql += " AND is_test = 0"
    sql += " ORDER BY uploaded_at"
    return _rows(conn.execute(sql).fetchall())


def get_student_responses(conn, user_id):
    """All responses of a student with exercise metadata (for review page)."""
    rows = conn.execute(
        "SELECT r.*, e.lecture, e.title, e.order_no, e.qtype FROM responses r "
        "LEFT JOIN exercises e ON r.ex_id = e.ex_id WHERE r.user_id = ? "
        "ORDER BY e.lecture, CAST(e.order_no AS INTEGER), r.ex_id",
        (str(user_id),)).fetchall()
    return _rows(rows)


def list_responses(conn, ex_id, include_test=False):
    sql = ("SELECT r.*, e.lecture, e.title AS ex_title, "
           "(SELECT COUNT(*) FROM response_photos p WHERE p.ex_id = r.ex_id "
           " AND p.user_id = r.user_id) AS photo_count "
           "FROM responses r LEFT JOIN exercises e ON r.ex_id = e.ex_id WHERE r.ex_id = ?")
    if not include_test:
        sql += " AND r.is_test = 0"
    sql += " ORDER BY r.submitted_at"
    return _rows(conn.execute(sql, (str(ex_id),)).fetchall())


def award_response_bonus(conn, response_id, awarded_by, points=None, note=None,
                         reason="correct_bonus"):
    """Teacher/TA marks a (text) response correct, awarding bonus points."""
    row = _rowdict(conn.execute("SELECT * FROM responses WHERE response_id = ?",
                                (int(response_id),)).fetchone())
    if not row:
        raise ValueError("Response not found")
    if points is None:
        ex = get_exercise(conn, row["ex_id"]) or {}
        points = int(ex.get("points_correct_bonus", config.CORRECT_BONUS))
    points = int(points)
    ex = get_exercise(conn, row["ex_id"]) or {}
    conn.execute(
        "UPDATE responses SET is_correct = 1, bonus_points = bonus_points + ?, "
        "total_points = total_points + ? WHERE response_id = ?",
        (points, points, int(response_id)))
    _insert_point_event(conn, row["user_id"], row["student_name"],
                        ex.get("lecture"), row["ex_id"],
                        points, reason, note or f"Marked correct by {awarded_by}",
                        awarded_by, None, row["is_test"])
    conn.commit()
    return get_response(conn, row["ex_id"], row["user_id"])


# ---------------------------------------------------------------------------
# Hand raises ("raise hand" queue)
# ---------------------------------------------------------------------------
def get_hand_raise(conn, ex_id, user_id):
    row = conn.execute("SELECT * FROM hand_raises WHERE ex_id = ? AND user_id = ?",
                       (str(ex_id), str(user_id))).fetchone()
    return _rowdict(row)


def raise_hand(conn, ex_id, user_row):
    ex = get_exercise(conn, ex_id)
    if not ex:
        raise ValueError("Exercise not found")
    if not int(ex.get("active", 1)):
        raise ValueError("Exercise is not active")
    if not int(ex.get("raise_hand_open", 1)):
        raise ValueError("Raise-hand is closed for this exercise")
    existing = get_hand_raise(conn, ex_id, user_row["user_id"])
    if existing:
        return existing
    row = conn.execute("SELECT COUNT(*) AS n FROM hand_raises WHERE ex_id = ?",
                       (str(ex_id),)).fetchone()
    n = int(row["n"] if row is not None else 0)
    order = n + 1
    now = now_iso()
    is_test = int(user_row.get("is_test", 0) or 0)
    conn.execute(
        "INSERT INTO hand_raises (ex_id, user_id, student_name, raised_at, raise_order, "
        "status, awarded_points, is_test) VALUES (?, ?, ?, ?, ?, 'waiting', 0, ?)",
        (str(ex_id), user_row["user_id"], user_row["name"], now, order, is_test))
    raise_row = get_hand_raise(conn, ex_id, user_row["user_id"])
    # Raise hand automatically earns +1 point once per exercise (not again if queue is cleared and re-raised)
    raise_pts = int(getattr(config, "RAISE_HAND_POINTS", 1) or 0)
    if raise_row is not None and raise_pts > 0:
        already = conn.execute(
            "SELECT 1 FROM point_events WHERE user_id = ? AND ex_id = ? AND reason = 'raise_hand' LIMIT 1",
            (user_row["user_id"], str(ex_id))).fetchone()
        if already is None:
            _insert_point_event(conn, user_row["user_id"], user_row["name"],
                                ex.get("lecture"), str(ex_id), raise_pts, "raise_hand",
                                note=f"Raised hand in class ({ex_id})",
                                raise_id=raise_row["raise_id"], is_test=is_test)
    conn.commit()
    return get_hand_raise(conn, ex_id, user_row["user_id"])


def get_queue(conn, ex_id, include_test=True):
    sql = "SELECT * FROM hand_raises WHERE ex_id = ?"
    if not include_test:
        sql += " AND is_test = 0"
    sql += " ORDER BY raise_order, raise_id"
    return _rows(conn.execute(sql, (str(ex_id),)).fetchall())


def update_raise_status(conn, raise_id, status, awarded_by=None, points=0,
                        note=None, reason="open_answer"):
    row = _rowdict(conn.execute("SELECT * FROM hand_raises WHERE raise_id = ?",
                                (int(raise_id),)).fetchone())
    if not row:
        raise ValueError("Raise record not found")
    ex = get_exercise(conn, row["ex_id"]) or {}
    points = int(points or 0)
    if points > 0:
        _insert_point_event(conn, row["user_id"], row["student_name"],
                            ex.get("lecture"), row["ex_id"], points, reason,
                            note or f"Open answer in class ({row['ex_id']})",
                            awarded_by, row["raise_id"], row["is_test"])
        conn.execute(
            "UPDATE hand_raises SET status = ?, awarded_points = awarded_points + ? WHERE raise_id = ?",
            (status or "awarded", points, int(raise_id)))
    else:
        conn.execute("UPDATE hand_raises SET status = ? WHERE raise_id = ?",
                     (status, int(raise_id)))
    conn.commit()
    return _rowdict(conn.execute("SELECT * FROM hand_raises WHERE raise_id = ?",
                                 (int(raise_id),)).fetchone())


# ---------------------------------------------------------------------------
# Point events, manual awards, issues
# ---------------------------------------------------------------------------
def grant_points(conn, user_id, points, reason, ex_id=None, lecture=None,
                 note=None, awarded_by=None, raise_id=None):
    user = get_user(conn, user_id)
    if not user:
        raise ValueError(f"User {user_id} not found")
    if lecture is None and ex_id:
        ex = get_exercise(conn, ex_id) or {}
        lecture = ex.get("lecture")
    _insert_point_event(conn, user["user_id"], user["name"], lecture, ex_id,
                        int(points), reason, note, awarded_by, raise_id,
                        int(user.get("is_test", 0) or 0))
    conn.commit()
    return True


def get_total_points(conn, user_id, lecture=None):
    sql = "SELECT COALESCE(SUM(points), 0) AS total FROM point_events WHERE user_id = ?"
    params = [str(user_id)]
    if lecture is not None:
        sql += " AND lecture = ?"
        params.append(str(lecture))
    row = conn.execute(sql, params).fetchone()
    return int(row["total"] if row is not None else 0)


def lecture_attendance(conn, lecture, include_test=False):
    """Per-student attendance matrix for one lecture: has each student submitted each exercise?"""
    exs = list_exercises(conn, lecture=lecture)
    students = list_students(conn, include_test=include_test)
    resp_rows = _rows(conn.execute(
        "SELECT r.user_id, r.ex_id, r.is_test FROM responses r "
        "LEFT JOIN exercises e ON r.ex_id = e.ex_id WHERE e.lecture = ?",
        (str(lecture),)).fetchall())
    submitted = {(r["user_id"], r["ex_id"]) for r in resp_rows
                 if include_test or not int(r.get("is_test") or 0)}
    pts = {r["user_id"]: r["total_points"]
           for r in points_summary(conn, lecture=lecture, include_test=include_test)}
    out = []
    for s in students:
        uid = s["user_id"]
        row = {"Student ID": uid,
               "Salutation": s.get("salutation") or "",
               "Name": s["name"],
               "Program": s.get("program") or "",
               "Email": s.get("email") or ""}
        n_yes = 0
        for ex in exs:
            ok = (uid, ex["ex_id"]) in submitted
            row[f"Ex {ex['ex_id']}"] = "Yes" if ok else "No"
            n_yes += int(ok)
        row["Submitted count"] = n_yes
        row["Total exercises"] = len(exs)
        row["Total points (lecture)"] = pts.get(uid, 0)
        out.append(row)
    return out


def get_point_events(conn, user_id=None, include_test=True, lecture=None):
    sql = "SELECT * FROM point_events WHERE 1=1"
    params = []
    if user_id is not None:
        sql += " AND user_id = ?"
        params.append(str(user_id))
    if not include_test:
        sql += " AND is_test = 0"
    if lecture is not None:
        sql += " AND lecture = ?"
        params.append(str(lecture))
    sql += " ORDER BY created_at DESC, event_id DESC"
    return _rows(conn.execute(sql, params).fetchall())


def points_summary(conn, lecture=None, include_test=False):
    """Per-student point summary + number of responses answered."""
    students = list_students(conn, include_test=include_test)
    events = _rows(conn.execute(
        "SELECT user_id, points, reason, lecture, is_test FROM point_events").fetchall())
    resp_rows = _rows(conn.execute(
        "SELECT r.user_id, r.is_test, r.is_correct, e.lecture "
        "FROM responses r LEFT JOIN exercises e ON r.ex_id = e.ex_id").fetchall())
    out = []
    for s in students:
        uid = s["user_id"]
        ev = [e for e in events if e["user_id"] == uid
              and (lecture is None or str(e.get("lecture")) == str(lecture))
              and (include_test or not int(e.get("is_test") or 0))]
        rs = [r for r in resp_rows if r["user_id"] == uid
              and (lecture is None or str(r.get("lecture")) == str(lecture))
              and (include_test or not int(r.get("is_test") or 0))]
        def _sum(reason_list=None, reason_one=None):
            tot = 0
            for e in ev:
                if reason_one is not None and e["reason"] != reason_one:
                    continue
                if reason_list is not None and e["reason"] not in reason_list:
                    continue
                tot += int(e["points"] or 0)
            return tot
        total_pts = sum(int(e["points"] or 0) for e in ev)
        out.append({
            "user_id": uid, "name": s["name"], "role": s["role"],
            "salutation": s.get("salutation"), "program": s.get("program"),
            "email": s.get("email"),
            "is_test": int(s.get("is_test") or 0),
            "total_points": total_pts,
            "submit_points": _sum(reason_one="submit"),
            "correct_bonus_points": _sum(reason_one="correct_bonus"),
            # Only positive awards belong in the component columns; all negative corrections
            # and deductions are shown in the separate Adjustment / deduction row.
            "open_answer_points": sum(int(e["points"] or 0) for e in ev
                                      if e["reason"] == "open_answer" and int(e["points"] or 0) > 0),
            "raise_hand_points": sum(int(e["points"] or 0) for e in ev
                                     if e["reason"] == "raise_hand" and int(e["points"] or 0) > 0),
            "other_points": total_pts - _sum(reason_one="submit") - _sum(reason_one="correct_bonus")
                            - sum(int(e["points"] or 0) for e in ev
                                  if e["reason"] == "open_answer" and int(e["points"] or 0) > 0)
                            - sum(int(e["points"] or 0) for e in ev
                                  if e["reason"] == "raise_hand" and int(e["points"] or 0) > 0),
            "n_responses": len(rs),
            "n_correct": sum(1 for r in rs if r.get("is_correct") == 1),
        })
    out.sort(key=lambda d: (-d["total_points"], d["user_id"]))
    return out


def create_issue(conn, user_row, category, message, lecture=None, ex_id=None):
    ex = get_exercise(conn, ex_id) if ex_id else None
    if lecture is None and ex:
        lecture = ex.get("lecture")
    now = now_iso()
    is_test = int(user_row.get("is_test", 0) or 0)
    params = (user_row["user_id"], user_row["name"], lecture, ex_id, category, message,
              now, now, is_test)
    if getattr(conn, "dialect", "sqlite") == "postgres":
        row = conn.execute(
            "INSERT INTO issues (user_id, student_name, lecture, ex_id, category, message, "
            "status, created_at, updated_at, is_test) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?) RETURNING issue_id", params).fetchone()
        issue_id = row["issue_id"]
    else:
        cur = conn.execute(
            "INSERT INTO issues (user_id, student_name, lecture, ex_id, category, message, "
            "status, created_at, updated_at, is_test) "
            "VALUES (?, ?, ?, ?, ?, ?, 'pending', ?, ?, ?)", params)
        issue_id = cur.lastrowid
    conn.execute(
        "INSERT INTO issue_replies (issue_id, sender_role, sender_id, sender_name, message, "
        "created_at) VALUES (?, 'student', ?, ?, ?, ?)",
        (int(issue_id), user_row["user_id"], user_row["name"], message, now))
    conn.commit()
    return int(issue_id)


def add_issue_message(conn, issue_id, sender_role, sender_id, sender_name, message):
    now = now_iso()
    conn.execute(
        "INSERT INTO issue_replies (issue_id, sender_role, sender_id, sender_name, message, "
        "created_at) VALUES (?, ?, ?, ?, ?, ?)",
        (int(issue_id), sender_role, sender_id, sender_name, str(message), now))
    conn.execute("UPDATE issues SET updated_at = ? WHERE issue_id = ?",
                 (now, int(issue_id)))
    if sender_role == "ta":
        conn.execute("UPDATE issues SET ta_reply = ? WHERE issue_id = ?",
                     (str(message), int(issue_id)))
    conn.commit()
    return True


def get_issue_messages(conn, issue_id):
    return _rows(conn.execute(
        "SELECT * FROM issue_replies WHERE issue_id = ? ORDER BY created_at, reply_id",
        (int(issue_id),)).fetchall())


def approve_issue(conn, issue_id, approver_id, approver_name=None):
    """Instructor approves a pending issue -> status 'approved' (TA can now process it)."""
    row = _rowdict(conn.execute("SELECT * FROM issues WHERE issue_id = ?",
                                (int(issue_id),)).fetchone())
    if not row:
        raise ValueError("Issue not found")
    if str(row.get("status")).lower() not in ("pending", "open"):
        return True
    now = now_iso()
    conn.execute(
        "UPDATE issues SET status = 'approved', approved_by = ?, approved_at = ?, "
        "updated_at = ? WHERE issue_id = ?",
        (approver_id, now, now, int(issue_id)))
    conn.execute(
        "INSERT INTO issue_replies (issue_id, sender_role, sender_id, sender_name, message, "
        "created_at) VALUES (?, 'teacher', ?, ?, ?, ?)",
        (int(issue_id), approver_id, approver_name or approver_id,
         "Approved by teacher — forwarded to TA for action.", now))
    conn.commit()
    return True


def update_issue_reply(conn, issue_id, reply, staff_id, staff_name=None):
    """TA saves a reply but keeps the issue open (only after teacher approval)."""
    row = _rowdict(conn.execute("SELECT * FROM issues WHERE issue_id = ?",
                                (int(issue_id),)).fetchone())
    if not row:
        raise ValueError("Issue not found")
    if str(row.get("status")).lower() not in ("approved",):
        raise ValueError("Issue must be approved by the teacher first")
    now = now_iso()
    conn.execute("UPDATE issues SET ta_reply = ?, updated_at = ? WHERE issue_id = ?",
                 (str(reply).strip(), now, int(issue_id)))
    if str(reply).strip():
        conn.execute(
            "INSERT INTO issue_replies (issue_id, sender_role, sender_id, sender_name, message, "
            "created_at) VALUES (?, 'ta', ?, ?, ?, ?)",
            (int(issue_id), staff_id, staff_name or staff_id, str(reply).strip(), now))
    conn.commit()
    return True


def list_issues(conn, status=None, include_test=False):
    sql = "SELECT * FROM issues WHERE 1=1"
    params = []
    if status:
        if isinstance(status, (list, tuple, set)):
            ph = ", ".join(["?"] * len(status))
            sql += f" AND status IN ({ph})"
            params.extend(list(status))
        else:
            sql += " AND status = ?"
            params.append(status)
    if not include_test:
        sql += " AND is_test = 0"
    sql += " ORDER BY created_at DESC, issue_id DESC"
    return _rows(conn.execute(sql, params).fetchall())


def resolve_issue(conn, issue_id, resolution, resolved_by, adjust_points=0,
                  adjust_user_id=None, adjust_note=None):
    row = _rowdict(conn.execute("SELECT * FROM issues WHERE issue_id = ?",
                                (int(issue_id),)).fetchone())
    if not row:
        raise ValueError("Issue not found")
    if str(row.get("status")).lower() not in ("approved",):
        raise ValueError("Issue must be approved by the teacher first")
    now = now_iso()
    conn.execute(
        "UPDATE issues SET status = 'settled', ta_reply = ?, resolution = ?, resolved_by = ?, "
        "resolved_at = ?, updated_at = ? WHERE issue_id = ?",
        (resolution, resolution, resolved_by, now, now, int(issue_id)))
    conn.execute(
        "INSERT INTO issue_replies (issue_id, sender_role, sender_id, sender_name, message, "
        "created_at) VALUES (?, 'ta', ?, ?, ?, ?)",
        (int(issue_id), resolved_by, resolved_by, resolution, now))
    if int(adjust_points or 0) != 0:
        uid = adjust_user_id or row.get("user_id")
        if uid:
            grant_points(conn, uid, int(adjust_points), "issue_adjustment",
                         ex_id=row.get("ex_id"), lecture=row.get("lecture"),
                         note=adjust_note or resolution or "Issue resolution adjustment",
                         awarded_by=resolved_by)
    conn.commit()
    return True


# ---------------------------------------------------------------------------
# Export helpers / test data
# ---------------------------------------------------------------------------
def hand_raises_all(conn, include_test=False):
    sql = "SELECT * FROM hand_raises WHERE 1=1"
    if not include_test:
        sql += " AND is_test = 0"
    sql += " ORDER BY raised_at"
    return _rows(conn.execute(sql).fetchall())


def responses_all(conn, include_test=False):
    sql = ("SELECT r.*, e.lecture, e.title AS ex_title FROM responses r "
           "LEFT JOIN exercises e ON r.ex_id = e.ex_id WHERE 1=1")
    if not include_test:
        sql += " AND r.is_test = 0"
    sql += " ORDER BY r.submitted_at"
    return _rows(conn.execute(sql).fetchall())


def clear_test_data(conn):
    conn.execute(
        "DELETE FROM issue_replies WHERE issue_id IN "
        "(SELECT issue_id FROM issues WHERE is_test = 1)")
    for tbl in ("response_photos", "responses", "hand_raises", "point_events", "issues"):
        conn.execute(f"DELETE FROM {tbl} WHERE is_test = 1")
    conn.commit()
    return True


def seed_default_users(conn):
    """Create default instructor, TAs and test student if missing."""
    create_user(conn, config.DEFAULT_INSTRUCTOR_ID, "Instructor",
                "instructor", config.DEFAULT_STAFF_PASSWORD,
                email="instructor@polyu.edu.hk")
    for i, ta_id in enumerate(config.DEFAULT_TA_IDS, start=1):
        create_user(conn, ta_id, f"Teaching Assistant {i}", "ta",
                    config.DEFAULT_STAFF_PASSWORD,
                    email=f"{ta_id.lower()}@polyu.edu.hk")
    create_user(conn, config.TEST_STUDENT_ID, config.TEST_STUDENT_NAME,
                "test_student", None, email="test001@example.com", is_test=1)
    conn.commit()
