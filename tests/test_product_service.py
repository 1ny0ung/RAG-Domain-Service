"""상품 범위·대화 분리·비교 공시값과 UI 연결을 외부 API 없이 검증한다."""
import os
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import streamlit as st
from langchain_core.messages import AIMessage
from streamlit.testing.v1 import AppTest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import comparison_service
import official_rag
import product_panel
import product_service
from comparison_service import serialize_document
from product_catalog import FINANCIAL_NOTICE, ProductCatalog, product_history
from product_search import ProductSearch

WOORI = "deposit:0010001:WR0001B"
KAKAO = "deposit:0015130:10-01-20-388-0002"


class CatalogTests(unittest.TestCase):
    def setUp(self):
        self.catalog = ProductCatalog(ROOT / "data/bank_deposits_page1.json")

    def test_bank_menu_contains_only_its_collected_products(self):
        products = self.catalog.bank_products("0010001")
        self.assertTrue(products)
        self.assertTrue(all(p["base_info"]["fin_co_no"] == "0010001" for p in products))
        self.assertEqual(len(self.catalog.bank_products()), 39)

    def test_comparison_keeps_base_and_max_separate_and_does_not_invent_missing_term(self):
        only_year = next(p for p in self.catalog.products if {int(o["save_trm"]) for o in p["rate_options"]} == {12})
        result = self.catalog.comparison([WOORI, only_year["product_id"]], 36)
        missing = next(r for r in result["rows"] if r["상품"] == " ".join(only_year["base_info"]["fin_prdt_nm"].split()))
        self.assertEqual(missing["금리 유형"], "해당 기간 미공시")
        self.assertEqual(missing["기본금리"], "미공시")
        option = next(o for o in self.catalog.product(WOORI)["rate_options"] if o["save_trm"] == "36")
        self.assertEqual(result["rows"][0]["기본금리"], f"{option['intr_rate']:g}%")
        changed = deepcopy(self.catalog.product(WOORI))
        changed["rate_options"][0]["intr_rate"] = None
        self.catalog.by_id[WOORI] = changed
        row = self.catalog.comparison([WOORI, KAKAO], int(changed["rate_options"][0]["save_trm"]))["rows"][0]
        self.assertEqual(row["기본금리"], "미공시")
        self.assertNotEqual(row["최고금리"], "미공시")
        with self.assertRaises(ValueError):
            self.catalog.comparison([WOORI, WOORI], 12)

    def test_history_uses_only_selected_product_and_skips_errors(self):
        messages = [{"product_id": WOORI, "role": "user", "content": "첫 질문"},
                    {"product_id": WOORI, "role": "assistant", "content": "답변"},
                    {"product_id": KAKAO, "role": "user", "content": "다른 상품 정보"},
                    {"product_id": WOORI, "role": "assistant", "content": "연결 실패", "error": True}]
        selected = product_history({WOORI: messages, KAKAO: [messages[2]]}, WOORI)
        self.assertEqual([m["content"] for m in selected], ["첫 질문", "답변"])


