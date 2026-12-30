# AF5373 In-Class Quiz

Streamlit in-class quiz app for **AF5373 ESG Investment and Green Finance**. Simplified version of the AF5353 quiz app: **all data is stored in Neon PostgreSQL (or local SQLite fallback)** — no Google Drive, no photo uploads, no handwriting canvas, no PDF export.

## Features

### Students
- Login with **Student ID + Name** (remembered on the device by a signed cookie).
- Scan the QR code or open `/?lecture=1&ex=1.2` to go straight to a question.
- View question and options; **submit / update answer**; add **optional notes** (saved in Neon with the answer).
- **Raise hand** queue for open answers (teacher/TA can call / award +2).
- Student tabs:
  - 📷 Answer question — questions grouped by lecture block
  - 📚 My answers & review — questions, chosen answers, notes, points
  - 🌳 My summary & garden card — total points (uncapped) + **mini garden card** (each point = 1 tree)
  - 👤 My information — salutation / program / email
  - 💬 Contact TA — report issues; teacher approves first, then TA replies/settles
  - 🏆 Leaderboard
- **Garden card** (from the participation notebook): deterministic layout per student ID; unlocks landscape elements as total points grow:
  - `> 10` river · `> 20` birds · `> 30` rabbits · `> 45` deer · `> 70` swans · `>= 100` grass · `>= 120` daisies · `> 160` rainbow
  - **No cap**: total points = number of trees.

### Staff (Instructor and TA)
- Sidebar page list: ✋ Live Queue, 📝 Responses, ⚠️ Issues, 🎁 Manual Award, 🏆 Points & Leaderboard, 👥 Students, 📤 Export; instructor also has Manage.
- Open / Close questions, Raise-hand open toggle, Clear all raise hands, clear testing-student data.
- Issues workflow: **pending teacher approval → teacher approves → TA replies / settles / adjusts points**.
- Manual marking for text/open questions (+bonus); manual point awards.
- Export all data to Excel / CSV and attendance per lecture.
- Testing student: `TEST001` / `Testing Student` (data flagged TEST and excluded from official summaries/exports).

## Scoring rules
- Submit a QR answer: **+1 participation point** (configured per exercise).
- Correct answer: **+1 bonus point** (total 2).
- First submission fixes the grade/points; later updates change answer/notes but not points (Scheme A).
- Ungraded surveys/polls (Lecture 1 slides 4 and 18): participation 1, bonus 0, no correct answer.
- Open answer in class: **+2** manual award.

## Lecture 1 exercises (`data/exercises.json`)
| ex_id | Slide(s) | Content | Type | Correct / grading |
|---|---|---|---|---|
| 1.0a | 4 | Student background: undergraduate major | MCQ | Ungraded survey, participation only |
| 1.0b | 5–6 | Understanding of finance | MCQ | Ungraded survey, participation only |
| 1.0c | 7 | Excel skill level | MCQ | Ungraded survey, participation only |
| 1.1 | 18 | Three pillars: which is toughest? | MCQ poll | Ungraded poll, participation only |
| 1.2 | 26 | Core purpose of sustainable finance | MCQ | B |
| 1.3 | 33 | Primary goals of sustainable finance | MCQ | B |
| 1.4 | 35 | Spectrum of capital — match examples | Matching | philanthropy, impact, traditional, esg |
| 1.5 | 57–58 | Tutorial Question 1 — sustainability | MCQ | A |

SurveyMars QR links in the original PPT are replaced by **our own QR codes** pointing to this app.

## Run locally
```bash
python -m venv .venv
.venv\Scripts\activate
pip install -r requirements.txt
streamlit run app.py
```
- Without a `DATABASE_URL`, the app uses local SQLite `data/quiz.db`.
- To use Neon, put `DATABASE_URL=...` in `.env.local` locally or in **Streamlit Cloud → Settings → Secrets**:
  ```toml
  DATABASE_URL = "postgresql://..."
  ```

## Default accounts
- Instructor: `T001` / `PolyU2026!`
- TAs: `TA001`, `TA002` / `PolyU2026!`
- Testing student: `TEST001` / `Testing Student`

## Import students
```bash
python scripts/import_students.py --csv data/students_template.csv
```
CSV columns: `student_id,name,salutation,program,email`.

## Generate QR codes
After deploying the Streamlit app, generate one QR per exercise:
```bash
python scripts/generate_qr.py --base-url https://your-af5373-app.streamlit.app --lecture 1
```
Outputs `qr_codes/QR_Lecture1.png` (all questions) and `qr_codes/QR_L1_Ex1_2.png` etc., plus `qr_codes/qr_index.csv`.

## Deploy to Streamlit Community Cloud
1. Create a GitHub repository for this folder (do **not** upload `.env.local`, `.streamlit/secrets.toml`, `data/quiz.db`, `qr_codes/*.png`, `__pycache__`).
2. Create a new Streamlit app connected to the repo.
3. Add `DATABASE_URL` (Neon pooled connection string) in Streamlit Cloud Secrets.
4. Reboot the app; schema and Lecture 1 exercises are created automatically on first boot (`bootstrap`).
5. Import the real student roster and generate QR codes with the deployed URL, then replace the old SurveyMars QR images in the PPT.

## Tests
```bash
python -I tests\test_db.py
```
Covers login/roles, exercise data, grading & optional notes, open/close gate, raise-hand queue & awards, teacher-approval issue workflow, testing-student exclusion, and garden-card rendering.
