"""화면과 독립적인 조건 검색·상품별 RAG 상담. 대화 상태는 UI 세션이 관리한다."""
import os
import re
import threading
import time
import uuid

from dotenv import load_dotenv

from comparison_service import cited_sources, friendly_error, now_kst, serialize_document
from index_products import DATA_PATH, ROOT_DIR, get_vector_store
from official_rag import build_official_graph
from product_catalog import ProductCatalog
from product_search import ProductSearch


class ProductService:
    def __init__(self):
        load_dotenv(ROOT_DIR / ".env", override=True)
        self.catalog = ProductCatalog()
        self._searcher = None
        self._graph = None
        self._lock = threading.Lock()

    def search(self, question, filters=None):
        if not question.strip():
            raise ValueError("찾고 싶은 상품 조건을 입력하세요.")
        with self._lock:
            if self._searcher is None:
                self._searcher = ProductSearch(get_vector_store(), DATA_PATH)
        return self._searcher.search(question.strip(), filters, k=None)

    def answer(self, product_id, question, history=None, on_progress=None):
        record = {"run_id": uuid.uuid4().hex, "product_id": product_id, "question": question.strip(),
                  "status": "running", "answer": "", "sources": [], "documents": [],
                  "invalid_citations": [], "retrieval_info": {}, "error": None,
                  "started_at": now_kst(), "metrics": {}}
        start = time.perf_counter()
        try:
            self.catalog.product(product_id)
            if not question.strip() or len(question) > 3000:
                raise ValueError("질문은 1~3000자로 입력하세요.")
            history = history or []
            if any(m.get("product_id") != product_id or m.get("role") not in {"user", "assistant"}
                   or not isinstance(m.get("content"), str) for m in history):
                raise ValueError("선택 상품의 대화 기록을 확인하세요.")
            recent = [{"role": m["role"], "content": re.sub(r"\[근거\s*[\d,\s]+\]", "", m["content"])[:2000]}
                      for m in history[-6:]]
            if not os.getenv("GMS_KEY", "").strip():
                raise FileNotFoundError("GMS 설정 필요")
            if on_progress:
                on_progress("선택 상품의 자료를 준비합니다")
            with self._lock:
                if self._graph is None:
                    self._graph = build_official_graph()
            prepared = time.perf_counter()
            state = {"question": question.strip(), "selected_product_id": product_id,
                     "history": recent, "on_progress": on_progress, "filters": {"product_ids": [product_id]},
                     "documents": [], "answer": "", "retrieval_info": {}}
            last = prepared
            for update in self._graph.stream(state, stream_mode="updates"):
                for node, values in update.items():
                    if node not in {"retrieve", "generate"}:
                        continue
                    current = time.perf_counter()
                    record["metrics"]["retrieval_ms" if node == "retrieve" else "generation_ms"] = (current - last) * 1000
                    last = current
                    state.update(values)
            if not isinstance(state["answer"], str) or not state["answer"].strip():
                raise ValueError("답변 본문 없음")
            record["answer"] = state["answer"]
            record["retrieval_info"] = state["retrieval_info"]
            record["documents"] = [serialize_document(doc) for doc in state["documents"]]
            record["sources"], record["invalid_citations"] = cited_sources(record["answer"], record["documents"])
            record["metrics"].update(state.get("answer_usage", {}))
            record["metrics"]["preparation_ms"] = (prepared - start) * 1000
            record["history_messages_used"] = len(recent)
            record["status"] = "success"
        except (Exception, SystemExit) as error:
            record["status"] = "error"
            record["error"] = friendly_error(error)
        record["metrics"]["elapsed_ms"] = (time.perf_counter() - start) * 1000
        record["finished_at"] = now_kst()
        return record
