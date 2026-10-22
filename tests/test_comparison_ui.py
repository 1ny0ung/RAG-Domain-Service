"""유료 API 없이 측정·근거 처리와 Streamlit의 실행 경계를 확인한다."""
from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch
from types import SimpleNamespace

import streamlit as st
from langchain_core.documents import Document
from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, LLMResult
from streamlit.testing.v1 import AppTest

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))
import comparison_service as service


def sample_info():
    return {
        "chat_model": "gpt-5.4-nano", "embedding_model": "text-embedding-3-small",
        "gms_configured": True, "index_present": True, "top_k": 3,
        "product_count": 39, "bank_count": 18, "months": ["202610"],
        "collected_at": "2026-10-21T15:00:00+09:00", "data_sha256": "snapshot-test",
        "data_error": None, "env_stamp": 123,
    }


def sample_document(name="테스트예금", product_id="deposit:test:1"):
    return Document(
        page_content="테스트용 공시 본문. 가입방법: 스마트폰.",
        metadata={
            "product_id": product_id, "product_type": "deposit",
            "bank_name": "테스트은행", "product_name": name, "dcls_month": "202610",
            "source_type": "fss_api", "source_name": "테스트 공시",
            "source_url": "https://example.org/api?auth=DO-NOT-LOG&product=1",
            "collected_at": "2026-10-21T15:00:00+09:00",
        },
    )


class RecordingModel:
    def __init__(self):
        self.messages = []

    def invoke(self, messages, config=None):
        self.messages.append(list(messages))
        message = AIMessage(
            content="일반 지식으로 설명하는 테스트 답변입니다.",
            usage_metadata={"input_tokens": 12, "output_tokens": 8, "total_tokens": 20},
            response_metadata={"model_name": "fake-model"},
        )
        response = LLMResult(generations=[[ChatGeneration(message=message)]])
        for handler in (config or {}).get("callbacks", []):
            handler.on_llm_end(response, run_id=uuid.uuid4())
        return message


class FakeVectorStore:
    def get(self, **kwargs):
        return {"ids": ["deposit:test:1"]}

    def similarity_search(self, **kwargs):
        return [sample_document(), sample_document("미인용예금", "deposit:test:2")]


