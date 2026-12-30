"""Basic database + garden card tests for the AF5373 In-Class Quiz app."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config
import db


def _setup(tmp_path):
    conn = db.get_connection(tmp_path / "test_quiz.db")
    db.create_schema(conn)
    exs, _ = db.load_exercises_json()
    db.upsert_exercises(conn, exs)
    db.seed_default_users(conn)
    db.upsert_students(conn, [
        {"student_id": "S001", "name": "Alice Chan"},
        {"student_id": "S002", "name": "Bob Lee"},
    ])
    return conn


def test_login_and_roles(tmp_path):
    conn = _setup(tmp_path)
    try:
        assert db.staff_login(conn, "T001", config.DEFAULT_STAFF_PASSWORD)["role"] == "instructor"
        assert db.staff_login(conn, "T001", "wrong") is None
        assert db.student_login(conn, "S001", "alice chan")["role"] == "student"
        assert db.student_login(conn, "S001", "wrong name") is None
        t = db.student_login(conn, "TEST001", "Testing Student")
        assert t["role"] == "test_student" and int(t["is_test"]) == 1
        assert db.staff_login(conn, "S001", config.DEFAULT_STAFF_PASSWORD) is None
    finally:
        conn.close()


def test_exercises_loaded(tmp_path):
    conn = _setup(tmp_path)
    try:
        exs = {e["ex_id"]: e for e in db.list_exercises(conn)}
        assert len(exs) == 8
        for ex_id in ("1.0a", "1.0b", "1.0c", "1.1", "1.2", "1.3", "1.4", "1.5"):
            assert ex_id in exs
        assert exs["1.2"]["correct"] == "B"
        assert exs["1.3"]["correct"] == "B"
        assert exs["1.4"]["correct"] == ["philanthropy", "impact", "traditional", "esg"]
        assert exs["1.5"]["correct"] == "A"
        # polls are ungraded but give participation
        assert exs["1.1"]["correct"] is None
        assert int(exs["1.1"]["points_correct_bonus"]) == 0
        assert int(exs["1.1"]["points_participation"]) == 1
    finally:
        conn.close()


def test_submit_grading_and_notes(tmp_path):
    conn = _setup(tmp_path)
    try:
        for ex in ("1.1", "1.2", "1.4", "1.5"):
            db.set_exercise_open(conn, ex, True)
        s1 = db.get_user(conn, "S001")

        # Ungraded poll: any option -> participation 1, no bonus, is_correct None
        r_poll = db.submit_response(conn, "1.1", s1, "B", notes="Planet is hardest?")
        assert r_poll["is_correct"] is None
        assert r_poll["total_points"] == 1
        assert db.get_response(conn, "1.1", "S001")["notes"] == "Planet is hardest?"

        # Graded MCQ: correct B -> 2 points
        r12 = db.submit_response(conn, "1.2", s1, "B")
        assert r12["is_correct"] is True and r12["total_points"] == 2

        # Update after submit: notes/answer can change, grade/points stay locked
        r12u = db.submit_response(conn, "1.2", s1, "A", notes="Updated note")
        assert r12u["updated"] is True and r12u["points_locked"] is True
        assert r12u["is_correct"] is True and r12u["total_points"] == 2
        resp = db.get_response(conn, "1.2", "S001")
        assert resp["notes"] == "Updated note"
        assert db.get_total_points(conn, "S001") == 3

        # Matching (all four required)
        ans = ["philanthropy", "impact", "traditional", "esg"]
        r14 = db.submit_response(conn, "1.4", s1, ans)
        assert r14["is_correct"] is True and r14["total_points"] == 2
        s2 = db.get_user(conn, "S002")
        r14_bad = db.submit_response(conn, "1.4", s2, ["philanthropy", "impact", "esg", "traditional"])
        assert r14_bad["is_correct"] is False and r14_bad["total_points"] == 1

        # Tutorial Q1 correct A
        r15 = db.submit_response(conn, "1.5", s1, "A")
        assert r15["is_correct"] is True and r15["total_points"] == 2
        assert db.get_total_points(conn, "S001") == 7
    finally:
        conn.close()


def test_open_close_gate(tmp_path):
    conn = _setup(tmp_path)
    try:
        db.set_exercise_open(conn, "1.2", True)
        s1 = db.get_user(conn, "S001")
        s2 = db.get_user(conn, "S002")
        db.submit_response(conn, "1.2", s1, "B")
        db.raise_hand(conn, "1.2", s1)
        db.set_exercise_open(conn, "1.2", False)
        # existing student can still update; score stays fixed
        upd = db.submit_response(conn, "1.2", s1, "C")
        assert upd["updated"] is True and upd["total_points"] == 2
        # new student is blocked
        for fn in (lambda: db.submit_response(conn, "1.2", s2, "B"),
                   lambda: db.raise_hand(conn, "1.2", s2)):
            try:
                fn()
                raise AssertionError("closed exercise should reject new submission/raise")
            except ValueError:
                pass
        db.close_all_exercises(conn)
        assert all(int(e["active"]) == 0 for e in db.list_exercises(conn))
    finally:
        conn.close()


def test_raise_hand_queue_and_award(tmp_path):
    conn = _setup(tmp_path)
    try:
        db.set_exercise_open(conn, "1.2", True)
        s1 = db.get_user(conn, "S001")
        s2 = db.get_user(conn, "S002")
        h1 = db.raise_hand(conn, "1.2", s1)
        h2 = db.raise_hand(conn, "1.2", s2)
        assert h1["raise_order"] == 1 and h2["raise_order"] == 2
        q = db.get_queue(conn, "1.2")
        assert [r["user_id"] for r in q] == ["S001", "S002"]
        # Raise hand automatically gives +1 point
        assert db.get_total_points(conn, "S001") == 1
        assert db.get_total_points(conn, "S002") == 1
        db.update_raise_status(conn, h1["raise_id"], "called")
        db.update_raise_status(conn, h1["raise_id"], "awarded", points=2)
        # +1 raise hand + 2 open answer = 3
        assert db.get_total_points(conn, "S001") == 3
        db.clear_hand_raises(conn, "1.2")
        assert db.get_queue(conn, "1.2") == []
        h3 = db.raise_hand(conn, "1.2", s2)
        assert h3["raise_order"] == 1
        # Re-raising after queue clear does not double-award the +1
        assert db.get_total_points(conn, "S002") == 1
    finally:
        conn.close()


def test_issue_teacher_approval_workflow(tmp_path):
    conn = _setup(tmp_path)
    try:
        s1 = db.get_user(conn, "S001")
        iid = db.create_issue(conn, s1, "Missing/wrong points", "Points not added", ex_id="1.2")
        assert len(db.list_issues(conn, status="pending")) == 1
        # TA cannot settle before teacher approval
        try:
            db.resolve_issue(conn, iid, "Fixed", "TA001", adjust_points=1)
            raise AssertionError("issue needs teacher approval first")
        except ValueError:
            pass
        db.approve_issue(conn, iid, "T001", "Instructor")
        iss = db.list_issues(conn, status="approved")[0]
        assert iss["approved_by"] == "T001"
        db.add_issue_message(conn, iid, "student", "S001", "Alice Chan", "Any update?")
        db.update_issue_reply(conn, iid, "Checking with instructor.", "TA001", "TA 1")
        assert db.list_issues(conn, status="approved")[0]["ta_reply"] == "Checking with instructor."
        db.resolve_issue(conn, iid, "Fixed: +1 point added", "TA001",
                         adjust_points=1, adjust_note="missing submit point")
        assert db.list_issues(conn, status="approved") == []
        settled = db.list_issues(conn, status="settled")
        assert len(settled) == 1
        assert db.get_total_points(conn, "S001") == 1
        assert len(db.get_issue_messages(conn, iid)) == 5
    finally:
        conn.close()


def test_test_student_excluded(tmp_path):
    conn = _setup(tmp_path)
    try:
        db.set_exercise_open(conn, "1.2", True)
        t = db.get_user(conn, "TEST001")
        db.submit_response(conn, "1.2", t, "B")
        ps = db.points_summary(conn, include_test=False)
        assert all(r["user_id"] != "TEST001" for r in ps)
        ps_all = db.points_summary(conn, include_test=True)
        assert any(r["user_id"] == "TEST001" for r in ps_all)
        db.clear_test_data(conn)
        assert db.get_total_points(conn, "TEST001") == 0
    finally:
        conn.close()


def test_garden_card_rendering(tmp_path):
    import garden_card
    png0 = garden_card.render_garden_card(0, "S001")
    png15 = garden_card.render_garden_card(15, "S001")
    png170 = garden_card.render_garden_card(170, "S001")
    png170_b = garden_card.render_garden_card(170, "S002")
    for b in (png0, png15, png170, png170_b):
        assert isinstance(b, bytes) and len(b) > 5000
        assert b[:8] == b"\x89PNG\r\n\x1a\n"
    # deterministic for same inputs
    assert garden_card.render_garden_card(170, "S001") == png170
    # different student / points produce different cards
    assert png170 != png0
    assert png170 != png170_b


if __name__ == "__main__":
    import tempfile
    for name, fn in list(globals().items()):
        if name.startswith("test_") and callable(fn):
            with tempfile.TemporaryDirectory() as d:
                fn(Path(d))
            print("PASS", name)