class GraphAndServiceTests(unittest.TestCase):
    def test_selected_product_metadata_is_always_used_without_reapplying_search_filters(self):
        catalog = ProductCatalog(ROOT / "data/bank_deposits_page1.json")
        doc = catalog.document(WOORI)
        store = Mock()
        store.get.return_value = {"ids": [WOORI], "documents": [doc.page_content], "metadatas": [doc.metadata]}
        searcher = Mock(products=catalog.products)
        model = Mock()
        model.invoke.return_value = AIMessage(content="선택 상품의 가입방법을 확인했습니다. [근거 1]",
            usage_metadata={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40})
        with patch.object(official_rag, "get_vector_store", return_value=store), \
                patch.object(official_rag, "ProductSearch", return_value=searcher), \
                patch.object(official_rag, "ChatOpenAI", return_value=model), \
                patch.dict(os.environ, {"GMS_KEY": "test-only"}):
            result = official_rag.build_official_graph().invoke({"question": "그럼 스마트폰으로 가입할 수 있어?",
                "selected_product_id": WOORI, "history": [{"role": "user", "content": "가입방법을 알려줘"}], "filters": {}})
        searcher.search.assert_not_called()
        self.assertEqual(result["documents"], [doc])
        self.assertEqual(result["retrieval_info"]["scope"], "selected_product")
        messages = model.invoke.call_args.args[0]
        self.assertIn(("user", "가입방법을 알려줘"), messages)
        self.assertEqual(result["answer_usage"]["total_tokens"], 40)

    def test_service_rejects_other_product_history_before_model_calls(self):
        with patch.object(product_service, "load_dotenv"), patch.object(product_service, "build_official_graph") as builder:
            runner = product_service.ProductService()
            result = runner.answer(WOORI, "이어서 질문", [{"product_id": KAKAO, "role": "user", "content": "PRIVATE-OTHER-PRODUCT"}])
        self.assertEqual(result["status"], "error")
        builder.assert_not_called()
        self.assertNotIn("PRIVATE-OTHER-PRODUCT", str(result))


class FilterStore:
    def similarity_search_with_score(self, question, k, filter):
        catalog = ProductCatalog(ROOT / "data/bank_deposits_page1.json")
        return [(catalog.document(pid), float(i)) for i, pid in enumerate(filter["product_id"]["$in"])]


class FakeProductService:
    def __init__(self):
        self.catalog = ProductCatalog(ROOT / "data/bank_deposits_page1.json")
        self.calls = []
        self.search_calls = []
        self.fail = False

    def search(self, question, filters):
        self.search_calls.append((question, filters))
        return ProductSearch(FilterStore(), ROOT / "data/bank_deposits_page1.json").search(question, filters, k=None)

    def answer(self, pid, question, history=None, on_progress=None):
        self.calls.append((pid, question, list(history or [])))
        source = {"number": 1, **serialize_document(self.catalog.document(pid))}
        return {"status": "error" if self.fail else "success", "answer": "상품별 테스트 답변입니다. [근거 1]",
                "sources": [source], "invalid_citations": [], "retrieval_info": {},
                "error": {"message": "연결을 다시 확인하세요."} if self.fail else None,
                "metrics": {"elapsed_ms": 100}}