class ServiceTests(unittest.TestCase):
    def setUp(self):
        self.patches = [
            patch.object(service, "load_dotenv"),
            patch.object(service, "runtime_info", return_value=sample_info()),
            patch.dict(os.environ, {"GMS_KEY": "FAKE-PRIVATE-KEY", "CHAT_MODEL": "gpt-5.4-nano"}),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])

    def run_args(self):
        return {"experiment_id": uuid.uuid4().hex, "batch_id": uuid.uuid4().hex}

    def test_baseline_receives_selected_bank_name_instead_of_an_opaque_bank_code(self):
        info = {**sample_info(), "bank_options": [("0010019", "광주은행")]}
        model = RecordingModel()
        with patch.object(service, "runtime_info", return_value=info), patch.object(service, "ChatOpenAI", return_value=model):
            result = service.ComparisonService().run("baseline", "조건에 맞는 예금을 알려줘", filters={"bank_ids": ["0010019"], "age": 25}, **self.run_args())
        self.assertIn("광주은행", model.messages[0][1][1])
        self.assertNotIn("0010019", model.messages[0][1][1])
        self.assertEqual(result["config"]["requested_filters"]["age"], 25)

    def test_empty_filtered_result_skips_answer_model_and_records_zero_tokens(self):
        import rag_pipeline
        model = RecordingModel()
        with patch.object(rag_pipeline, "get_vector_store", return_value=FakeVectorStore()), \
                patch.object(rag_pipeline, "ChatOpenAI", return_value=model), \
                patch.object(rag_pipeline, "ProductSearch") as search_factory:
            search_factory.return_value.search.return_value = SimpleNamespace(documents=[], info={"candidate_count": 0, "filters": {}})
            result = service.ComparisonService().run("fss_rag", "조건 불일치 상품", **self.run_args())
        self.assertEqual(model.messages, [])
        self.assertEqual(result["metrics"]["total_tokens"], 0)
        self.assertTrue(result["retrieval_info"]["answer_model_skipped"])

    def test_first_customer_question_plus_youth_form_is_a_successful_empty_result(self):
        import rag_pipeline
        model = RecordingModel()
        with patch.object(rag_pipeline, "get_vector_store", return_value=FakeVectorStore()), \
                patch.object(rag_pipeline, "ChatOpenAI", return_value=model):
            result = service.ComparisonService().run(
                "fss_rag", "첫 거래 고객에게 우대금리를 주는 예금을 찾아 줘.",
                filters={"months": [3, 6, 12], "channels": ["영업점"], "gender": "male",
                         "age": 25, "employment": "other", "bonus_topic": "youth"},
                **self.run_args(),
            )
        self.assertEqual(result["status"], "success", result.get("error"))
        self.assertEqual(result["retrieval_info"]["candidate_count"], 0)
        self.assertEqual(result["metrics"]["total_tokens"], 0)
        self.assertEqual(model.messages, [])
        self.assertIn("첫 거래·신규고객", result["answer"])
        self.assertIn("청년·MZ", result["answer"])

    def test_baseline_does_not_retrieve_or_reuse_previous_answers(self):
        model = RecordingModel()
        with patch.object(service, "ChatOpenAI", return_value=model), \
                patch.object(service, "build_rag_graph") as graph_factory:
            runner = service.ComparisonService()
            first = runner.run("baseline", "첫 질문", **self.run_args())
            second = runner.run("baseline", "두 번째 질문", **self.run_args())
        graph_factory.assert_not_called()
        self.assertEqual(first["status"], "success")
        self.assertEqual(second["metrics"]["total_tokens"], 20)
        self.assertEqual(model.messages[1], [
            ("system", service.BASELINE_PROMPT), ("human", "두 번째 질문"),
        ])
        self.assertNotIn("FAKE-PRIVATE-KEY", json.dumps(second, ensure_ascii=False))
        self.assertEqual(second["documents"], [])

    def test_real_graph_propagates_usage_and_returns_only_cited_sources(self):
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        import rag_pipeline
        message = AIMessage(
            content="스마트폰 가입이 가능합니다. [근거 1]",
            usage_metadata={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40},
            response_metadata={"model_name": "fake-rag-model"},
        )
        fake_model = GenericFakeChatModel(messages=iter([message]))
        with patch.object(rag_pipeline, "get_vector_store", return_value=FakeVectorStore()), \
                patch.object(rag_pipeline, "ChatOpenAI", return_value=fake_model), \
                patch.object(rag_pipeline, "ProductSearch") as search_factory:
            search_factory.return_value.search.return_value = SimpleNamespace(
                documents=[sample_document(), sample_document("미인용예금", "deposit:test:2")],
                info={"version": "structured-test"},
            )
            record = service.ComparisonService().run("fss_rag", "스마트폰 가입?", **self.run_args())
        self.assertEqual(record["status"], "success", record.get("error"))
        self.assertEqual(len(record["documents"]), 2)
        self.assertEqual(len(record["sources"]), 1)
        self.assertEqual(record["sources"][0]["number"], 1)
        self.assertEqual(record["metrics"]["total_tokens"], 40)
        self.assertIsNotNone(record["metrics"]["retrieval_ms"])
        self.assertIsNotNone(record["metrics"]["generation_ms"])
        self.assertNotIn("DO-NOT-LOG", json.dumps(record))

    def test_baseline_is_available_without_a_rag_index(self):
        info = sample_info()
        info["index_present"] = False
        with patch.object(service, "runtime_info", return_value=info), \
                patch.object(service, "ChatOpenAI", return_value=RecordingModel()):
            runner = service.ComparisonService()
            baseline = runner.run("baseline", "질문", **self.run_args())
            rag = runner.run("fss_rag", "질문", **self.run_args())
        self.assertEqual(baseline["status"], "success")
        self.assertEqual(rag["status"], "error")

    def test_citations_usage_and_safe_records(self):
        documents = [service.serialize_document(sample_document())]
        used, invalid = service.cited_sources("[근거 1, 4] [근거 1]", documents)
        self.assertEqual([source["number"] for source in used], [1])
        self.assertEqual(invalid, [4])
        handler = type("Handler", (), {"usage_metadata": {}})()
        self.assertIsNone(service.token_usage(handler)["total_tokens"])
        record = {
            "run_id": uuid.uuid4().hex, "case_id": None, "mode": "baseline",
            "question": "=1+1", "status": "success", "answer": "@SUM(1,2)",
            "config": {"chat_model": "test"}, "metrics": {}, "sources": [],
        }
        csv_text = service.experiment_csv([record], {})
        self.assertIn("'=1+1", csv_text)
        with tempfile.TemporaryDirectory() as temp:
            path = service.persist_run(record, Path(temp))
            self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["run_id"], record["run_id"])


