import json
import os
from pathlib import Path

from dotenv import load_dotenv
from langchain_chroma import Chroma
from langchain_core.documents import Document
from langchain_openai import OpenAIEmbeddings
from openai import APIError


from runtime_paths import ROOT_DIR, DATA_PATH, DB_PATH
GMS_BASE_URL = "https://gms.ssafy.io/gmsapi/api.openai.com/v1/"


def load_product_documents(data_path=None):
    data_path = Path(data_path) if data_path else DATA_PATH
    """저장한 상품 데이터를 LangChain의 문서 형식으로 변환한다."""
    if not data_path.is_file():
        raise SystemExit("상품 JSON 파일이 없습니다. FSSapi.py를 먼저 실행하세요.")

    payload = json.loads(data_path.read_text(encoding="utf-8"))
    documents = []

    for product in payload["products"]:
        base = product["base_info"]
        text = product["search_text"].strip()

        if not text:
            raise SystemExit(f"검색용 본문이 없습니다: {product['product_id']}")

        documents.append(
            Document(
                page_content=text,
                metadata={
                    "product_id": product["product_id"],
                    "product_type": product["product_type"],
                    "bank_name": base["kor_co_nm"],
                    "product_name": base["fin_prdt_nm"],
                    "dcls_month": base["dcls_month"],
                    "source_type": payload["source_type"],
                    "source_name": payload["source_name"],
                    "source_url": payload["source_url"],
                    "collected_at": payload["collected_at"],
                },
            )
        )

    return documents


def get_vector_store(collection_name="product_meta", *, db_path=None):
    """임베딩 모델과 디스크에 저장되는 벡터 DB를 연결한다."""
    load_dotenv(ROOT_DIR / ".env")

    api_key = os.getenv("GMS_KEY", "").strip()
    model_name = os.getenv("EMBEDDING_MODEL", "").strip()

    if not api_key or not model_name:
        raise SystemExit(".env의 GMS_KEY와 EMBEDDING_MODEL을 확인하세요.")

    embeddings = OpenAIEmbeddings(
        model=model_name,
        api_key=api_key,
        base_url=GMS_BASE_URL,
        check_embedding_ctx_length=False,
        model_kwargs={"encoding_format": "float"},
        request_timeout=30,
        max_retries=2,
    )

    store = Chroma(
        collection_name=collection_name,
        embedding_function=embeddings,
        persist_directory=str(db_path or DB_PATH),
        collection_metadata={"embedding_model": model_name},
    )
    saved_model = (store._collection.metadata or {}).get("embedding_model")
    if saved_model and saved_model != model_name:
        raise ValueError("기존 색인의 임베딩 모델과 설정이 다릅니다. 같은 모델을 사용하거나 별도 색인을 준비하세요.")
    return store


def index_snapshot(data_path=None, db_path=None, *, store=None, batch_size=32):
    """새/변경 본문만 임베딩하고 전체 ID·본문을 검증한다. 기존 평가 DB는 건드리지 않는다."""
    data_path, db_path = Path(data_path or DATA_PATH), Path(db_path or DB_PATH)
    documents = load_product_documents(data_path)
    ids = [d.metadata["product_id"] for d in documents]
    if not ids or len(ids) != len(set(ids)):
        raise ValueError("색인할 상품 ID가 비었거나 중복되었습니다.")
    store = store if store is not None else get_vector_store(db_path=db_path)
    saved = store.get(include=["documents", "metadatas"])
    old = dict(zip(saved["ids"], saved["documents"]))
    pending = [d for d in documents if old.get(d.metadata["product_id"]) != d.page_content]
    old_metadata = dict(zip(saved["ids"], saved.get("metadatas") or [{} for _ in saved["ids"]]))
    refresh = [d for d in documents if old.get(d.metadata["product_id"]) == d.page_content
               and old_metadata.get(d.metadata["product_id"]) != d.metadata]
    if refresh:
        store._collection.update(ids=[d.metadata["product_id"] for d in refresh], metadatas=[d.metadata for d in refresh])
    for i in range(0, len(pending), batch_size):
        batch = pending[i:i+batch_size]
        store.add_documents(batch, ids=[d.metadata["product_id"] for d in batch])
        print(f"색인 {min(i+batch_size, len(pending))}/{len(pending)}", flush=True)
    obsolete = set(old) - set(ids)
    if obsolete:
        store.delete(ids=sorted(obsolete))
    checked = store.get(include=["documents"])
    if dict(zip(checked["ids"], checked["documents"])) != {d.metadata["product_id"]: d.page_content for d in documents}:
        raise ValueError("색인 ID 또는 본문 검증에 실패했습니다.")
    import hashlib
    from datetime import datetime
    report = {"status": "success", "data_sha256": hashlib.sha256(data_path.read_bytes()).hexdigest(),
              "product_count": len(ids), "embedded_count": len(pending), "unchanged_count": len(ids)-len(pending),
              "metadata_refreshed_count": len(refresh), "removed_count": len(obsolete), "completed_at": datetime.now().astimezone().isoformat(),
              "embedding_model": os.getenv("EMBEDDING_MODEL", ""), "collection": "product_meta"}
    db_path.mkdir(parents=True, exist_ok=True)
    temp = db_path / "snapshot.tmp"
    temp.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    temp.replace(db_path / "snapshot.json")
    return report


def main():
    try:
        report = index_snapshot()
    except APIError as error:
        raise SystemExit(f"임베딩 요청 실패: {type(error).__name__}, HTTP 상태: {getattr(error, 'status_code', None)}") from None
    print(json.dumps(report, ensure_ascii=False, indent=2))
    print("저장 위치:", DB_PATH)


if __name__ == "__main__":
    main()
