"""Configuration for the AF5373 In-Class Quiz app."""

from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent

# Load local DATABASE_URL from .env.local if python-dotenv is available
try:
    from dotenv import load_dotenv
    load_dotenv(BASE_DIR / ".env.local")
except Exception:
    pass

DATA_DIR = BASE_DIR / "data"
DB_PATH = DATA_DIR / "quiz.db"
EXERCISES_JSON = DATA_DIR / "exercises.json"
STUDENTS_CSV = DATA_DIR / "students_template.csv"
QR_DIR = BASE_DIR / "qr_codes"
ASSETS_DIR = BASE_DIR / "assets"

# Default staff password (change before real use; hashed when initialised)
DEFAULT_STAFF_PASSWORD = "PolyU2026!"

# Default point rules
PARTICIPATION_POINTS = 1      # submit a QR answer
CORRECT_BONUS = 1             # extra point for a correct answer (total 2)
OPEN_ANSWER_POINTS = 2        # manual award for answering openly in class
RAISE_HAND_POINTS = 1         # automatic point when a student raises hand

# Seeded accounts
DEFAULT_INSTRUCTOR_ID = "T001"
DEFAULT_TA_IDS = ["TA001", "TA002"]
TEST_STUDENT_ID = "TEST001"
TEST_STUDENT_NAME = "Testing Student"

DEFAULT_LECTURE = "1"
APP_TITLE = "AF5373 ESG In-Class Quiz"
