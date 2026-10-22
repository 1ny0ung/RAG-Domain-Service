"""유료 API 호출 없이 수집본·두 컬렉션·키 비노출을 검사한다."""
import hashlib
import json
from pathlib import Path

import chromadb
from dotenv import dotenv_values

from runtime_paths import ROOT_DIR, DATA_PATH, DB_PATH, BASELINE_DATA_PATH


def main():
    payload = json.loads(DATA_PATH.read_text(encoding="utf-8"))
    products = payload["products"]
    expected = {p["product_id"]: p["search_text"].strip() for p in products}
    assert len(expected) == len(products) and len(products) >= 100, "상품 수 또는 중복 ID 확인 필요"
    client = chromadb.PersistentClient(path=str(DB_PATH))
    meta = client.get_collection("product_meta", embedding_function=None).get(include=["documents"])
    assert dict(zip(meta["ids"], meta["documents"])) == expected, "수집본과 상품 색인 불일치"
    manifest = json.loads((DB_PATH / "snapshot.json").read_text(encoding="utf-8"))
    assert manifest["data_sha256"] == hashlib.sha256(DATA_PATH.read_bytes()).hexdigest(), "색인 해시 불일치"
    doc = client.get_collection("product_docs", embedding_function=None).get(include=["metadatas"])
    assert doc["ids"], "외부 문서 색인 없음"
    assert all(m.get("product_id") in expected and m.get("source_url", "").startswith("https://")
               and m.get("document_title") and m.get("page") for m in doc["metadatas"]), "문서 출처/관련 상품 누락"
    values = dotenv_values(ROOT_DIR / ".env")
    secrets = [str(values[k]) for k in ["FSS_API_KEY", "GMS_KEY", "NAVER_CLIENT_ID", "NAVER_CLIENT_SECRET"]
               if values.get(k) and len(str(values[k])) >= 8]
    leaks = []
    for path in ROOT_DIR.rglob("*"):
        rel = path.relative_to(ROOT_DIR)
        if any(part.startswith((".env", ".venv")) or part in {".git", "storage", "__pycache__"} for part in rel.parts):
            continue
        if rel.parts[0] == "data" and path.name not in {"deposits_all.json", "bank_deposits_page1.json"}:
            continue
        if path.is_file() and path.suffix in {".py", ".md", ".json", ".toml", ".css", ".txt"}:
            text = path.read_text(encoding="utf-8", errors="replace")
            if any(secret in text for secret in secrets):
                leaks.append(str(rel))
    assert not leaks, "제출 대상 파일의 인증값 포함 여부 확인 필요: " + ", ".join(leaks)
    report = {"status": "success", "products": len(expected), "companies": len({p["base_info"]["fin_co_no"] for p in products}),
              "rate_options": sum(len(p["rate_options"]) for p in products), "product_meta_count": len(meta["ids"]),
              "product_docs_count": len(doc["ids"]), "official_document_count": len({m["source_url"] for m in doc["metadatas"]}),
              "official_product_coverage": len({m["product_id"] for m in doc["metadatas"]}),
              "active_sha256": manifest["data_sha256"], "frozen_sha256": hashlib.sha256(BASELINE_DATA_PATH.read_bytes()).hexdigest(),
              "credential_leaks": leaks, "paid_api_calls": 0}
    output = ROOT_DIR / "docs/validation/project_audit.json"
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
