"""앱에서 프롬프트 1 → 저장된 검색 후보 → 프롬프트 2를 실행한다."""
import json
import time
import uuid
from datetime import datetime
from pathlib import Path

from comparison_service import friendly_error
from document_queries import DATA_PATH, ROOT_DIR, build_query_plan
from select_documents import select_documents


def load_document_catalog():
    """공개 수집본과 후보 목록만 읽는다. 모델이나 외부 검색은 호출하지 않는다."""
    try:
        products = json.loads(DATA_PATH.read_text(encoding="utf-8"))["products"]
    except (OSError, ValueError, KeyError):
        return [], {}, ["상품 수집본을 읽을 수 없습니다. 데이터 저장 상태를 확인하세요."]
    packets, warnings = {}, []
    for path in sorted((ROOT_DIR / "examples" / "document_candidates").glob("*.json")):
        try:
            packet = json.loads(path.read_text(encoding="utf-8"))
            if not packet.get("candidates") or not packet.get("product_id"):
                raise ValueError
            packets[packet["product_id"]] = packet
        except (OSError, ValueError, KeyError, TypeError):
            warnings.append("읽을 수 없는 검색 후보 파일이 있습니다. 후보 목록 형식을 확인하세요.")
    return products, packets, warnings


def run_document_workflow(product, question, packet, *, on_progress=None):
    """버튼을 누를 때 한 번 호출한다. 선별 실패 시에도 생성한 검색어를 보존한다."""
    record = {
        "run_id": uuid.uuid4().hex, "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "product_id": product["product_id"], "bank_name": product["base_info"]["kor_co_nm"],
        "product_name": " ".join(product["base_info"]["fin_prdt_nm"].split()),
        "question": question.strip(), "status": "running", "query_plan": None, "selection": None,
        "source_mode": packet.get("source_mode") if packet else "not_prepared",
        "snapshot_queries": packet.get("searched_queries", []) if packet else [],
        "candidate_snapshot_at": packet.get("captured_at") if packet else None,
        "live_search_performed": False, "body_collection_completed": False, "indexing_completed": False,
        "metrics": {"query_ms": None, "selection_ms": None, "elapsed_ms": None}, "error": None,
    }
    started = time.perf_counter()
    try:
        if not record["question"]:
            raise ValueError("질문이 비어 있습니다.")
        if packet is not None and packet["product_id"] != product["product_id"]:
            raise ValueError("다른 상품의 후보를 사용할 수 없습니다.")
        if on_progress:
            on_progress("상품과 질문에서 문서 검색어를 생성합니다")
        step_started = time.perf_counter()
        record["query_plan"] = build_query_plan(product, record["question"])
        record["metrics"]["query_ms"] = round((time.perf_counter() - step_started) * 1000, 1)
        if packet is None:
            record["status"] = "awaiting_candidates"
        else:
            if on_progress:
                on_progress(f"저장된 검색 후보 {len(packet['candidates'])}개의 관련성을 검토합니다")
            step_started = time.perf_counter()
            record["selection"] = select_documents(product, record["question"], packet)
            record["metrics"]["selection_ms"] = round((time.perf_counter() - step_started) * 1000, 1)
            record["status"] = "success"
    except Exception as error:
        record["status"] = "error"
        record["error"] = friendly_error(error)
        if isinstance(error, ValueError):
            record["error"]["message"] = "문서 검색어 또는 후보 선별 응답 형식을 확인하세요."
    record["metrics"]["elapsed_ms"] = round((time.perf_counter() - started) * 1000, 1)
    return record


def persist_document_workflow(record, directory=None):
    directory = Path(directory) if directory is not None else ROOT_DIR / "data" / "document_workflows"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record['run_id']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return path
