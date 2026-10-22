"""Streamlit 비교 화면에서 사용하는 연결·측정·기록 모듈.

질문별 호출에는 대화 이력을
전달하지 않으며, 이 모듈을 import하거나 화면을 다시 그리는 것만으로 API를 호출하지 않는다.
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from dotenv import dotenv_values, load_dotenv
from langchain_core.callbacks import UsageMetadataCallbackHandler
from langchain_openai import ChatOpenAI
from openai import APIError

from index_products import DATA_PATH, DB_PATH, GMS_BASE_URL, ROOT_DIR
from rag_pipeline import SYSTEM_PROMPT as RAG_PROMPT
from rag_pipeline import TOP_K, build_rag_graph
from product_search import FilterConflict, SEARCH_VERSION
from official_rag import OFFICIAL_PROMPT, build_official_graph

KST = timezone(timedelta(hours=9))
MODE_NAMES = {"baseline": "A · 기본 AI", "fss_rag": "B · 금융감독원 RAG", "official_rag": "C · 공식 문서 RAG"}
BASELINE_PROMPT = """너는 금융상품에 관한 질문에 답하는 도우미다. 한국어로 간결하게 답한다.
서로 다른 상품의 정보를 섞지 않는다. 우대금리를 임의로 합산하거나 개인의 최종 적용금리를 확정하지 않는다.
만기 후 이자율과 중도해지 이자율을 구분한다. 확실히 알 수 없는 정보는 확인되지 않는다고 설명한다.
이번 실행에는 외부 검색, 금융 API 조회, 제공된 참고 문서가 없다.
일반 지식으로 답할 수 있는 내용은 설명하되, 확인하지 않은 최신 금리·상품 조건을 추측하지 않는다.
조회한 것처럼 말하거나 근거 번호·출처 URL을 만들어 내지 않는다.
"""
CITE_PATTERN = re.compile(r"\[근거\s*([\d,\s]+)\]")
SOURCE_FIELDS = (
    "product_id", "product_type", "bank_name", "product_name", "dcls_month",
    "source_type", "source_name", "source_url", "collected_at",
    "document_title", "document_date", "page", "doc_id", "chunk_id", "content_sha256",
)
DEVELOPMENT_CASES = [
    {"id": "DEV01", "category": "개발 확인", "question": "첫 거래 고객에게 우대금리를 주는 예금을 찾아줘"},
    {"id": "DEV02", "category": "개발 확인", "question": "제주은행 스마일드림정기예금의 중도해지 이율을 알려줘"},
    {"id": "DEV03", "category": "공식 문서 비교", "question": "카카오뱅크 정기예금의 중도해지 이율은 어떻게 정해져? 금리쿠폰 우대도 받을 수 있어?"},
]


def now_kst() -> str:
    return datetime.now(KST).isoformat(timespec="seconds")


def fingerprint(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def safe_source_url(value: str) -> str:
    parts = urlsplit(str(value or ""))
    if parts.scheme not in {"http", "https"}:
        return ""
    sensitive = {"auth", "api_key", "apikey", "key", "token", "access_token"}
    query = [(k, v) for k, v in parse_qsl(parts.query, keep_blank_values=True)
             if k.lower() not in sensitive]
    # 인증 정보가 포함된 URL은 화면·실험 기록에 남기지 않는다.
    hostname = parts.hostname or ""
    if parts.port:
        hostname = f"{hostname}:{parts.port}"
    return urlunsplit((parts.scheme, hostname, parts.path, urlencode(query), ""))


def runtime_info() -> dict:
    """화면과 기록에 공개해도 되는 설정만 반환한다."""
    env_path = ROOT_DIR / ".env"
    values = dotenv_values(env_path) if env_path.is_file() else {}

    def setting(name: str, default: str = "") -> str:
        value = values.get(name)
        return str(os.getenv(name, default) if value is None else value).strip()

    info = {
        "chat_model": setting("CHAT_MODEL", "gpt-5.4-nano"),
        "embedding_model": setting("EMBEDDING_MODEL"),
        "gms_configured": bool(setting("GMS_KEY")),
        "index_present": (DB_PATH / "chroma.sqlite3").is_file(),
        "top_k": TOP_K,
        "product_count": 0,
        "index_count": None,
        "index_error": None,
        "bank_count": 0,
        "months": [],
        "collected_at": None,
        "data_sha256": None,
        "data_error": None,
        "env_stamp": env_path.stat().st_mtime_ns if env_path.is_file() else 0,
        "pipeline_stamp": tuple(
            (name, (ROOT_DIR / name).stat().st_mtime_ns)
            for name in ("rag_pipeline.py", "index_products.py", "product_search.py", "official_rag.py", "document_collection.py", "rag_config.toml", "document_queries.py", "select_documents.py", "candidate_search.py", "runtime_paths.py", *[str(p.relative_to(ROOT_DIR)) for p in sorted((ROOT_DIR / "examples/document_candidates").glob("*.json"))])
            if (ROOT_DIR / name).is_file()
        ),
    }
    try:
        raw = DATA_PATH.read_bytes()
        payload = json.loads(raw.decode("utf-8"))
        products = payload["products"]
        manifest_path = DB_PATH / "snapshot.json"
        if manifest_path.is_file():
            manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
            valid = manifest.get("status") == "success" and manifest.get("data_sha256") == hashlib.sha256(raw).hexdigest()
            info["index_present"] = info["index_present"] and valid
            info["index_count"] = manifest.get("product_count") if valid else None
            if not valid:
                info["index_error"] = "수집본과 색인이 다릅니다. index_products.py를 실행하세요."
        else:
            info["index_present"] = False
            info["index_error"] = "검증된 색인이 없습니다. index_products.py를 실행하세요."

        info.update({
            "product_count": len(products),
            "bank_count": len({p["base_info"]["fin_co_no"] for p in products}),
            "months": sorted({p["base_info"]["dcls_month"] for p in products}),
            "collected_at": payload.get("collected_at"),
            "data_sha256": hashlib.sha256(raw).hexdigest(),
            "bank_options": sorted({(p["base_info"]["fin_co_no"], p["base_info"]["kor_co_nm"])
                                    for p in products}, key=lambda pair: pair[1]),
            "term_options": sorted({int(option["save_trm"]) for p in products for option in p["rate_options"]}),
            "product_options": [(p["product_id"], p["base_info"]["kor_co_nm"] + " · " + " ".join(p["base_info"]["fin_prdt_nm"].split())) for p in products],
        })
    except (OSError, ValueError, KeyError, TypeError):
        info["data_error"] = "상품 수집본을 읽을 수 없습니다. FSSapi.py의 저장 결과를 확인하세요."
    return info


def load_cases() -> tuple[list[dict], str | None]:
    path = ROOT_DIR / "eval_questions.json"
    if not path.is_file():
        return list(DEVELOPMENT_CASES), None
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
        rows = payload.get("cases", []) if isinstance(payload, dict) else payload
        if not isinstance(rows, list):
            raise ValueError
        cases = []
        for row in rows:
            if not isinstance(row, dict) or not isinstance(row.get("question"), str):
                raise ValueError
            if not row["question"].strip() or not row.get("id"):
                raise ValueError
            cases.append({
                "id": str(row["id"]),
                "category": str(row.get("category", "평가")),
                "question": row["question"].strip(),
            })
        ids = [row["id"] for row in DEVELOPMENT_CASES + cases]
        if len(set(ids)) != len(ids):
            raise ValueError
        return list(DEVELOPMENT_CASES) + cases, None
    except (OSError, ValueError, TypeError):
        return list(DEVELOPMENT_CASES), "평가 질문 파일 형식을 확인하세요. 개발 확인 질문만 표시합니다."


def serialize_document(document) -> dict:
    metadata = {key: document.metadata.get(key) for key in SOURCE_FIELDS}
    metadata["source_url"] = safe_source_url(metadata.get("source_url"))
    return {"text": document.page_content, "metadata": metadata}


def cited_sources(answer: str, documents: list[dict]) -> tuple[list[dict], list[int]]:
    numbers = {
        int(number)
        for group in CITE_PATTERN.findall(answer)
        for number in group.split(",")
        if number.strip().isdigit()
    }
    used = [
        {"number": number, **document}
        for number, document in enumerate(documents, start=1)
        if number in numbers
    ]
    invalid = sorted(numbers - set(range(1, len(documents) + 1)))
    return used, invalid


def token_usage(handler, message=None) -> dict:
    rows = list(handler.usage_metadata.values())
    if not rows and message is not None and getattr(message, "usage_metadata", None):
        rows = [message.usage_metadata]
    return {
        key: sum(row.get(key, 0) for row in rows) if rows else None
        for key in ("input_tokens", "output_tokens", "total_tokens")
    }


def message_text(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        text = "\n".join(
            block.get("text", "") for block in content
            if isinstance(block, dict) and block.get("type") == "text"
        )
        if text:
            return text
    raise ValueError("답변 본문 형식을 확인할 수 없습니다.")


def friendly_error(error: BaseException) -> dict:
    status = getattr(error, "status_code", None)
    if isinstance(error, FilterConflict):
        message = str(error)
    elif isinstance(error, APIError):
        messages = {
            400: "GMS 요청 설정이나 모델 이름을 확인하세요.",
            401: ".env의 GMS_KEY를 확인하세요.",
            403: "GMS 모델 사용 권한을 확인하세요.",
            404: "GMS 주소 또는 모델 이름을 확인하세요.",
            429: "GMS 사용량·호출 제한에 도달했습니다. 잠시 후 다시 시도하세요.",
        }
        message = messages.get(status, "GMS 연결 또는 응답에 문제가 있습니다. 잠시 후 다시 시도하세요.")
    elif isinstance(error, (SystemExit, FileNotFoundError)):
        message = "RAG 색인이나 필수 설정을 확인하세요. 터미널에서 index_products.py를 실행할 수 있습니다."
    elif isinstance(error, ValueError):
        message = "응답 형식 또는 색인과 임베딩 모델 설정을 확인하세요."
    else:
        message = "요청을 완료하지 못했습니다. 설정과 데이터 상태를 확인하세요."
    return {"type": type(error).__name__, "http_status": status, "message": message}


class ComparisonService:
    """모델·그래프 연결만 재사용한다. 답변과 대화 이력은 공유하지 않는다."""

    def __init__(self):
        load_dotenv(ROOT_DIR / ".env", override=True)
        self.info = runtime_info()
        self._api_key = os.getenv("GMS_KEY", "").strip()
        self._model = None
        self._graph = None
        self._official_graph = None
        self._lock = threading.Lock()

    def _prepare(self, mode: str):
        if not self._api_key or not self.info["chat_model"]:
            raise SystemExit("GMS 설정이 필요합니다.")
        with self._lock:
            if mode == "baseline" and self._model is None:
                self._model = ChatOpenAI(
                    model=self.info["chat_model"], api_key=self._api_key,
                    base_url=GMS_BASE_URL, timeout=40, max_retries=2,
                )
            if mode == "fss_rag" and self._graph is None:
                if not self.info["index_present"]:
                    raise FileNotFoundError
                self._graph = build_rag_graph()
            if mode == "official_rag" and self._official_graph is None:
                if not self.info["index_present"]:
                    raise FileNotFoundError
                self._official_graph = build_official_graph()

    def run(
        self, mode: str, question: str, *, experiment_id: str,
        batch_id: str, case_id: str | None = None,
        on_progress: Callable[[str], None] | None = None,
        filters: dict | None = None,
    ) -> dict:
        if mode not in MODE_NAMES:
            raise ValueError("아직 연결되지 않은 비교 모드입니다.")
        question = question.strip()
        if not question:
            raise ValueError("질문을 입력하세요.")
        prompt = BASELINE_PROMPT if mode == "baseline" else OFFICIAL_PROMPT if mode == "official_rag" else RAG_PROMPT
        handler = UsageMetadataCallbackHandler()
        requested_filters = {key: value for key, value in (filters or {}).items()
                             if value is not None and value != [] and not (key == "include_unknown" and value is True)}
        requested_context = dict(requested_filters)
        if "bank_ids" in requested_context:
            bank_labels = dict(self.info.get("bank_options", []))
            requested_context["banks"] = [bank_labels.get(bank_id, bank_id) for bank_id in requested_context.pop("bank_ids")]
        if "product_ids" in requested_context:
            labels = dict(self.info.get("product_options", []))
            requested_context["products"] = [labels.get(pid, pid) for pid in requested_context.pop("product_ids")]
        record = {
            "schema_version": 1, "run_id": uuid.uuid4().hex,
            "experiment_id": experiment_id, "batch_id": batch_id,
            "started_at": now_kst(), "mode": mode, "mode_name": MODE_NAMES[mode],
            "question": question, "case_id": case_id, "status": "running",
            "answer": "", "documents": [], "sources": [], "invalid_citations": [],
            "retrieval_info": {},
            "config": {
                "provider": "SSAFY GMS", "chat_model": self.info["chat_model"],
                "embedding_model": self.info["embedding_model"] if mode != "baseline" else None,
                "top_k": TOP_K if mode != "baseline" else None,
                "system_prompt_sha256": fingerprint(prompt),
                "data_sha256": self.info["data_sha256"] if mode != "baseline" else None,
                "source_collected_at": self.info["collected_at"] if mode != "baseline" else None,
                "conversation_history_used": False,
                "requested_filters": requested_filters,
                "user_selected_conditions": requested_context,
                "retrieval_strategy": "official-rag-v2" if mode == "official_rag" else SEARCH_VERSION if mode == "fss_rag" else None,
            },
            "metrics": {
                "preparation_ms": 0.0, "elapsed_ms": None,
                "retrieval_ms": None, "generation_ms": None,
                "input_tokens": None, "output_tokens": None, "total_tokens": None,
            },
            "observed_models": [], "error": None,
        }
        prepare_start = time.perf_counter()
        run_start = None
        try:
            if on_progress:
                on_progress("모델과 검색 연결을 준비합니다")
            self._prepare(mode)
            record["metrics"]["preparation_ms"] = (time.perf_counter() - prepare_start) * 1000
            run_start = time.perf_counter()
            if mode == "baseline":
                if on_progress:
                    on_progress("외부 금융자료 없이 답변을 생성합니다")
                user_question = question + ("\n\n[사용자가 선택한 조건]\n" + json.dumps(requested_context, ensure_ascii=False)
                                            if requested_context else "")
                response = self._model.invoke(
                    [("system", BASELINE_PROMPT), ("human", user_question)],
                    config={"callbacks": [handler]},
                )
                record["answer"] = message_text(response)
                record["metrics"]["generation_ms"] = (time.perf_counter() - run_start) * 1000
                record["metrics"].update(token_usage(handler, response))
                observed = response.response_metadata.get("model_name")
                record["observed_models"] = [observed] if observed else []
            else:
                if on_progress:
                    on_progress("상품 공시와 공식 문서를 확인합니다" if mode == "official_rag" else "금융감독원 공시정보를 검색합니다")
                state = {"question": question, "documents": [], "answer": "", "filters": filters or {}, "retrieval_info": {}}
                last_update = run_start
                graph = self._official_graph if mode == "official_rag" else self._graph
                for update in graph.stream(
                    state, config={"callbacks": [] if mode == "official_rag" else [handler]}, stream_mode="updates",
                ):
                    for node_name, values in update.items():
                        if node_name not in {"retrieve", "generate"} or not isinstance(values, dict):
                            continue
                        current = time.perf_counter()
                        metric = "retrieval_ms" if node_name == "retrieve" else "generation_ms"
                        record["metrics"][metric] = (current - last_update) * 1000
                        last_update = current
                        state.update(values)
                        if node_name == "retrieve" and on_progress:
                            on_progress("검색한 근거를 읽고 답변을 생성합니다")
                if not isinstance(state["answer"], str):
                    raise ValueError
                record["answer"] = state["answer"]
                record["retrieval_info"] = state.get("retrieval_info", {})
                record["documents"] = [serialize_document(doc) for doc in state["documents"]]
                record["metrics"].update(state.get("answer_usage", {}) if mode == "official_rag" else token_usage(handler))
                if mode == "official_rag":
                    record["config"]["top_k"] = state.get("retrieval_info", {}).get("document_config", {}).get("top_k")
                    record["config"]["collections"] = ["product_meta", "product_docs"]
                if not state["documents"]:
                    record["metrics"].update(input_tokens=0, output_tokens=0, total_tokens=0)
                    record["retrieval_info"]["answer_model_skipped"] = True
                record["observed_models"] = ([state["answer_model"]] if state.get("answer_model") else []) if mode == "official_rag" else list(handler.usage_metadata)
            record["metrics"]["elapsed_ms"] = (time.perf_counter() - run_start) * 1000
            if not record["answer"].strip():
                raise ValueError
            record["sources"], record["invalid_citations"] = cited_sources(
                record["answer"], record["documents"],
            )
            record["status"] = "success"
        except (Exception, SystemExit) as error:
            record["status"] = "error"
            record["error"] = friendly_error(error)
            if run_start is None:
                record["metrics"]["preparation_ms"] = (time.perf_counter() - prepare_start) * 1000
            else:
                record["metrics"]["elapsed_ms"] = (time.perf_counter() - run_start) * 1000
            record["metrics"].update(token_usage(handler))
        record["finished_at"] = now_kst()
        return record


def persist_run(record: dict, directory: Path | None = None) -> Path:
    directory = directory or ROOT_DIR / "data" / "evaluations" / "runs"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f"{record['run_id']}.json"
    path.write_text(json.dumps(record, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def persist_review(run_id: str, review: dict, directory: Path | None = None) -> Path:
    if not re.fullmatch(r"[0-9a-f]{32}", run_id):
        raise ValueError("실행 ID 형식이 올바르지 않습니다.")
    directory = directory or ROOT_DIR / "data" / "evaluations" / "reviews"
    directory.mkdir(parents=True, exist_ok=True)
    payload = {"run_id": run_id, "reviewed_at": now_kst(), **review}
    path = directory / f"{run_id}_{uuid.uuid4().hex[:8]}.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def experiment_csv(records: list[dict], reviews: dict) -> str:
    fields = [
        "run_id", "case_id", "mode", "question", "status", "chat_model",
        "elapsed_ms", "preparation_ms", "retrieval_ms", "generation_ms",
        "input_tokens", "output_tokens", "total_tokens", "source_count",
        "facts_review", "sources_review", "uncertainty_review", "review_notes", "answer",
    ]
    stream = io.StringIO(newline="")
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for record in records:
        review = reviews.get(record["run_id"], {})
        row = {
            "run_id": record["run_id"], "case_id": record.get("case_id"),
            "mode": record["mode"], "question": record["question"],
            "status": record["status"], "chat_model": record["config"]["chat_model"],
            **{key: record["metrics"].get(key) for key in fields if key in record["metrics"]},
            "source_count": len(record["sources"]),
            "facts_review": review.get("facts"), "sources_review": review.get("sources"),
            "uncertainty_review": review.get("uncertainty"), "review_notes": review.get("notes"),
            "answer": record["answer"],
        }
        # CSV를 스프레드시트에서 열 때 질문·답변이 수식으로 실행되지 않게 한다.
        for key, value in row.items():
            if isinstance(value, str) and value.startswith(("=", "+", "-", "@", "\t", "\r")):
                row[key] = "'" + value
        writer.writerow(row)
    return stream.getvalue()