class FakeUIService:
    def __init__(self):
        self.calls = []
        self.fail_mode = None

    def run(self, mode, question, **kwargs):
        self.calls.append((mode, question))
        if kwargs.get("on_progress"):
            kwargs["on_progress"]("테스트 응답을 준비합니다")
        documents = [service.serialize_document(sample_document())] if mode == "fss_rag" else []
        answer = "화면 테스트용 답변입니다." + (" [근거 1]" if documents else "")
        sources, invalid = service.cited_sources(answer, documents)
        return {
            "schema_version": 1, "run_id": uuid.uuid4().hex,
            "experiment_id": kwargs["experiment_id"], "batch_id": kwargs["batch_id"],
            "case_id": kwargs.get("case_id"), "question": question,
            "started_at": "2026-10-21T16:00:00+09:00", "finished_at": "2026-10-21T16:00:01+09:00",
            "mode": mode, "mode_name": service.MODE_NAMES[mode],
            "status": "error" if mode == self.fail_mode else "success",
            "answer": answer, "documents": documents, "sources": sources,
            "invalid_citations": invalid, "observed_models": ["fake"],
            "retrieval_info": {"candidate_count": 1, "selected_count": 1, "filters": {},
                "candidates": [{"bank_name": "테스트은행", "product_name": "테스트예금", "join_way": "스마트폰",
                                "status": "needs_confirmation", "pending": ["만 나이 확인 필요"]}]} if documents else {},
            "config": {"chat_model": "gpt-5.4-nano", "conversation_history_used": False},
            "metrics": {
                "preparation_ms": 5.0, "elapsed_ms": 1200.0,
                "retrieval_ms": 150.0 if documents else None, "generation_ms": 1050.0,
                "input_tokens": 30, "output_tokens": 10, "total_tokens": 40,
            },
            "error": {"message": "테스트 연결 오류", "type": "APIError", "http_status": 503}
                if mode == self.fail_mode else None,
        }


class UITests(unittest.TestCase):
    def setUp(self):
        st.cache_resource.clear()
        self.runner = FakeUIService()
        self.patches = [
            patch.object(service, "runtime_info", return_value=sample_info()),
            patch.object(service, "ComparisonService", return_value=self.runner),
            patch.object(service, "load_cases", return_value=(list(service.DEVELOPMENT_CASES), None)),
            patch.object(service, "persist_run"),
            patch.object(service, "persist_review"),
        ]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        self.addCleanup(st.cache_resource.clear)
        self.app = AppTest.from_file(str(APP_DIR / "app.py"), default_timeout=15).run()
        self.app.radio(key="app_view").set_value("A/B/C 비교").run()
        self.assertEqual(len(self.app.exception), 0)

    def test_startup_and_rerenders_do_not_call_models(self):
        self.assertEqual(self.runner.calls, [])
        self.app.run()
        self.assertEqual(self.runner.calls, [])
        self.app.selectbox(key="case_choice").select("DEV01").run()
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.app.text_area(key="question_draft").value, service.DEVELOPMENT_CASES[0]["question"])

    def test_compare_preserves_results_and_independent_questions(self):
        self.app.text_area(key="question_draft").set_value("같은 질문").run()
        self.app.button(key="run_compare").click().run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertEqual(self.runner.calls, [("baseline", "같은 질문"), ("fss_rag", "같은 질문")])
        self.app.run()
        self.assertEqual(len(self.runner.calls), 2)
        self.app.text_area(key="question_draft").set_value("새로운 질문").run()
        self.app.button(key="run_rag").click().run()
        self.assertEqual(len(self.app.exception), 0)
        active = self.app.session_state["active_experiment"]
        latest = self.app.session_state["experiments"][active]
        self.assertEqual(set(latest["results"]), {"fss_rag"})
        self.assertEqual(latest["question"], "새로운 질문")

    def test_partial_failure_keeps_successful_answer(self):
        self.runner.fail_mode = "fss_rag"
        self.app.text_area(key="question_draft").set_value("부분 실패 확인").run()
        self.app.button(key="run_compare").click().run()
        self.assertEqual(len(self.app.exception), 0)
        active = self.app.session_state["active_experiment"]
        results = self.app.session_state["experiments"][active]["results"]
        self.assertEqual(results["baseline"]["status"], "success")
        self.assertEqual(results["fss_rag"]["status"], "error")
        self.assertTrue(any("테스트 연결 오류" in error.value for error in self.app.error))

    def test_review_does_not_call_models_again(self):
        self.app.text_area(key="question_draft").set_value("검토 질문").run()
        self.app.button(key="run_compare").click().run()
        active = self.app.session_state["active_experiment"]
        record = self.app.session_state["experiments"][active]["results"]["baseline"]
        self.app.selectbox(key=f"{record['run_id']}_facts").select("정확")
        self.app.button(key="save_review").click().run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertEqual(len(self.runner.calls), 2)
        self.assertEqual(self.app.session_state["reviews"][record["run_id"]]["facts"], "정확")
        self.assertEqual(self.app.session_state["reviews"][record["run_id"]]["sources"], "해당없음")

    def test_profile_change_creates_new_comparison_for_same_question(self):
        self.app.text_area(key="question_draft").set_value("동일 질문").run()
        self.app.button(key="run_compare").click().run()
        self.app.number_input(key="filter_age").set_value(25)
        self.app.selectbox(key="filter_gender").select("female")
        self.app.button(key="run_rag").click().run()
        self.assertEqual(len(self.app.exception), 0)
        active = self.app.session_state["active_experiment"]
        experiment = self.app.session_state["experiments"][active]
        self.assertEqual(experiment["filters"]["age"], 25)
        self.assertEqual(experiment["filters"]["gender"], "female")
        self.assertEqual(set(experiment["results"]), {"fss_rag"})
        self.assertEqual(len(self.app.session_state["experiments"]), 2)


if __name__ == "__main__":
    unittest.main()

