"""서비스 스냅샷과 동결 평가 스냅샷은 서로 다른 데이터·색인을 쓴다."""
from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent
DATA_PATH = ROOT_DIR / "data" / "deposits_all.json"
DB_PATH = ROOT_DIR / "storage" / "chroma_all"
BASELINE_DATA_PATH = ROOT_DIR / "data" / "bank_deposits_page1.json"
BASELINE_DB_PATH = ROOT_DIR / "storage" / "chroma"
