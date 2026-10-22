"""외부 API 없이 앱의 문서 검색 준비 버튼과 실행 경계를 검증한다."""
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

import streamlit as st
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import comparison_service
import document_panel
import document_workflow as workflow


def sample_plan(product, question):
    return {"product_id": product["product_id"], "question": question,
            "queries": [{"purpose": "product", "query": "공식 상품설명서 검색어"},
                        {"purpose": "question", "query": "질문 관련 조항 검색어"}]}


def sample_selection(product, question, packet):
    decisions = [{**candidate, "selected": candidate["candidate_id"] == "C01",
                  "llm_selected": candidate["candidate_id"] == "C01", "reason": "화면 연결 검증용 선별 이유",
                  "required_product_document": candidate["candidate_id"] == "C01"}
                 for candidate in packet["candidates"]]
    return {"product_id": product["product_id"], "question": question, "decisions": decisions,
            "candidate_count": len(decisions), "selected_count": 1,
            "selected_documents": [decisions[0]]}


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.products, self.packets, _ = workflow.load_document_catalog()
        self.product = next(p for p in self.products if p["product_id"] in self.packets)

    def test_missing_candidates_runs_only_query_generation(self):
        with patch.object(workflow, "build_query_plan", side_effect=sample_plan) as queries, \
                patch.object(workflow, "select_documents") as selector:
            result = workflow.run_document_workflow(self.product, "확인할 질문", None)
        self.assertEqual(result["status"], "awaiting_candidates")
        self.assertEqual(result["query_plan"]["product_id"], self.product["product_id"])
        self.assertFalse(result["live_search_performed"])
        self.assertFalse(result["body_collection_completed"])
        self.assertFalse(result["indexing_completed"])
        queries.assert_called_once()
        selector.assert_not_called()

    def test_other_product_packet_stops_before_any_model_call(self):
        packet = deepcopy(self.packets[self.product["product_id"]])
        packet["product_id"] = "another-product"
        with patch.object(workflow, "build_query_plan") as queries, \
                patch.object(workflow, "select_documents") as selector:
            result = workflow.run_document_workflow(self.product, "확인할 질문", packet)
        self.assertEqual(result["status"], "error")
        queries.assert_not_called()
        selector.assert_not_called()


class IntegratedDocumentUITests(unittest.TestCase):
    def setUp(self):
        from test_comparison_ui import FakeUIService, sample_info
        st.cache_resource.clear()
        self.runner = FakeUIService()
        info = sample_info()
        info["product_options"] = [("deposit:0015130:10-01-20-388-0002", "카카오뱅크 정기예금")]
        self.patches = [patch.object(comparison_service, "runtime_info", return_value=info),
                        patch.object(comparison_service, "ComparisonService", return_value=self.runner),
                        patch.object(comparison_service, "persist_run"), patch.object(comparison_service, "persist_review")]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        self.addCleanup(st.cache_resource.clear)
        self.app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=15).run()
        self.app.radio(key="app_view").set_value("A/B/C 비교").run()
        self.assertEqual(len(self.app.exception), 0)

    def test_one_question_runs_all_three_answer_modes(self):
        self.app.text_area(key="question_draft").set_value("카카오뱅크 정기예금 중도해지").run()
        self.app.button(key="run_compare_all").click().run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertEqual(self.runner.calls, [("baseline", "카카오뱅크 정기예금 중도해지"),
                                            ("fss_rag", "카카오뱅크 정기예금 중도해지"),
                                            ("official_rag", "카카오뱅크 정기예금 중도해지")])
        self.app.run()
        self.assertEqual(len(self.runner.calls), 3)

    def test_official_answer_has_no_separate_preparation_button(self):
        self.assertFalse(any(button.key == "run_documents" for button in self.app.button))
        self.app.selectbox(key="filter_product").select("deposit:0015130:10-01-20-388-0002")
        self.app.text_area(key="question_draft").set_value("중도해지 이율").run()
        self.app.button(key="run_official").click().run()
        self.assertEqual(len(self.app.exception), 0)
        active = self.app.session_state["active_experiment"]
        experiment = self.app.session_state["experiments"][active]
        self.assertEqual(experiment["filters"]["product_ids"], ["deposit:0015130:10-01-20-388-0002"])
        self.assertEqual(set(experiment["results"]), {"official_rag"})

    def test_failed_official_mode_keeps_baseline_and_fss_results(self):
        self.runner.fail_mode = "official_rag"
        self.app.text_area(key="question_draft").set_value("같은 질문").run()
        self.app.button(key="run_compare_all").click().run()
        self.assertEqual(len(self.app.exception), 0)
        active = self.app.session_state["active_experiment"]
        results = self.app.session_state["experiments"][active]["results"]
        self.assertEqual(results["baseline"]["status"], "success")
        self.assertEqual(results["fss_rag"]["status"], "success")
        self.assertEqual(results["official_rag"]["status"], "error")


if __name__ == "__main__":
    unittest.main()