class ProductUITests(unittest.TestCase):
    def setUp(self):
        from test_comparison_ui import FakeUIService, sample_info
        st.cache_resource.clear()
        self.runner = FakeProductService()
        self.comparison = FakeUIService()
        self.patches = [patch.object(comparison_service, "runtime_info", return_value=sample_info()),
                       patch.object(product_panel, "get_product_service", return_value=self.runner),
                       patch.object(product_panel, "get_catalog", return_value=self.runner.catalog),
                       patch.object(comparison_service, "ComparisonService", return_value=self.comparison)]
        for item in self.patches:
            item.start()
        self.addCleanup(lambda: [item.stop() for item in reversed(self.patches)])
        self.addCleanup(st.cache_resource.clear)
        self.app = AppTest.from_file(str(ROOT / "app.py"), default_timeout=15).run()
        self.assertEqual(len(self.app.exception), 0)

    def select(self, pid):
        bank = self.runner.catalog.product(pid)["base_info"]["fin_co_no"]
        self.app.selectbox(key="service_bank").select(bank).run()
        self.app.selectbox(key="browse_product").select(pid).run()

    def test_default_service_bank_changes_and_rerenders_make_no_api_calls(self):
        self.assertEqual(self.app.radio(key="app_view").value, "상품 서비스")
        self.select(WOORI)
        options = self.app.selectbox(key="browse_product").options
        self.assertTrue(all("우리은행" in label or label == "상품을 선택하세요" for label in options))
        self.app.run()
        self.assertEqual(self.runner.calls, [])
        self.assertEqual(self.runner.search_calls, [])
        self.assertTrue(any("금융 전문가의 조언을 대신하지 않습니다" in element.value for element in self.app.info))

    def test_bank_product_switch_restores_its_own_chat_and_followup_context(self):
        self.select(WOORI)
        self.app.chat_input(key=f"product_chat_{WOORI}").set_value("가입방법을 알려줘").run()
        self.select(KAKAO)
        self.app.chat_input(key=f"product_chat_{KAKAO}").set_value("중도해지 질문").run()
        self.assertEqual(self.runner.calls[-1][2], [])
        self.select(WOORI)
        self.assertEqual(len(self.app.chat_message), 2)
        self.app.chat_input(key=f"product_chat_{WOORI}").set_value("그럼 방문 없이 가능해?").run()
        self.assertEqual(len(self.app.exception), 0)
        context = self.runner.calls[-1][2]
        self.assertTrue(all(m["product_id"] == WOORI for m in context))
        self.assertEqual(len(context), 2)
        self.app.radio(key="app_view").set_value("A/B/C 비교").run()
        self.app.radio(key="app_view").set_value("상품 서비스").run()
        self.assertEqual(self.app.session_state["active_product"], WOORI)
        self.assertEqual(self.app.selectbox(key="service_bank").value, "0010001")
        self.assertEqual(self.app.selectbox(key="browse_product").value, WOORI)
        self.assertEqual(len(self.app.chat_message), 4)
        self.assertEqual(self.comparison.calls, [])

    def test_condition_result_opens_same_product_chat_without_creating_an_answer(self):
        self.app.text_input(key="service_search_query").set_value("스마트폰으로 가입할 수 있는 12개월 예금")
        self.app.button(key="service_search_submit").click().run()
        self.assertEqual(len(self.app.exception), 0)
        rows = self.app.session_state["service_search_result"]["info"]["candidates"]
        pid = rows[0]["product_id"]
        self.app.button(key=f"candidate_chat_{pid}").click().run()
        self.assertEqual(self.app.session_state["active_product"], pid)
        self.assertEqual(self.app.selectbox(key="browse_product").value, pid)
        self.assertEqual(self.runner.calls, [])

    def test_comparison_has_sources_and_never_calls_the_model(self):
        self.app.multiselect(key="service_compare_ids").set_value([WOORI, KAKAO]).run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertTrue(any("상품 비교의 공시 근거" in e.label for e in self.app.expander))
        self.app.button(key=f"comparison_chat_{KAKAO}").click().run()
        self.assertEqual(self.app.session_state["active_product"], KAKAO)
        self.assertEqual(self.runner.calls, [])

    def test_chat_error_preserves_other_product_history(self):
        self.select(WOORI)
        self.app.chat_input(key=f"product_chat_{WOORI}").set_value("첫 질문").run()
        self.select(KAKAO)
        self.runner.fail = True
        self.app.chat_input(key=f"product_chat_{KAKAO}").set_value("연결 오류 확인").run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertEqual(len(self.app.session_state["product_threads"][WOORI]), 2)
        self.assertTrue(any("연결을 다시 확인" in e.value for e in self.app.error))

    def test_chat_connection_setup_error_is_safe_and_keeps_the_question(self):
        self.select(WOORI)
        with patch.object(product_panel, "get_product_service", side_effect=RuntimeError("PRIVATE-SETUP-DETAIL")):
            self.app.chat_input(key=f"product_chat_{WOORI}").set_value("가입 질문").run()
        self.assertEqual(len(self.app.exception), 0)
        self.assertTrue(self.app.error)
        self.assertFalse(any("PRIVATE-SETUP-DETAIL" in e.value for e in self.app.error))
        self.assertEqual(len(self.app.session_state["product_threads"][WOORI]), 2)


if __name__ == "__main__":
    unittest.main()
