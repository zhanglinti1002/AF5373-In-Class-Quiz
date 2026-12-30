"""AF5373 In-Class Quiz — Streamlit app (students, TAs, instructor, testing student).

Features
- One URL / QR for everyone (e.g. .../?lecture=1 or .../?lecture=1&ex=1.2).
- Students: see the question, raise hand (records queue rank), submit answer
  (+1 point; +1 bonus if correct = total 2), save optional notes, report issues,
  and view total points plus a growing mini garden card (trees = total points, uncapped).
- TAs / Instructor: live raise-hand queue (call / award +2 / skip),
  responses & manual marking, issues approval workflow, manual awards,
  points leaderboard, Excel/CSV export, test data cleanup, exercise management.
- All data is stored in Neon PostgreSQL (or local SQLite fallback). No Google Drive,
  no photo/handwriting uploads.

Run locally:  streamlit run app.py
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import io
import json
import random
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from io import BytesIO
from pathlib import Path

import numpy as np
import pandas as pd
import streamlit as st
import streamlit.components.v1 as components
from PIL import Image, ImageOps

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

import config
import db
from garden_card import render_garden_card

st.set_page_config(page_title=config.APP_TITLE, page_icon="🌱", layout="wide")


@st.cache_resource
def _bootstrap():
    conn = db.get_connection()
    try:
        db.create_schema(conn)
        exercises, _ = db.load_exercises_json()
        db.upsert_exercises(conn, exercises, overwrite=False)
        db.seed_default_users(conn)
    finally:
        conn.close()
    return True


_bootstrap()

COOKIE_NAME = "af5373_quiz_student"
COOKIE_MAX_AGE_DAYS = 60


@st.cache_data(show_spinner=False)
def _brand_image_b64(filename: str) -> str:
    path = config.ASSETS_DIR / filename
    if not path.exists():
        return ""
    return base64.b64encode(path.read_bytes()).decode("ascii")


def _render_brand_header(banner_height: int = 140):
    """Top PolyU logo bar + ESG banner (shown at the top of every page)."""
    logo = _brand_image_b64("Picture_polyulogo.png")
    banner = _brand_image_b64("ESG_article.jpeg")
    mobile_banner_h = min(int(banner_height), 150)
    logo_html = (f'<img class="af5373-logo" src="data:image/png;base64,{logo}" '
                 f'alt="PolyU logo"/>') if logo else ""
    banner_html = ""
    if banner:
        banner_html = f"""
        <div class="af5373-banner">
          <img src="data:image/jpeg;base64,{banner}" alt="ESG banner"/>
          <div class="af5373-grad"></div>
          <div class="af5373-tag">🌱 Learn · Answer · Grow your ESG garden</div>
        </div>
        """
    html = f"""
    <style>
      .af5373-head {{
        display: flex; align-items: center; gap: 14px; background: #ffffff;
        border: 1px solid #d6e8d2; border-radius: 14px; padding: 10px 16px;
        margin: 0 0 10px 0; box-shadow: 0 1px 4px rgba(20,70,25,0.08);
      }}
      .af5373-logo {{ height: 48px; width: auto; max-width: 100%; object-fit: contain; }}
      .af5373-title {{ font-size: 21px; font-weight: 800; color: #1B5E20; line-height: 1.25; }}
      .af5373-sub {{ font-size: 12.5px; color: #558B2F; font-weight: 600; }}
      .af5373-banner {{
        position: relative; height: {int(banner_height)}px; border-radius: 14px;
        overflow: hidden; margin: 0 0 14px 0; border: 1px solid #cfe4cc;
        background: #e8f5e9;
      }}
      .af5373-banner img {{
        width: 100%; height: 100%; object-fit: cover; object-position: center 58%;
        display: block;
      }}
      .af5373-grad {{
        position: absolute; inset: 0;
        background: linear-gradient(90deg, rgba(10,40,15,0.55) 0%, rgba(10,40,15,0.15) 55%, rgba(10,40,15,0.0) 100%);
      }}
      .af5373-tag {{
        position: absolute; left: 22px; bottom: 14px; color: #ffffff;
        font-weight: 700; font-size: 18px; text-shadow: 0 1px 5px rgba(0,0,0,0.55);
      }}
      @media (max-width: 640px) {{
        .af5373-head {{
          flex-direction: column; align-items: center; text-align: center;
          gap: 6px; padding: 8px 10px;
        }}
        .af5373-logo {{ height: 34px; }}
        .af5373-title {{ font-size: 16px; }}
        .af5373-sub {{ font-size: 10px; }}
        .af5373-banner {{ height: {mobile_banner_h}px; border-radius: 10px; }}
        .af5373-tag {{ font-size: 13px; left: 12px; bottom: 8px; }}
      }}
    </style>
    <div class="af5373-head">
      {logo_html}
      <div>
        <div class="af5373-title">AF5373 ESG In-Class Quiz</div>
        <div class="af5373-sub">ESG Investment and Green Finance &nbsp;·&nbsp; People &nbsp;·&nbsp; Planet &nbsp;·&nbsp; Profit</div>
      </div>
    </div>
    {banner_html}
    """
    if hasattr(st, "html"):
        st.html(html)
    else:
        st.markdown(html, unsafe_allow_html=True)


# ---------------------------------------------------------------------------
# Cookie "remember me" for students (survives scanning a new QR / new tab)
# ---------------------------------------------------------------------------
def _cookie_secret():
    try:
        return st.secrets.get("COOKIE_SECRET", "af5373-quiz-cookie-secret-v1")
    except Exception:
        return "af5373-quiz-cookie-secret-v1"


def _make_login_cookie(user):
    payload = base64.urlsafe_b64encode(json.dumps(
        {"u": user["user_id"], "n": user["name"]}).encode("utf-8")).decode("ascii").rstrip("=")
    sig = hmac.new(_cookie_secret().encode("utf-8"), payload.encode("ascii"),
                   hashlib.sha256).hexdigest()[:32]
    return payload + "." + sig


def _verify_login_cookie(token):
    try:
        payload, sig = str(token).rsplit(".", 1)
        expect = hmac.new(_cookie_secret().encode("utf-8"), payload.encode("ascii"),
                          hashlib.sha256).hexdigest()[:32]
        if not hmac.compare_digest(sig, expect):
            return None
        pad = "=" * (-len(payload) % 4)
        data = json.loads(base64.urlsafe_b64decode(payload + pad).decode("utf-8"))
        if data.get("u") and data.get("n"):
            return data
    except Exception:
        pass
    return None


def _get_cookie_manager():
    try:
        from extra_streamlit_components import CookieManager
        return CookieManager(key="af5373_cookie_mgr")
    except Exception:
        return None


def _read_cookie_login(cm):
    if cm is None:
        return None
    try:
        cookies = cm.get_all() or {}
    except Exception:
        return None
    token = cookies.get(COOKIE_NAME)
    if not token:
        return None
    return _verify_login_cookie(token)


# ---------------------------------------------------------------------------
# Small helpers
# ---------------------------------------------------------------------------
def _conn():
    return db.get_connection()


def _qp_value(key, default=None):
    val = st.query_params.get(key)
    if isinstance(val, list):
        val = val[0] if val else None
    return val if val not in (None, "") else default


def _go_to_exercise(lecture, ex_id):
    st.query_params["lecture"] = str(lecture)
    if ex_id:
        st.query_params["ex"] = str(ex_id)
    else:
        try:
            del st.query_params["ex"]
        except Exception:
            pass
    st.rerun()


def _flash(msg, kind="success"):
    st.session_state["flash"] = (kind, msg)


def _show_flash():
    f = st.session_state.pop("flash", None)
    if not f:
        return
    kind, msg = f
    if kind == "success":
        st.success(msg)
    elif kind == "info":
        st.info(msg)
    elif kind == "warning":
        st.warning(msg)
    else:
        st.error(msg)


def _option_map(options):
    opts = options or []
    labels = [f"{o.get('key')}. {o.get('text')}" for o in opts]
    mapping = {lab: str(o.get("key")) for lab, o in zip(labels, opts)}
    return opts, labels, mapping


def _student_option_map(options, user_id, ex_id):
    """Shuffled option list for a student: deterministic per (student, exercise), display letters A/B/C/..."""
    opts = list(options or [])
    seed = int(hashlib.md5(f"{user_id}|{ex_id}".encode("utf-8")).hexdigest()[:8], 16)
    random.Random(seed).shuffle(opts)
    letters = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
    labels = [f"{letters[i] if i < len(letters) else i + 1}. {o.get('text')}"
              for i, o in enumerate(opts)]
    mapping = {lab: str(o.get("key")) for lab, o in zip(labels, opts)}
    return opts, labels, mapping


def _option_label(options, key):
    for o in options or []:
        if str(o.get("key")) == str(key):
            return f"{o.get('key')}. {o.get('text')}"
    return str(key)


def _render_question_block(ex, expanded=True, title="📄 Question (shown to students)"):
    with st.expander(title, expanded=expanded):
        st.markdown(f"**{ex.get('question', '')}**")
        items = ex.get("items") or []
        if items and ex.get("qtype") in ("tf_multi", "matching", "multi_text"):
            for it in items:
                st.markdown(f"- {it}")
        opts = ex.get("options") or []
        if opts and ex.get("qtype") in ("mcq", "multi", "matching", "dropdown"):
            for o in opts:
                st.markdown(f"- **{o.get('key')}.** {o.get('text')}")
        if ex.get("reference_answer"):
            st.markdown("**✅ Reference answer:**")
            st.success(ex.get("reference_answer"))


def _status_label(status):
    return {
        "waiting": "Waiting for teacher (waiting)",
        "called": "Called by teacher (called)",
        "awarded": "Awarded for open answer (awarded)",
        "skipped": "Skipped (skipped)",
    }.get(status, status)


def _session_user(u):
    return {"user_id": u["user_id"], "name": u["name"], "role": u["role"],
            "is_test": int(u.get("is_test", 0) or 0),
            "salutation": u.get("salutation"), "program": u.get("program"),
            "email": u.get("email")}


def _display_name(u):
    sal = str(u.get("salutation") or "").strip()
    return f"{sal} {u.get('name', '')}".strip()


# ---------------------------------------------------------------------------
# Student: answer widgets + submit
# ---------------------------------------------------------------------------
def _index_of_key(labels, mapping, key):
    for lab, k in mapping.items():
        if str(k) == str(key):
            return labels.index(lab)
    return None


def _render_answer_widgets(exercise, user_id, existing_answer=None):
    """Render question inputs (prefilled from existing_answer if given) -> (answer, is_valid)."""
    ex_id = exercise["ex_id"]
    qtype = exercise.get("qtype", "text")
    options = exercise.get("options") or []
    items = exercise.get("items") or []
    ans = existing_answer

    if qtype == "mcq":
        _, labels, mapping = _student_option_map(options, user_id, ex_id)
        idx = _index_of_key(labels, mapping, ans) if isinstance(ans, str) else None
        choice = st.radio("Choose one:", labels, index=idx,
                          key=f"ans_mcq_{ex_id}_{user_id}")
        return (mapping.get(choice) if choice else None), choice is not None

    if qtype == "multi":
        existing_keys = {str(k) for k in ans} if isinstance(ans, list) else set()
        chosen = []
        shuffled_opts, labels, _ = _student_option_map(options, user_id, ex_id)
        for o, lab in zip(shuffled_opts, labels):
            key = str(o.get("key"))
            checked = st.checkbox(f"**{lab}**",
                                  value=(key in existing_keys),
                                  key=f"ans_multi_{ex_id}_{user_id}_{key}")
            if checked:
                chosen.append(key)
        return chosen, len(chosen) > 0

    if qtype == "dropdown":
        _, labels, mapping = _student_option_map(options, user_id, ex_id)
        idx = _index_of_key(labels, mapping, ans) if isinstance(ans, str) else None
        choice = st.radio("Choose one:", labels, index=idx, horizontal=True,
                          key=f"ans_dd_{ex_id}_{user_id}")
        return (mapping.get(choice) if choice else None), choice is not None

    if qtype == "tf_multi":
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        for i, item in enumerate(items):
            cur = existing[i] if i < len(existing) else None
            idx = 0 if cur is True else (1 if cur is False else None)
            v = st.radio(item, ["True", "False"], index=idx, horizontal=True,
                         key=f"ans_tf_{ex_id}_{user_id}_{i}")
            if v is None:
                valid = False
                answers.append(None)
            else:
                answers.append(v == "True")
        return answers, valid

    if qtype == "matching":
        shuffled_opts, labels, mapping = _student_option_map(options, user_id, ex_id)
        options = shuffled_opts
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        horizontal = (len(options) <= 4 and
                      all(len(str(o.get("text", ""))) <= 18 for o in options))
        for i, item in enumerate(items):
            cur_key = existing[i] if i < len(existing) else None
            idx = _index_of_key(labels, mapping, cur_key) if cur_key is not None else None
            choice = st.radio(item, labels, index=idx, horizontal=horizontal,
                              key=f"ans_match_{ex_id}_{user_id}_{i}")
            if not choice:
                valid = False
                answers.append(None)
            else:
                answers.append(mapping[choice])
        return answers, valid

    if qtype == "text":
        val = ans if isinstance(ans, str) else ""
        text = st.text_area("Your answer:", value=val, key=f"ans_text_{ex_id}_{user_id}")
        txt = (text or "").strip()
        return txt, len(txt) > 0

    if qtype == "multi_text":
        existing = ans if isinstance(ans, list) else []
        answers = []
        valid = True
        for i, item in enumerate(items):
            val = existing[i] if i < len(existing) and isinstance(existing[i], str) else ""
            text = st.text_area(item, value=val, key=f"ans_mtext_{ex_id}_{user_id}_{i}")
            txt = (text or "").strip()
            if not txt:
                valid = False
            answers.append(txt)
        return answers, valid

    val = ans if isinstance(ans, str) else ""
    text = st.text_area("Your answer:", value=val, key=f"ans_generic_{ex_id}_{user_id}")
    txt = (text or "").strip()
    return txt, len(txt) > 0


def _render_student_points(user):
    conn = _conn()
    try:
        total = db.get_total_points(conn, user["user_id"])
        events = db.get_point_events(conn, user["user_id"])
        summary = db.points_summary(conn, include_test=True)
        row = next((r for r in summary if r["user_id"] == user["user_id"]), None)
    finally:
        conn.close()

    st.markdown("### 🌱 My ESG Impact Garden — total points & mini garden card")
    c1, c2 = st.columns([1.0, 1.1])
    with c1:
        st.metric("Total points (trees planted)", total)
        if row:
            bd = pd.DataFrame([
                {"Source": "QR submission", "Points": row["submit_points"]},
                {"Source": "Correct bonus", "Points": row["correct_bonus_points"]},
                {"Source": "Open answer", "Points": row["open_answer_points"]},
                {"Source": "Raise hand", "Points": row.get("raise_hand_points", 0)},
                {"Source": "Adjustment / deduction", "Points": row["other_points"]},
            ])
            st.dataframe(bd, hide_index=True, width="stretch")
            st.caption(f"Answered: {row['n_responses']} | Correct: {row['n_correct']}")
        if events:
            ev_df = pd.DataFrame(events)[["created_at", "ex_id", "points", "reason", "note", "awarded_by"]]
            with st.expander("Point history"):
                st.dataframe(ev_df, hide_index=True, width="stretch")
    with c2:
        st.caption("Your ESG garden card — each point plants one tree.")
        st.image(render_garden_card(total, user["user_id"]), width=420)
        st.caption(f"ID: {user['user_id']} · ESG trees planted: **{total}** (uncapped)")


def _render_exercise(user, ex_id):
    conn = _conn()
    try:
        ex = db.get_exercise(conn, ex_id)
        if not ex:
            st.error(f"Exercise {ex_id} not found.")
            return
        uid = user["user_id"]
        is_test_role = (str(user.get("role", "")) == "test_student") or (int(user.get("is_test") or 0) == 1)
        active = bool(int(ex.get("active", 0)))

        c_back, c_ref, _sp = st.columns([1.35, 1.0, 4.0])
        if c_back.button("← Back to question list", key=f"back_{ex_id}"):
            _go_to_exercise(ex.get("lecture", config.DEFAULT_LECTURE), None)
        if c_ref.button("🔄 Refresh", key=f"refresh_{ex_id}"):
            st.rerun()

        st.markdown(f"### Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}")
        st.markdown("##### 📄 Question")
        st.info(ex["question"])
        _show_flash()

        # Only poll for "called" alert if this student has a waiting raised hand
        hr = db.get_hand_raise(conn, ex_id, uid)
        if hr and hr.get("status") in ("waiting", "called"):
            _student_call_alert(ex_id, uid)

        # ---------------- Raise hand (Neon only — fast) ----------------
        if hr or active:
            st.markdown("#### ✋ Raise hand")
            if hr:
                msg = (f"You raised your hand: **#{hr['raise_order']}** ({hr['raised_at']}) — "
                       f"{_status_label(hr['status'])}")
                if hr["status"] == "waiting":
                    st.success(msg + ". Please wait for the teacher/TA to call on you.")
                elif hr["status"] == "awarded":
                    st.success(msg + " — awarded for open answer.")
                else:
                    st.info(msg)
            elif int(ex.get("raise_hand_open", 1)):
                if st.button("✋ Raise hand", key=f"raise_{ex_id}_{uid}", type="primary"):
                    try:
                        db.raise_hand(conn, ex_id, user)
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
            else:
                st.info("Raise-hand is closed by the teacher for this question.")

        # ---------------- Answer form (Neon only — fast) ----------------
        st.markdown("#### ✍️ Your answer")
        resp = db.get_response(conn, ex_id, uid)
        existing_answer = None
        if resp and resp.get("answer_json"):
            try:
                existing_answer = json.loads(resp["answer_json"])
            except Exception:
                existing_answer = None

        answer, valid = _render_answer_widgets(ex, uid, existing_answer=existing_answer)
        notes_val = st.text_area(
            "Optional notes",
            value=(resp.get("notes") or "") if resp else "",
            key=f"notes_{ex_id}_{uid}",
            help="Take notes from the class discussion / your own explanation. Notes are saved "
                 "with your answer and shown in your review.")

        if resp is None and not active:
            st.info("This question is not open for submission yet. You can read the question and "
                    "prepare your answer; the Submit button will appear once the teacher opens it.")
        else:
            if resp is None:
                submit_label = "Submit answer"
            else:
                submit_label = ("Submit / Update answer (TEST)" if is_test_role
                                else "Update answer")
            if st.button(submit_label, key=f"submit_{ex_id}_{uid}", type="primary"):
                if not valid:
                    st.warning("Please provide your answer before submitting.")
                else:
                    try:
                        res = db.submit_response(conn, ex_id, user, answer, notes=notes_val)
                        if res.get("updated"):
                            _flash("✅ Answer updated.", "success")
                        else:
                            _flash("✅ Answer submitted.", "success")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

        # ---------------- Report issue ----------------
        with st.expander("⚠️ Report an issue to TA"):
            category = st.selectbox(
                "Issue type:",
                ["Question/option error", "Submission problem",
                 "Missing/wrong points", "Other"],
                key=f"iss_cat_{ex_id}_{uid}")
            message = st.text_area("Details:", key=f"iss_msg_{ex_id}_{uid}")
            if st.button("Send to TA", key=f"iss_btn_{ex_id}_{uid}"):
                if not message.strip():
                    st.warning("Please write details.")
                else:
                    db.create_issue(conn, user, category, message.strip(), ex_id=ex_id)
                    st.success("Sent. The teacher will approve it first, then the TA will handle it.")
            mine = [i for i in db.list_issues(conn, include_test=True)
                    if i["user_id"] == uid]
            if mine:
                st.caption("My issues:")
                st.dataframe(pd.DataFrame(mine)[["created_at", "ex_id", "category", "status", "resolution"]],
                             hide_index=True, width="stretch")
    finally:
        conn.close()


def _render_student_review(user):
    conn = _conn()
    try:
        uid = user["user_id"]
        rows = db.get_student_responses(conn, uid)
        st.markdown("### 📚 My answers & review")
        if not rows:
            st.info("You have not submitted any answers yet. Submitted answers and notes "
                    "will appear here and can be reviewed at any time.")
            return
        st.caption("Review the questions, your selected answers, your optional notes, and points.")
        for r in rows:
            ex = db.get_exercise(conn, r["ex_id"])
            result_txt = ("✅ Correct" if r.get("is_correct") == 1
                          else "❌ Incorrect" if r.get("is_correct") == 0
                          else "⏳ Pending / open question")
            label = (f"Lecture {r.get('lecture', '')} · Exercise {r['ex_id']} — {r.get('title', '')} "
                     f"| {r.get('total_points', 0)} pts | {str(r.get('submitted_at', ''))[:16]}")
            with st.expander(label):
                if ex:
                    st.markdown(f"**Question:** {ex.get('question', '')}")
                    if ex.get("items") and ex.get("qtype") in ("tf_multi", "matching", "multi_text"):
                        for it in ex["items"]:
                            st.markdown(f"- {it}")
                    if ex.get("options") and ex.get("qtype") in ("mcq", "multi", "matching", "dropdown"):
                        st.markdown("Options:")
                        for o in ex["options"]:
                            st.markdown(f"  - {o.get('key')}. {o.get('text')}")
                st.markdown(f"**Your answer:** {r.get('answer_text') or '(no text answer)'}")
                if (r.get("notes") or "").strip():
                    st.markdown(f"**My notes:** {r['notes']}")
                st.markdown(f"**Result:** {result_txt} | **Points:** {r.get('total_points', 0)} "
                            f"(participation {r.get('base_points', 0)} + bonus {r.get('bonus_points', 0)})")
    finally:
        conn.close()


def _render_student_issues(user):
    conn = _conn()
    try:
        uid = user["user_id"]
        exercises = db.list_exercises(conn)
        st.markdown("### 💬 Contact TA")
        st.caption("Ask the TA about a question, a submission problem, missing points, or anything "
                   "else. The TA replies here; when the issue is resolved, its status becomes **Settled**.")
        with st.form(key=f"new_issue_form_{uid}"):
            cat = st.selectbox("Issue type",
                               ["Question/answer issue", "Submission problem",
                                "Missing/wrong points", "Other"],
                               key=f"stu_iss_cat_{uid}")
            ex_options = ["General / not about a specific question"] + [
                f"{e['ex_id']} — {e['title']}" for e in exercises]
            ex_choice = st.selectbox("Related question (optional)", ex_options,
                                     key=f"stu_iss_ex_{uid}")
            msg = st.text_area("Message to TA", key=f"stu_iss_msg_{uid}")
            sent = st.form_submit_button("📨 Send to TA", type="primary")
        if sent:
            if not msg.strip():
                st.warning("Please write your message.")
            else:
                ex_id = None
                if ex_choice != ex_options[0]:
                    ex_id = ex_choice.split(" — ")[0].strip()
                db.create_issue(conn, user, cat, msg.strip(), ex_id=ex_id)
                _flash("Message sent to TA. You will see the reply here.", "success")
                st.rerun()

        issues = [i for i in db.list_issues(conn, include_test=True) if i["user_id"] == uid]
        if not issues:
            st.info("You have no messages yet.")
            return
        st.markdown(f"**My messages with TA ({len(issues)})**")
        for iss in issues:
            status_lbl = _issue_status_label(iss.get("status"))
            ex_lbl = f"Exercise {iss['ex_id']}" if iss.get("ex_id") else "General"
            label = (f"{status_lbl}  |  #{iss['issue_id']}  |  {iss['category']}  |  {ex_lbl}  |  "
                     f"{str(iss.get('updated_at') or iss.get('created_at'))[:16].replace('T', ' ')}")
            with st.expander(label, expanded=(str(iss.get("status")).lower() in ("pending", "open", "approved"))):
                msgs = db.get_issue_messages(conn, iss["issue_id"])
                if msgs:
                    for m in msgs:
                        who = ("🧑‍🎓 You" if m["sender_role"] == "student"
                               else ("👨‍🏫 Teacher" if m["sender_role"] == "teacher" else "👨‍🏫 TA"))
                        st.markdown(f"**{who}** · {str(m['created_at'])[:16].replace('T', ' ')}")
                        st.markdown(f"> {m['message']}")
                else:
                    st.markdown(f"**🧑‍🎓 You**: {iss.get('message', '')}")
                    if iss.get("ta_reply"):
                        st.markdown(f"**👨‍🏫 TA**: {iss['ta_reply']}")
                if iss.get("status") in ("resolved", "settled"):
                    st.caption(f"Settled at {iss.get('resolved_at') or iss.get('updated_at') or ''}. "
                               "If you still need help, send a new message above.")
                elif str(iss.get("status")).lower() in ("pending", "open"):
                    st.caption("⏳ Waiting for the teacher to approve this issue. After approval, "
                               "the TA can reply/settle and adjust points.")
                else:
                    follow = st.text_area("Add a reply / more details",
                                          key=f"stu_follow_{iss['issue_id']}")
                    if st.button("Send follow-up", key=f"stu_follow_btn_{iss['issue_id']}"):
                        if follow.strip():
                            db.add_issue_message(conn, iss["issue_id"], "student", uid,
                                                 user["name"], follow.strip())
                            _flash("Follow-up sent to TA.")
                            st.rerun()
                        else:
                            st.warning("Please write a message.")
    finally:
        conn.close()


def _top5_cards_html(rows):
    """Pretty Top-5 ranking cards showing ONLY Student ID + total points (no names)."""
    medals = ["🥇", "🥈", "🥉", "4th", "5th"]
    row_bg = ["linear-gradient(90deg,#FFF8E1,#FFFFFF)", "linear-gradient(90deg,#F1F5F9,#FFFFFF)",
              "linear-gradient(90deg,#FBE9E7,#FFFFFF)", "#FFFFFF", "#FFFFFF"]
    row_border = ["#F2C94C", "#B0BEC5", "#D7A08A", "#D6E8D2", "#D6E8D2"]
    items = []
    for i, r in enumerate(rows[:5]):
        sid = str(r["user_id"])
        pts = int(r.get("total_points", 0))
        items.append(f"""
        <div style="display:flex;align-items:center;gap:14px;padding:10px 14px;margin:6px 0;
                    background:{row_bg[i]};border:1px solid {row_border[i]};border-radius:12px;
                    box-shadow:0 1px 3px rgba(20,70,25,0.06);">
          <div style="width:46px;text-align:center;font-size:22px;font-weight:800;color:#1B5E20;">{medals[i]}</div>
          <div style="flex:1;font-family:Consolas,Menlo,monospace;font-size:18px;font-weight:800;
                      color:#1B3A1B;letter-spacing:0.4px;">{sid}</div>
          <div style="font-size:15px;font-weight:700;color:#2E7D32;white-space:nowrap;">{pts} pts 🌳</div>
        </div>
        """)
    return "".join(items)


def _render_program_leaderboard(conn, include_test=False):
    rows = [r for r in db.points_summary(conn, include_test=include_test)
            if str(r.get("role", "")) == "student"]
    if not rows:
        st.info("No student records yet.")
        return
    for r in rows:
        r["program_clean"] = (str(r.get("program") or "").strip().upper() or "Not specified")
    # ---- Overall Top 5 ----
    st.markdown("#### 🏆 Overall Top 5 ESG Gardeners")
    top5 = sorted(rows, key=lambda r: (-int(r.get("total_points", 0)), r["user_id"]))[:5]
    if hasattr(st, "html"):
        st.html(f'<div style="margin-bottom:10px;">{_top5_cards_html(top5)}</div>')
    else:
        st.markdown(_top5_cards_html(top5), unsafe_allow_html=True)

    # ---- Program performance summary ----
    st.markdown("#### 📊 Program performance summary")
    prog_rows = []
    programs = sorted({r["program_clean"] for r in rows})
    for prog in programs:
        sub = [r for r in rows if r["program_clean"] == prog]
        pts = [int(r.get("total_points", 0)) for r in sub]
        prog_rows.append({
            "Program": prog,
            "Students": len(sub),
            "Total points": sum(pts),
            "Average points": round(float(np.mean(pts)), 2) if pts else 0,
            "Median points": round(float(np.median(pts)), 2) if pts else 0,
            "Max points": max(pts) if pts else 0,
            "Answers submitted": sum(int(r.get("n_responses", 0)) for r in sub),
        })
    prog_df = pd.DataFrame(prog_rows).sort_values("Average points", ascending=False)
    st.dataframe(prog_df, hide_index=True, width="stretch")
    if len(prog_df):
        chart_df = prog_df.set_index("Program")[["Average points"]]
        st.bar_chart(chart_df)

    # ---- Top 5 students by program ----
    st.markdown("#### 🥇 Top 5 students by program")
    for prog in programs:
        sub = sorted([r for r in rows if r["program_clean"] == prog],
                     key=lambda r: (-int(r.get("total_points", 0)), r["user_id"]))[:5]
        st.markdown(f"**{prog}**")
        if not sub:
            st.caption("No students.")
            continue
        if hasattr(st, "html"):
            st.html(f'<div style="margin-bottom:8px;">{_top5_cards_html(sub)}</div>')
        else:
            st.markdown(_top5_cards_html(sub), unsafe_allow_html=True)


def _add_back_to_top():
    """Inject a floating 'Back to top' button into the Streamlit page (all pages)."""
    components.html(
        """
        <script>
        (function () {
          try {
            var p = window.parent;
            var doc = p.document;
            if (!doc || doc.getElementById('af5373-backtop')) return;
            var btn = doc.createElement('button');
            btn.id = 'af5373-backtop';
            btn.type = 'button';
            btn.innerHTML = '⬆ Back to top';
            btn.style.cssText = 'position:fixed;right:18px;bottom:72px;z-index:99999;'
              + 'padding:9px 15px;border-radius:22px;border:1px solid #b9c8db;'
              + 'background:#1f3864;color:#ffffff;font-size:13px;font-weight:600;'
              + 'cursor:pointer;box-shadow:0 2px 8px rgba(0,0,0,0.25);opacity:0.92;';
            btn.onmouseenter = function () { btn.style.opacity = '1'; };
            btn.onmouseleave = function () { btn.style.opacity = '0.92'; };
            btn.onclick = function () {
              try { p.scrollTo({top: 0, behavior: 'smooth'}); } catch (e) { p.scrollTo(0, 0); }
              var sels = ['[data-testid="stAppViewContainer"]', '[data-testid="stMain"]',
                          'section.main', 'main'];
              for (var i = 0; i < sels.length; i++) {
                var el = doc.querySelector(sels[i]);
                if (el && el.scrollTo) {
                  try { el.scrollTo({top: 0, behavior: 'smooth'}); } catch (e) { el.scrollTop = 0; }
                }
              }
              try {
                doc.scrollingElement.scrollTop = 0;
                doc.documentElement.scrollTop = 0;
                doc.body.scrollTop = 0;
              } catch (e) {}
            };
            doc.body.appendChild(btn);
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


def _render_program_leaderboard_tab(user):
    conn = _conn()
    try:
        st.markdown("### 🏆 Program Leaderboard")
        st.caption("Summary of performance by program, with the top 5 students (Student ID + total points). "
                   "Total points are uncapped and equal the number of trees on each student's garden card.")
        _render_program_leaderboard(conn, include_test=False)
    finally:
        conn.close()


def _render_student_profile(user):
    conn = _conn()
    try:
        u = db.get_user(conn, user["user_id"]) or user
    finally:
        conn.close()
    st.markdown("### 👤 My information")
    st.caption("Your profile is used for class records (attendance, participation, grade book).")
    c1, c2 = st.columns(2)
    c1.text_input("Student ID", value=u.get("user_id", ""), disabled=True,
                  key=f"prof_id_{user['user_id']}")
    c2.text_input("Name", value=u.get("name", ""), disabled=True,
                  key=f"prof_name_{user['user_id']}")
    sal_options = ["Mr.", "Ms."]
    cur_sal = u.get("salutation") if u.get("salutation") in sal_options else None
    sal = c1.selectbox("Salutation (Mr. / Ms.)", sal_options,
                       index=(sal_options.index(cur_sal) if cur_sal else None),
                       key=f"prof_sal_{user['user_id']}")
    prog_options = ["MOF", "MAFA"]
    cur_prog = u.get("program")
    if cur_prog and cur_prog not in prog_options:
        prog_options.append(cur_prog)
    prog = c2.selectbox("Program", prog_options,
                        index=(prog_options.index(cur_prog) if cur_prog in prog_options else None),
                        key=f"prof_prog_{user['user_id']}")
    email = st.text_input("Email", value=u.get("email") or "",
                          key=f"prof_email_{user['user_id']}")
    if st.button("💾 Save my information", type="primary", key=f"prof_save_{user['user_id']}"):
        if not sal or not prog:
            st.warning("Please select Salutation and Program.")
        else:
            conn = _conn()
            try:
                updated = db.update_student_profile(conn, user["user_id"], salutation=sal,
                                                    program=prog, email=email)
            finally:
                conn.close()
            st.session_state.user.update({"salutation": updated.get("salutation"),
                                          "program": updated.get("program"),
                                          "email": updated.get("email")})
            _flash("Your information has been updated.")
            st.rerun()


def _render_student_home(user, lecture):
    conn = _conn()
    try:
        exs = db.list_exercises(conn)
        st.markdown("### 🌿 ESG Class Questions")
        st.caption("Choose a lecture block below, then click any question to open it. You can read "
                   "any question at any time; submitting an answer is enabled only after the teacher "
                   "opens that question for the class.")
        if not exs:
            st.info("No questions yet.")
            return
        groups = {}
        for ex in exs:
            lec_key = str(ex.get("lecture") if ex.get("lecture") is not None else "")
            groups.setdefault(lec_key, []).append(ex)

        def _lec_sort(k):
            return (0, int(k), k) if str(k).strip().isdigit() else (1, 0, str(k))

        lectures = sorted(groups.keys(), key=_lec_sort)
        for idx, lec in enumerate(lectures):
            gex = groups[lec]
            label = (f"🌿 Lecture {lec}  —  {len(gex)} ESG question"
                     f"{'s' if len(gex) != 1 else ''}")
            with st.expander(label, expanded=(idx == 0)):
                if not gex:
                    st.caption("No questions.")
                    continue
                for ex in gex:
                    resp = db.get_response(conn, ex["ex_id"], user["user_id"])
                    active = bool(int(ex.get("active", 0)))
                    status = ("✅ Submitted" if resp else
                              ("🟢 Open for submission" if active else "⚪ View only — not open yet"))
                    c1, c2, c3 = st.columns([5.2, 2.0, 1.0])
                    c1.markdown(f"**Exercise {ex['ex_id']} — {ex['title']}**")
                    c1.caption((ex.get("question") or "")[:160])
                    c2.write(status)
                    if c3.button("Open", key=f"open_ex_{ex['ex_id']}"):
                        _go_to_exercise(ex.get("lecture", config.DEFAULT_LECTURE), ex["ex_id"])
    finally:
        conn.close()


def _install_sound_unlock():
    """Unlock browser audio on the student's first tap/click so the Call chime can play later."""
    components.html(
        """
        <script>
        (function () {
          try {
            var P = window.parent;
            if (!P || P.__af5373AudioUnlockInstalled) return;
            P.__af5373AudioUnlockInstalled = true;
            function unlock() {
              try {
                var AC = P.AudioContext || P.webkitAudioContext;
                if (!AC) return;
                if (!P.__af5373AudioCtx) { P.__af5373AudioCtx = new AC(); }
                if (P.__af5373AudioCtx.state === "suspended") { P.__af5373AudioCtx.resume(); }
              } catch (e) {}
            }
            ["pointerdown", "click", "touchstart", "keydown"].forEach(function (ev) {
              P.document.addEventListener(ev, unlock, {capture: true, passive: true});
            });
            unlock();
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


def _play_call_sound():
    """Play a short 3-note chime (and vibrate on phones) when a student is called."""
    components.html(
        """
        <script>
        (function () {
          try {
            var P = window.parent;
            var AC = P.AudioContext || P.webkitAudioContext;
            if (AC) {
              var ctx = P.__af5373AudioCtx || (P.__af5373AudioCtx = new AC());
              if (ctx.state === "suspended") { try { ctx.resume(); } catch (e) {} }
              var notes = [880, 1046.5, 1318.5];
              var start = ctx.currentTime + 0.03;
              notes.forEach(function (freq, i) {
                var t = start + i * 0.22;
                var osc = ctx.createOscillator();
                var gain = ctx.createGain();
                osc.type = "sine";
                osc.frequency.value = freq;
                gain.gain.setValueAtTime(0.0001, t);
                gain.gain.exponentialRampToValueAtTime(0.35, t + 0.025);
                gain.gain.exponentialRampToValueAtTime(0.0001, t + 0.20);
                osc.connect(gain);
                gain.connect(ctx.destination);
                osc.start(t);
                osc.stop(t + 0.22);
              });
            }
            try {
              if (P.navigator && P.navigator.vibrate) { P.navigator.vibrate([350, 150, 350]); }
            } catch (e) {}
          } catch (e) {}
        })();
        </script>
        """,
        height=0, width=0, scrolling=False)


@st.fragment(run_every="1s")
def _student_call_alert(ex_id, user_id):
    """Flash an alert and play a chime on the student's screen when the teacher presses Call."""
    conn = _conn()
    try:
        hr = db.get_hand_raise(conn, ex_id, user_id)
    finally:
        conn.close()
    sound_key = f"call_sound_played_{ex_id}_{user_id}"
    if hr and hr.get("status") == "called":
        st.markdown(
            """
            <style>
            @keyframes af5373callflash {
              0%, 100% { background: #ffeb3b; color: #7a1f1f; border-color: #e0a800; }
              50% { background: #d93025; color: #ffffff; border-color: #d93025; }
            }
            </style>
            <div style="animation: af5373callflash 0.7s infinite; padding: 14px 18px;
                        border: 2px solid #d93025; border-radius: 10px; text-align: center;
                        font-size: 20px; font-weight: bold; margin: 8px 0;">
              🔔 You have been called by the teacher! Please answer now.
            </div>
            """,
            unsafe_allow_html=True)
        if not st.session_state.get(sound_key):
            _play_call_sound()
            st.session_state[sound_key] = True
    else:
        st.session_state[sound_key] = False


# ---------------------------------------------------------------------------
# Staff: live raise-hand queue (auto-refresh fragment)
# ---------------------------------------------------------------------------
@st.fragment(run_every="1s")
def _queue_fragment(ex_id, staff_id, staff_role):
    conn = _conn()
    try:
        queue = db.get_queue(conn, ex_id, include_test=True)
    finally:
        conn.close()

    waiting = [q for q in queue if q["status"] == "waiting"]
    if waiting:
        first = waiting[0]
        tag = " 🧪(TEST)" if first["is_test"] else ""
        st.success(f"👉 Current first hand: **{first['student_name']}** "
                   f"({first['user_id']}){tag} — raise #{first['raise_order']} — {first['raised_at']}")
    else:
        st.info("No waiting hands.")

    st.caption(f"Raises: {len(queue)}")
    if not queue:
        st.write("—")
        return

    for q in queue[:40]:
        c1, c2, c3, c4, c5, c6, c7 = st.columns([0.5, 2.3, 0.9, 1.5, 1.2, 1.0, 1.1])
        c1.write(f"**#{q['raise_order']}**")
        tag = " 🧪TEST" if q["is_test"] else ""
        c2.write(f"{q['student_name']}{tag}\n\n`{q['user_id']}`")
        c3.write(_status_label(q["status"]).split(" ")[0])
        c4.write(q["raised_at"][11:23] if q["raised_at"] else "")
        st_key = f"q_{q['raise_id']}"
        if q["status"] == "waiting":
            if c5.button("Call", key=f"call_{st_key}", type="primary"):
                conn = _conn()
                try:
                    db.update_raise_status(conn, q["raise_id"], "called")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        elif q["status"] == "called":
            c5.write("Called ✓")
        elif q["status"] == "awarded":
            c5.write("Awarded ✓")
        elif q["status"] == "skipped":
            c5.write("Skipped")
        else:
            c5.write("—")
        if q["status"] != "awarded":
            if c6.button("Award +2", key=f"award_{st_key}", type="primary"):
                conn = _conn()
                try:
                    db.update_raise_status(
                        conn, q["raise_id"], "awarded", awarded_by=staff_id,
                        points=config.OPEN_ANSWER_POINTS,
                        note=f"Open answer in class ({ex_id})")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        else:
            c6.write(f"+{q['awarded_points']} ✓")
        if q["status"] in ("waiting", "called"):
            if c7.button("Skip", key=f"skip_{st_key}"):
                conn = _conn()
                try:
                    db.update_raise_status(conn, q["raise_id"], "skipped")
                finally:
                    conn.close()
                st.rerun(scope="fragment")
        elif q["status"] == "awarded":
            c7.write(f"by TA")
        else:
            c7.write("")


# ---------------------------------------------------------------------------
# Staff pages
# ---------------------------------------------------------------------------
def _lecture_exercise_selector(conn, key_prefix="sel"):
    exercises = db.list_exercises(conn)
    if not exercises:
        st.warning("No exercises loaded. Run init_db.py first.")
        return None, None
    lectures = sorted({str(e["lecture"]) for e in exercises})
    lecture = st.selectbox("Lecture", lectures, key=f"{key_prefix}_lecture")
    exs = [e for e in exercises if str(e["lecture"]) == str(lecture)]
    labels = [f"{e['ex_id']} — {e['title']}" for e in exs]
    idx = st.selectbox("Exercise", range(len(exs)), format_func=lambda i: labels[i],
                       key=f"{key_prefix}_exercise") if exs else None
    if idx is None:
        return lecture, None
    return lecture, exs[idx]["ex_id"]


def _page_live_queue(staff):
    st.header("✋ Live Raise-hand Queue")
    conn = _conn()
    try:
        lecture, ex_id = _lecture_exercise_selector(conn, key_prefix="queue")
        if not ex_id:
            return
        ex = db.get_exercise(conn, ex_id)
        c1, c2, c3 = st.columns([4.2, 1.3, 1.2])
        c1.markdown(f"**Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}**")
        is_open = bool(int(ex.get("active", 0)))
        if is_open:
            c2.success("🔓 OPEN — visible to students")
            if c3.button("🔒 Close question", key=f"close_q_{ex_id}"):
                db.set_exercise_open(conn, ex_id, False)
                st.rerun()
        else:
            c2.warning("🔒 CLOSED — hidden from students")
            if c3.button("🔓 Open question", key=f"open_q_{ex_id}", type="primary"):
                db.set_exercise_open(conn, ex_id, True)
                st.rerun()
        open_now = bool(int(ex.get("raise_hand_open", 1)))
        c_rh, c_all, c_clear = st.columns([2, 2, 2.4])
        new_open = c_rh.checkbox("Raise hand OPEN", value=open_now,
                                 key=f"rh_open_{ex_id}", disabled=not is_open)
        if is_open and new_open != open_now:
            db.set_exercise_flag(conn, ex_id, "raise_hand_open", new_open)
            st.rerun()
        if c_all.button("🔒 Close ALL exercises (this lecture)", key=f"close_all_{lecture}"):
            db.close_all_exercises(conn, lecture)
            _flash(f"Closed all exercises for Lecture {lecture}.", "info")
            st.rerun()
        if c_clear.button("🔄 Clear ALL raise hands (reset queue)",
                          key=f"clear_raises_{ex_id}"):
            db.clear_hand_raises(conn, ex_id)
            _flash(f"All raise-hand records cleared for Exercise {ex_id}. "
                    "Students can raise their hands again.", "info")
            st.rerun()
        _render_question_block(ex, expanded=True)
    finally:
        conn.close()

    st.caption("Step 1: click Open question so students can see the question, raise hand and submit answers; click Close question when done."
               "Close ALL closes every exercise in this lecture.\n"
               "Auto-refresh ~1s. After scanning, students tap Raise hand; "
               "the teacher calls students in queue order and presses Award +2 after a good open answer.")
    with st.expander("🧪 Testing student data"):
        st.write("Remove ALL data of the testing student (TEST001) — responses, hand raises, points and issues — in one click.")
        if st.button("🧹 Clear all TEST student data", key=f"clear_test_queue_{lecture}"):
            conn2 = _conn()
            try:
                db.clear_test_data(conn2)
            finally:
                conn2.close()
            _flash("All TEST student data cleared.", "info")
            st.rerun()
    _queue_fragment(ex_id, staff["user_id"], staff["role"])


def _page_responses(staff):
    st.header("📝 Responses")
    conn = _conn()
    try:
        lecture, ex_id = _lecture_exercise_selector(conn, key_prefix="resp")
        if not ex_id:
            return
        ex = db.get_exercise(conn, ex_id)
        include_test = st.checkbox("Include testing student data", value=False,
                                   key=f"incl_test_resp_{ex_id}")
        rows = db.list_responses(conn, ex_id, include_test=include_test)
        st.markdown(f"**Lecture {ex['lecture']} · Exercise {ex['ex_id']} — {ex['title']}**")
        st.caption(f"Responses: {len(rows)} | Question type: {ex['qtype']} | "
                   f"Participation: {ex['points_participation']} | Correct bonus: {ex['points_correct_bonus']}")
        _render_question_block(ex, expanded=True)
        with st.expander("✅ Reference answer, answer key & grading note", expanded=True):
            if ex.get("reference_answer"):
                st.markdown("**Reference answer:**")
                st.success(ex.get("reference_answer"))
            if ex.get("correct") is not None and ex.get("qtype") not in ("text", "multi_text"):
                st.write("Correct key:", ex.get("correct"))
            st.markdown(f"**Grading note:** {ex.get('grading_note') or '—'}")

        if rows:
            df = pd.DataFrame(rows)
            cols = ["submitted_at", "user_id", "student_name", "answer_text", "notes",
                    "is_correct", "base_points", "bonus_points", "total_points", "is_test"]
            show = df[cols]
            st.dataframe(show, hide_index=True, width="stretch")

            if ex["qtype"] in ("mcq", "multi"):
                try:
                    parsed = [json.loads(r["answer_json"]) for r in rows]
                    if ex["qtype"] == "mcq":
                        counts = pd.Series(parsed).value_counts().sort_index()
                    else:
                        flat = []
                        for p in parsed:
                            flat.extend(p if isinstance(p, list) else [str(p)])
                        counts = pd.Series(flat).value_counts().sort_index()
                    opts = ex.get("options") or []
                    out = pd.DataFrame({"option": [str(k) for k in counts.index],
                                        "label": [_option_label(opts, k) for k in counts.index],
                                        "count": counts.values})
                    out["pct"] = (out["count"] / max(1, len(rows)) * 100).round(1)
                    st.markdown("**Answer distribution**")
                    st.dataframe(out, hide_index=True, width="stretch")
                except Exception:
                    pass

            # manual marking for text questions (or any not-yet-correct responses)
            pending = ([r for r in rows if r.get("is_correct") != 1]
                       if (ex.get("qtype") in ("text", "multi_text")
                           or int(ex.get("points_correct_bonus") or 0) > 0) else [])
            if pending:
                st.markdown("**Mark correct (+bonus) for text or open responses**")
                labels = {f"#{r['response_id']} | {r['user_id']} {r['student_name']} | {r['answer_text'][:60]}": r
                          for r in pending}
                choice = st.selectbox("Choose response", list(labels.keys()),
                                      key=f"mark_sel_{ex_id}")
                target = labels[choice]
                note = st.text_input("Note (optional)", key=f"mark_note_{ex_id}")
                if st.button("✅ Mark correct (+1 bonus)", key=f"mark_btn_{ex_id}"):
                    db.award_response_bonus(conn, target["response_id"], staff["user_id"],
                                            points=ex.get("points_correct_bonus", config.CORRECT_BONUS),
                                            note=note or f"Marked correct by {staff['user_id']}")
                    _flash(f"Added correct bonus to {target['student_name']} ({target['user_id']}).")
                    st.rerun()
        else:
            st.info("No responses yet.")
    finally:
        conn.close()


def _issue_status_label(status):
    s = str(status or "").lower()
    if s in ("resolved", "settled"):
        return "✅ Settled"
    if s == "approved":
        return "🟠 Approved — TA to process"
    if s in ("pending", "open"):
        return "⏳ Waiting teacher approval"
    return f"🟠 {status}"


def _issue_thread_block(conn, issue):
    msgs = db.get_issue_messages(conn, issue["issue_id"])
    if msgs:
        with st.expander("Conversation thread", expanded=True):
            for m in msgs:
                who = ("🧑‍🎓 Student" if m["sender_role"] == "student"
                       else ("👨‍🏫 Teacher" if m["sender_role"] == "teacher" else "👨‍🏫 TA"))
                st.markdown(f"**{who}** · {str(m['created_at'])[:16]}\n\n{m['message']}")


def _page_issues(staff):
    st.header("⚠️ Student Issues")
    conn = _conn()
    try:
        from datetime import date as _date
        include_test = st.checkbox("Include testing student issues", value=False,
                                   key="incl_test_issues")
        pending_issues = db.list_issues(conn, status=["pending", "open"],
                                        include_test=include_test)
        approved_issues = db.list_issues(conn, status="approved",
                                         include_test=include_test)
        all_issues = db.list_issues(conn, include_test=include_test)
        st.markdown(
            f"**⏳ Pending teacher approval: {len(pending_issues)}**  |  "
            f"**🟠 Approved (for TA to process): {len(approved_issues)}**  "
            f"<span style='color:#5b6b82;font-size:0.9em;'>Today: {_date.today():%d %b %Y} "
            f"— teacher approves first; TA can then reply/settle and adjust points.</span>",
            unsafe_allow_html=True)
        if all_issues:
            df_all = pd.DataFrame(all_issues)
            keep = ["issue_id", "updated_at", "created_at", "student_name", "user_id",
                    "lecture", "ex_id", "category", "message", "status", "approved_by",
                    "ta_reply"]
            for c in keep:
                if c not in df_all.columns:
                    df_all[c] = ""
            st.dataframe(df_all[keep], hide_index=True, width="stretch")

        # ================= PENDING TEACHER APPROVAL =================
        st.markdown(f"### ⏳ Pending teacher approval ({len(pending_issues)})")
        if pending_issues:
            if staff["role"] != "instructor":
                st.info("These issues are waiting for the teacher's approval. TA can only reply / "
                        "settle / adjust points after the teacher approves an issue.")
                for p_iss in pending_issues:
                    st.markdown(f"- **#{p_iss['issue_id']}** {p_iss['student_name']} "
                                f"({p_iss['user_id']}) — {p_iss['category']} — "
                                f"{('Ex ' + str(p_iss['ex_id'])) if p_iss.get('ex_id') else 'General'}")
            else:
                plabels = {f"#{i['issue_id']} | {i['student_name']} ({i['user_id']}) | "
                           f"{('Ex ' + str(i['ex_id'])) if i.get('ex_id') else 'General'} | "
                           f"{i['category']}": i for i in pending_issues}
                pchoice = st.selectbox("Select pending issue to approve", list(plabels.keys()),
                                       key="pending_issue_sel")
                p_issue = plabels[pchoice]
                st.info(f"**{p_issue['student_name']}** ({p_issue['user_id']}) — "
                        f"{('Lecture ' + str(p_issue['lecture']) + ' / Ex ' + str(p_issue['ex_id'])) if p_issue.get('ex_id') else 'General'}"
                        f"\n\n**{p_issue['category']}**\n\n{p_issue['message']}")
                st.caption(f"Opened at {p_issue['created_at']}")
                _issue_thread_block(conn, p_issue)
                if st.button("✅ Approve issue (forward to TA)",
                             key=f"approve_issue_{p_issue['issue_id']}", type="primary"):
                    db.approve_issue(conn, p_issue["issue_id"], staff["user_id"],
                                     staff.get("name"))
                    _flash(f"Issue #{p_issue['issue_id']} approved — TA can now process it.")
                    st.rerun()
        else:
            st.caption("No issues waiting for teacher approval.")

        st.markdown("---")
        # ================= APPROVED — READY FOR TA =================
        st.markdown(f"### 🟠 Approved — ready for TA to process ({len(approved_issues)})")
        if approved_issues:
            alabels = {f"#{i['issue_id']} | {i['student_name']} ({i['user_id']}) | "
                       f"{('Ex ' + str(i['ex_id'])) if i.get('ex_id') else 'General'} | "
                       f"{i['category']}": i for i in approved_issues}
            achoice = st.selectbox("Select approved issue to handle", list(alabels.keys()),
                                   key="approved_issue_sel")
            issue = alabels[achoice]
            st.info(f"**{issue['student_name']}** ({issue['user_id']}) — "
                    f"{('Lecture ' + str(issue['lecture']) + ' / Ex ' + str(issue['ex_id'])) if issue.get('ex_id') else 'General'}"
                    f"\n\n**{issue['category']}**\n\n{issue['message']}")
            st.caption(f"Opened at {issue['created_at']}"
                       + (f"  |  Approved by {issue.get('approved_by')} at "
                          f"{str(issue.get('approved_at'))[:16]}" if issue.get("approved_at") else "")
                       + (f"  |  Last updated {issue.get('updated_at')}" if issue.get("updated_at") else ""))
            _issue_thread_block(conn, issue)
            reply = st.text_area(
                "Brief reply to student / Resolution note",
                value=(issue.get("ta_reply") or ""),
                key=f"issue_reply_{issue['issue_id']}")
            c1, c2 = st.columns(2)
            adj = c1.number_input("Point adjustment (+/-)", value=0, step=1,
                                  key=f"issue_adj_{issue['issue_id']}",
                                  help="e.g. +1 for a missing point; negative to deduct; 0 = no adjustment")
            adj_note = c2.text_input("Adjustment note (optional)", value="",
                                     key=f"issue_adjnote_{issue['issue_id']}")
            b1, b2 = st.columns(2)
            if b1.button("💬 Save reply (keep open)", key=f"issue_save_{issue['issue_id']}"):
                if not reply.strip():
                    st.warning("Please write a reply.")
                else:
                    db.update_issue_reply(conn, issue["issue_id"], reply.strip(),
                                          staff["user_id"], staff.get("name"))
                    _flash(f"Reply saved for issue #{issue['issue_id']} (still open).")
                    st.rerun()
            if b2.button("✅ Settle issue & update points",
                         key=f"issue_settle_{issue['issue_id']}", type="primary"):
                if not reply.strip():
                    st.warning("Please write a reply / resolution note.")
                else:
                    try:
                        db.resolve_issue(conn, issue["issue_id"], reply.strip(),
                                         staff["user_id"], adjust_points=int(adj),
                                         adjust_note=adj_note.strip() or reply.strip())
                        _flash(f"Issue #{issue['issue_id']} settled."
                               + (f" Points adjusted: {int(adj):+d}." if int(adj) else ""))
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))
        else:
            st.success("No approved issues waiting — 🎉")
        st.markdown("---")
        st.caption("Settled issues are kept in the table above for your records.")
    finally:
        conn.close()


def _page_manual_award(staff):
    st.header("🎁 Manual Award / Deduct Points")
    conn = _conn()
    try:
        students = db.list_students(conn, include_test=True)
        options = {f"{s['user_id']} — {s['name']}" + (" 🧪TEST" if s["is_test"] else ""): s
                   for s in students}
        if not options:
            st.warning("No students in the database. Import students first.")
            return
        st.caption("Enter a positive number to add points, or a negative number to deduct points "
                   "(e.g. -1 deducts 1 point). Every adjustment is recorded with your ID.")
        with st.form("manual_award_form"):
            sel = st.selectbox("Student", list(options.keys()))
            c1, c2, c3 = st.columns(3)
            lecture = c1.text_input("Lecture", value=config.DEFAULT_LECTURE)
            ex_id = c2.text_input("Exercise ID (optional)", value="")
            points = c3.number_input("Points (+ add / - deduct)", value=config.OPEN_ANSWER_POINTS,
                                     step=1,
                                     help="Positive to add points; negative to deduct points (e.g. -1).")
            reason = st.selectbox("Reason",
                                  ["open_answer", "class_participation", "issue_adjustment",
                                   "correction", "adjustment", "other"])
            note = st.text_area("Note (required)")
            submitted = st.form_submit_button("✅ Apply", type="primary")
        if submitted:
            pts = int(points)
            if pts == 0:
                st.warning("Points cannot be 0. Enter a positive number to add or a negative number to deduct.")
            elif not note.strip():
                st.warning("Please add a note explaining the adjustment.")
            else:
                stu = options[sel]
                try:
                    # Deductions always go to the Adjustment / deduction row, never reduce
                    # the Open answer or other component columns.
                    use_reason = "adjustment" if pts < 0 else reason
                    db.grant_points(conn, stu["user_id"], pts, use_reason,
                                    ex_id=ex_id.strip() or None,
                                    lecture=lecture.strip() or None,
                                    note=note.strip(), awarded_by=staff["user_id"])
                    _flash(f"Applied **{pts:+d}** point{'s' if abs(pts) != 1 else ''} to "
                           f"{stu['name']} ({stu['user_id']}) ({use_reason}).")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))
        st.markdown("**Recent manual point events**")
        events = db.get_point_events(conn, include_test=True)
        ev = [e for e in events if e.get("awarded_by")]
        if ev:
            dfev = pd.DataFrame(ev)[["created_at", "student_name", "user_id", "points",
                                     "reason", "ex_id", "note", "awarded_by"]].head(30)
            dfev["points"] = dfev["points"].apply(lambda x: f"{int(x):+d}")
            st.dataframe(dfev, hide_index=True, width="stretch")
        else:
            st.caption("No manual adjustments yet.")
    finally:
        conn.close()


def _page_points(staff):
    st.header("🏆 ESG Points & Leaderboard")
    conn = _conn()
    try:
        exercises = db.list_exercises(conn)
        lectures = ["All"] + sorted({str(e["lecture"]) for e in exercises})
        c1, c2 = st.columns([1, 1])
        lecture = c1.selectbox("Lecture filter", lectures, key="points_lecture")
        include_test = c2.checkbox("Include testing student", value=False,
                                   key="points_incl_test")
        rows = db.points_summary(conn, lecture=None if lecture == "All" else lecture,
                                 include_test=include_test)
        if not rows:
            st.info("No student records yet.")
            return
        df = pd.DataFrame(rows)
        n_ex = len([e for e in exercises if lecture == "All" or str(e["lecture"]) == str(lecture)])
        df["participation %"] = (df["n_responses"] / max(1, n_ex) * 100).round(1)
        df = df.rename(columns={
            "user_id": "Student ID", "name": "Name", "total_points": "Total",
            "submit_points": "Submit (+1)", "correct_bonus_points": "Correct bonus",
            "open_answer_points": "Open answer (+2)", "raise_hand_points": "Raise hand (+1)",
            "other_points": "Other/Adjust (incl. deductions)",
            "n_responses": "Answered", "n_correct": "Correct", "is_test": "Test"})
        cols = ["Student ID", "Name", "Total", "Submit (+1)", "Correct bonus",
                "Open answer (+2)", "Raise hand (+1)", "Other/Adjust (incl. deductions)",
                "Answered", "Correct", "participation %", "Test"]
        st.dataframe(df[cols], hide_index=True, width="stretch")
        if len(df):
            chart = df[~df["Test"].astype(bool)].set_index("Name")[["Total"]]
            if len(chart):
                st.bar_chart(chart)
        st.caption(f"Total exercises in filter: {n_ex} | "
                   "Total = Submit (+1) + Correct bonus (+1) + Open answer (+2) + "
                   "Raise hand (+1) + Other/Adjust (including negative deductions).")
        st.divider()
        st.subheader("Program performance summary & Top 5 by program")
        _render_program_leaderboard(conn, include_test=include_test)
    finally:
        conn.close()


def _page_export(staff):
    st.header("📤 Export")
    conn = _conn()
    try:
        include_test = st.checkbox("Include testing student data", value=False,
                                   key="export_incl_test")
        res = db.responses_all(conn, include_test=include_test)
        ev = db.get_point_events(conn, include_test=include_test)
        hr = db.hand_raises_all(conn, include_test=include_test)
        iss = db.list_issues(conn, include_test=include_test)
        ps = db.points_summary(conn, include_test=include_test)
        exercises = db.list_exercises(conn)
        lectures = sorted({str(e["lecture"]) for e in exercises})
        att_tables = {lec: pd.DataFrame(db.lecture_attendance(conn, lec, include_test=include_test))
                      for lec in lectures}
        res_df = pd.DataFrame(res)
        res_df = res_df.drop(columns=[c for c in ("handwriting", "handwriting_file_id")
                                      if c in res_df.columns])
        sheets = {
            "Responses": res_df,
            "PointEvents": pd.DataFrame(ev),
            "HandRaises": pd.DataFrame(hr),
            "Issues": pd.DataFrame(iss),
            "PointsSummary": pd.DataFrame(ps),
        }
        for lec, att_df in att_tables.items():
            sheets[f"Attendance_L{lec}"] = att_df
        bio = BytesIO()
        with pd.ExcelWriter(bio, engine="openpyxl") as writer:
            for name, df in sheets.items():
                (df if len(df) else pd.DataFrame({"note": ["empty"]})).to_excel(
                    writer, sheet_name=name[:31], index=False)
        st.download_button(
            "⬇️ Download Excel (all sheets)",
            data=bio.getvalue(),
            file_name="AF5373_inclass_quiz_export.xlsx",
            mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            type="primary",
        )
        for name, df in sheets.items():
            if len(df):
                st.download_button(f"⬇️ {name}.csv", data=df.to_csv(index=False).encode("utf-8-sig"),
                                   file_name=f"AF5373_{name}.csv", mime="text/csv",
                                   key=f"csv_{name}")
        st.markdown("**Preview: PointsSummary**")
        st.dataframe(pd.DataFrame(ps), hide_index=True, width="stretch")

        st.divider()
        st.subheader("Attendance by lecture — submitted or not (CSV)")
        st.caption("Rows = students; columns = exercises in the selected lecture — 'Yes' if the "
                   "student submitted an answer, 'No' otherwise; plus submitted count and total "
                   "points in that lecture.")
        if lectures:
            sel_lec = st.selectbox("Lecture for attendance CSV", lectures, key="att_lecture")
            att_df = att_tables.get(sel_lec, pd.DataFrame())
            st.dataframe(att_df, hide_index=True, width="stretch")
            st.download_button(
                f"⬇️ Download attendance CSV — Lecture {sel_lec}",
                data=att_df.to_csv(index=False).encode("utf-8-sig"),
                file_name=f"AF5373_attendance_Lecture{sel_lec}.csv",
                mime="text/csv",
                key=f"att_csv_{sel_lec}")
        else:
            st.info("No lectures/exercises found.")
    finally:
        conn.close()


def _page_students(staff):
    st.header("👥 Students")
    conn = _conn()
    try:
        students = db.list_students(conn, include_test=True)
        if not students:
            st.info("No students in the database yet.")
            return
        df = pd.DataFrame(students)
        disp = df.rename(columns={
            "user_id": "Student ID", "salutation": "Salutation", "name": "Name",
            "program": "Program", "email": "Email", "role": "Role",
            "is_test": "Test", "active": "Active"})
        cols = ["Student ID", "Salutation", "Name", "Program", "Email", "Role", "Test", "Active"]
        cols = [c for c in cols if c in disp.columns]
        st.caption("Student information (name, salutation Mr./Ms., program MOF / MAFA, email). "
                   "Students can also update their Salutation / Program / Email in the "
                   "**👤 My information** tab.")
        st.dataframe(disp[cols], hide_index=True, width="stretch")
        st.download_button("⬇️ Download student information CSV",
                           data=disp[cols].to_csv(index=False).encode("utf-8-sig"),
                           file_name="AF5373_students.csv", mime="text/csv",
                           key="dl_students_csv")
        if staff["role"] == "instructor":
            st.markdown("**Edit a student's information (instructor only)**")
            options = {f"{s['user_id']} — {s['name']}": s for s in students}
            sel = st.selectbox("Select student", list(options.keys()), key="edit_stu_sel")
            stu = options[sel]
            c1, c2, c3 = st.columns(3)
            sal_opts = ["Mr.", "Ms."]
            cur_sal = stu.get("salutation") if stu.get("salutation") in sal_opts else None
            new_sal = c1.selectbox("Salutation", sal_opts,
                                   index=(sal_opts.index(cur_sal) if cur_sal else None),
                                   key="edit_stu_sal")
            prog_opts = ["MOF", "MAFA"]
            cur_prog = stu.get("program")
            if cur_prog and cur_prog not in prog_opts:
                prog_opts.append(cur_prog)
            new_prog = c2.selectbox("Program", prog_opts,
                                    index=(prog_opts.index(cur_prog) if cur_prog in prog_opts else None),
                                    key="edit_stu_prog")
            new_email = c3.text_input("Email", value=stu.get("email") or "", key="edit_stu_email")
            if st.button("💾 Save student information", key="edit_stu_save"):
                if not new_sal or not new_prog:
                    st.warning("Please select Salutation and Program.")
                else:
                    db.update_student_profile(conn, stu["user_id"], salutation=new_sal,
                                              program=new_prog, email=new_email)
                    _flash(f"Updated {stu['user_id']} — {stu['name']}.")
                    st.rerun()
    finally:
        conn.close()


def _page_manage(staff):
    st.header("⚙️ Manage")
    conn = _conn()
    try:
        st.subheader("Exercises")
        exercises = db.list_exercises(conn)
        rows = [{"ex_id": e["ex_id"], "lecture": e["lecture"], "order_no": e["order_no"],
                 "title": e["title"], "qtype": e["qtype"],
                 "active": bool(int(e["active"])),
                 "raise_hand_open": bool(int(e["raise_hand_open"]))}
                for e in exercises]
        if rows:
            edited = st.data_editor(
                pd.DataFrame(rows), hide_index=True, width="stretch",
                disabled=["ex_id", "lecture", "order_no", "title", "qtype"],
                column_config={
                    "active": st.column_config.CheckboxColumn("Active (OPEN for students)"),
                    "raise_hand_open": st.column_config.CheckboxColumn("Raise hand open"),
                },
                key="ex_editor")
            if st.button("💾 Save exercise settings"):
                for _, r in edited.iterrows():
                    orig = next(e for e in exercises if e["ex_id"] == r["ex_id"])
                    if bool(r["active"]) != bool(int(orig["active"])):
                        db.set_exercise_flag(conn, r["ex_id"], "active", bool(r["active"]))
                    if bool(r["raise_hand_open"]) != bool(int(orig["raise_hand_open"])):
                        db.set_exercise_flag(conn, r["ex_id"], "raise_hand_open",
                                             bool(r["raise_hand_open"]))
                _flash("Exercise settings saved.")
                st.rerun()
        if st.button("🔄 Load new exercises from data/exercises.json"):
            exs, _ = db.load_exercises_json()
            a, u = db.upsert_exercises(conn, exs, overwrite=False)
            _flash(f"Exercises synced: {a} added (existing kept).")
            st.rerun()

        st.divider()
        st.subheader("Students")
        st.caption("CSV columns: student_id, name, salutation (Mr./Ms.), program (MOF/MAFA), "
                   "email (optional)")
        up = st.file_uploader("Upload students CSV", type=["csv"])
        if up is not None:
            try:
                imp = pd.read_csv(up, dtype=str).fillna("")
                rows_imp = []
                for _, r in imp.iterrows():
                    sid = str(r.get("student_id") or r.get("id") or "").strip()
                    nm = str(r.get("name") or "").strip()
                    em = str(r.get("email") or "").strip() or None
                    sal = str(r.get("salutation") or r.get("title") or "").strip() or None
                    prog = str(r.get("program") or "").strip().upper() or None
                    if sid and nm:
                        rows_imp.append({"student_id": sid, "name": nm, "email": em,
                                         "salutation": sal, "program": prog})
                if st.button(f"Import {len(rows_imp)} students"):
                    a, u = db.upsert_students(conn, rows_imp)
                    _flash(f"Students imported: {a} added, {u} updated.")
                    st.rerun()
            except Exception as exc:
                st.error(f"CSV error: {exc}")
        students = db.list_students(conn, include_test=True)
        if students:
            stdf = pd.DataFrame(students)[["user_id", "salutation", "name", "program",
                                           "email", "role", "is_test"]]
            stdf = stdf.rename(columns={"user_id": "Student ID", "salutation": "Salutation",
                                        "name": "Name", "program": "Program", "email": "Email",
                                        "role": "Role", "is_test": "Test"})
            st.dataframe(stdf, hide_index=True, width="stretch")

        st.divider()
        st.subheader("Testing student")
        st.write("Account: **TEST001** — name **Testing Student** (role `test_student`). "
                 "All data is flagged is_test=1 and excluded from official summaries/exports.")
        if st.button("🧹 Clear all TEST student data (responses, raises, points, issues)"):
            db.clear_test_data(conn)
            _flash("All test data cleared.", "info")
            st.rerun()
    finally:
        conn.close()


def _staff_view(user):
    st.sidebar.markdown(f"**👤 {user['name']}**  \n`{user['user_id']}` — {user['role']}")
    if st.sidebar.button("Logout"):
        st.session_state.user = None
        st.session_state["pending_cookie_delete"] = True
        st.rerun()
    if st.sidebar.button("🔄 Refresh"):
        st.rerun()
    try:
        _c_is = _conn()
        try:
            _n_pending = len(db.list_issues(_c_is, status=["pending", "open"], include_test=False))
            _n_approved = len(db.list_issues(_c_is, status="approved", include_test=False))
        finally:
            _c_is.close()
        if user["role"] == "instructor":
            if _n_pending:
                st.sidebar.warning(f"⏳ Issues waiting your approval: {_n_pending}")
            if _n_approved:
                st.sidebar.caption(f"🟠 Approved (TA to process): {_n_approved}")
            if not _n_pending and not _n_approved:
                st.sidebar.caption("✅ No pending student issues")
        else:
            if _n_approved:
                st.sidebar.warning(f"🟠 Approved issues to process: {_n_approved}")
            if _n_pending:
                st.sidebar.caption(f"⏳ Waiting teacher approval: {_n_pending}")
            if not _n_pending and not _n_approved:
                st.sidebar.caption("✅ No issues to process")
    except Exception:
        pass
    pages = ["✋ Live Queue", "📝 Responses", "⚠️ Issues", "🎁 Manual Award / Deduct",
             "🏆 Points & Leaderboard", "👥 Students", "📤 Export"]
    if user["role"] == "instructor":
        pages.append("⚙️ Manage")
    page = st.sidebar.radio("Navigation", pages)
    if page == "✋ Live Queue":
        _page_live_queue(user)
    elif page == "📝 Responses":
        _page_responses(user)
    elif page == "⚠️ Issues":
        _page_issues(user)
    elif page == "🎁 Manual Award / Deduct":
        _page_manual_award(user)
    elif page == "🏆 Points & Leaderboard":
        _page_points(user)
    elif page == "👥 Students":
        _page_students(user)
    elif page == "📤 Export":
        _page_export(user)
    elif page == "⚙️ Manage":
        _page_manage(user)


# ---------------------------------------------------------------------------
# Login page / router
# ---------------------------------------------------------------------------
def _login_page(lecture, ex_param):
    _render_brand_header(banner_height=230)
    st.caption("ESG Investment and Green Finance · In-class quiz · raise-hand queue · ESG garden card")
    if ex_param:
        st.info(f"🌍 QR target: Lecture {lecture} · Exercise {ex_param} — please sign in.")
    else:
        st.info(f"🌍 Lecture {lecture} — Please sign in.")

    tab_student, tab_staff = st.tabs(["👩‍🎓 Student", "👨‍🏫 Instructor / TA"])
    with tab_student:
        with st.form("student_login_form"):
            sid = st.text_input("Student ID", key="login_sid")
            name = st.text_input("Name (as in class roster)", key="login_name")
            ok = st.form_submit_button("Sign in", type="primary")
        if ok:
            conn = _conn()
            try:
                u = db.student_login(conn, sid.strip(), name.strip())
            finally:
                conn.close()
            if u:
                st.session_state.user = _session_user(u)
                st.session_state["pending_cookie"] = _make_login_cookie(
                    {"user_id": u["user_id"], "name": u["name"]})
                st.rerun()
            else:
                st.error("Student ID or name does not match (or not on the class roster). Please check or contact the teacher/TA.")
        with st.expander("🧪 Testing student account"):
            st.write("Student ID: **TEST001** — Name: **Testing Student**")
            st.caption("All activity will be flagged as TEST data and excluded from official points and exports.")
    with tab_staff:
        with st.form("staff_login_form"):
            uid = st.text_input("Staff ID", key="login_staff_id")
            pw = st.text_input("Password", type="password", key="login_staff_pw")
            ok2 = st.form_submit_button("Sign in")
        if ok2:
            conn = _conn()
            try:
                u = db.staff_login(conn, uid.strip(), pw)
            finally:
                conn.close()
            if u:
                st.session_state.user = _session_user(u)
                st.session_state["pending_cookie"] = _make_login_cookie(
                    {"user_id": u["user_id"], "name": u["name"]})
                st.rerun()
            else:
                st.error("Staff ID / password incorrect.")
        with st.expander("Default accounts"):
            st.write(f"Instructor: **{config.DEFAULT_INSTRUCTOR_ID}** / `{config.DEFAULT_STAFF_PASSWORD}`  \n"
                     f"TAs: **{', '.join(config.DEFAULT_TA_IDS)}** / `{config.DEFAULT_STAFF_PASSWORD}`  \n"
                     "Please change the default passwords before production use (users.password_hash in the database).")


def main():
    lecture = str(_qp_value("lecture", config.DEFAULT_LECTURE))
    ex_param = _qp_value("ex", None)

    if "cm" not in st.session_state:
        st.session_state["cm"] = _get_cookie_manager()
    cm = st.session_state.get("cm")

    if st.session_state.pop("pending_cookie_delete", False) and cm is not None:
        try:
            cm.delete(COOKIE_NAME)
        except Exception:
            pass
    pending_cookie = st.session_state.pop("pending_cookie", None)
    if pending_cookie and cm is not None:
        try:
            cm.set(COOKIE_NAME, pending_cookie, path="/",
                   expires_at=datetime.now() + timedelta(days=COOKIE_MAX_AGE_DAYS),
                   same_site="lax")
        except Exception:
            pass

    if "user" not in st.session_state:
        st.session_state.user = None

    # Auto-login from saved cookie (any active role; role verified from DB)
    if st.session_state.user is None:
        ck = _read_cookie_login(cm)
        if ck:
            conn = _conn()
            try:
                u = db.get_user(conn, ck["u"])
            finally:
                conn.close()
            if (u and u["role"] in ("student", "test_student", "instructor", "ta")
                    and int(u["active"])
                    and str(u["name"]).strip().lower() == str(ck["n"]).strip().lower()):
                st.session_state.user = _session_user(u)

    user = st.session_state.user
    if not user:
        _login_page(lecture, ex_param)
        _show_flash()
        return

    # logged in
    _add_back_to_top()
    _render_brand_header(banner_height=130)
    if user["role"] in ("instructor", "ta"):
        _staff_view(user)
        return

    # student / test_student
    st.sidebar.markdown(f"**👤 {_display_name(user)}**  \n`{user['user_id']}` — "
                        f"{'🧪 test_student' if user['role'] == 'test_student' else 'student'}"
                        + (f"  \nProgram: {user.get('program')}" if user.get("program") else "")
                        + (f"  \nEmail: {user.get('email')}" if user.get("email") else ""))
    if st.sidebar.button("Logout"):
        st.session_state.user = None
        st.session_state["pending_cookie_delete"] = True
        st.rerun()
    _install_sound_unlock()
    if user["role"] == "test_student":
        st.sidebar.warning("🧪 Testing student — data flagged as TEST")
    st.sidebar.markdown("---")
    if st.sidebar.button("🔄 Refresh"):
        st.rerun()
    st.sidebar.caption("Your login is remembered on this device.")

    view_options = ["📷 Answer question", "📚 My answers & review",
                    "🌱 My ESG garden card", "👤 My information", "💬 Contact TA",
                    "🏆 Leaderboard"]
    if hasattr(st, "segmented_control"):
        view = st.segmented_control("Student view", view_options, default=view_options[0],
                                    key="student_view")
    else:
        view = st.radio("Student view", view_options, horizontal=True,
                        key="student_view", label_visibility="collapsed")
    if view is None:
        view = view_options[0]

    if view == view_options[0]:
        if ex_param:
            _render_exercise(user, str(ex_param))
        else:
            _render_student_home(user, lecture)
    elif view == view_options[1]:
        _render_student_review(user)
    elif view == view_options[2]:
        _render_student_points(user)
    elif view == view_options[3]:
        _render_student_profile(user)
    elif view == view_options[4]:
        _render_student_issues(user)
    else:
        _render_program_leaderboard_tab(user)


if __name__ == "__main__":
    main()
