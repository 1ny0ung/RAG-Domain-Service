"""실제 공시 수집본의 경계 조건을 API 호출 없이 검증한다."""
import json
from copy import deepcopy
import sys
import unittest
from pathlib import Path

from langchain_core.documents import Document

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from product_search import ProductSearch, FilterConflict, SearchPlan, eligibility, parse_query


class RecordingVectorStore:
    def __init__(self, products):
        self.products = products
        self.calls = []

    def similarity_search_with_score(self, query, k, filter):
        ids = set(filter["product_id"]["$in"])
        self.calls.append({"query": query, "ids": ids, "k": k})
        return [(Document(page_content=p["search_text"], metadata={"product_id": p["product_id"]}), float(index))
                for index, p in enumerate(reversed(self.products)) if p["product_id"] in ids][:k]


class ProductSearchTests(unittest.TestCase):
    def setUp(self):
        self.path = ROOT / "data/bank_deposits_page1.json"
        self.products = json.loads(self.path.read_text(encoding="utf-8"))["products"]
        self.lookup = {p["product_id"]: p for p in self.products}
        self.store = RecordingVectorStore(self.products)
        self.search = ProductSearch(self.store, self.path)

    def test_bank_term_and_channel_are_filtered_before_semantic_search(self):
        result = self.search.search("광주은행에서 스마트폰으로 가입할 수 있는 36개월 단리 예금을 찾아줘.", k=None)
        expected = {"deposit:0010019:TD11300031000"}
        self.assertEqual({d.metadata["product_id"] for d in result.documents}, expected)
        self.assertEqual(self.store.calls[0]["ids"], expected)

    def test_bank_alias_and_conflicting_explicit_form(self):
        result = self.search.search("SC제일은행 예금을 찾아줘", k=None)
        self.assertEqual([d.metadata["product_id"] for d in result.documents], ["deposit:0010002:00320342"])
        with self.assertRaises(FilterConflict):
            self.search.search("광주은행 예금", {"bank_ids": ["0014807"]})

    def test_excluded_bank_and_unknown_bank_are_not_silently_ignored(self):
        result = self.search.search("우리은행은 제외하고 예금을 찾아줘", k=None)
        self.assertNotIn("deposit:0010001:WR0001B", {d.metadata["product_id"] for d in result.documents})
        count = len(self.store.calls)
        result = self.search.search("가상없는은행 정기예금", k=None)
        self.assertEqual(result.documents, [])
        self.assertEqual(len(self.store.calls), count)

    def test_no_branch_visit_does_not_remove_products_with_mobile_and_branch(self):
        result = self.search.search("영업점 방문 없이 스마트폰으로 가입할 수 있는 예금을 찾아줘", k=None)
        ids = {d.metadata["product_id"] for d in result.documents}
        self.assertEqual(len(ids), 38)
        self.assertIn("deposit:0010020:101272000058", ids)
        self.assertNotIn("deposit:0010017:01030500510002", ids)

    def test_two_named_products_of_different_name_length_can_be_compared(self):
        result = self.search.search("WON플러스예금과 카카오뱅크 정기예금을 비교해줘", k=None)
        self.assertEqual({d.metadata["product_id"] for d in result.documents},
                         {"deposit:0010001:WR0001B", "deposit:0015130:10-01-20-388-0002"})

    def test_women_product_age_boundary_and_missing_profile(self):
        product = self.lookup["deposit:0010019:TD11300027000"]
        self.assertEqual(eligibility(product, SearchPlan(age=25, gender="male"))["status"], "excluded")
        self.assertEqual(eligibility(product, SearchPlan(age=17, gender="female"))["status"], "excluded")
        self.assertEqual(eligibility(product, SearchPlan(age=18, gender="female"))["status"], "passes_known_conditions")
        self.assertEqual(eligibility(product, SearchPlan(gender="female"))["status"], "needs_confirmation")
        result = self.search.search("미즈월복리정기예금", {"age": 17, "gender": "female"})
        self.assertEqual(result.documents, [])
        self.assertEqual(self.store.calls, [])

    def test_youth_bonus_age_is_separate_from_general_join_age(self):
        product = self.lookup["deposit:0013175:10-003-1387-0001"]
        self.assertEqual(eligibility(product, SearchPlan(age=35))["status"], "passes_known_conditions")
        inside = self.search.search("청년 우대 예금을 찾아줘", {"age": 25})
        self.assertEqual([d.metadata["product_id"] for d in inside.documents], [product["product_id"]])
        self.assertEqual(inside.info["candidates"][0]["status"], "passes_known_conditions")
        outside = self.search.search("청년 우대 예금을 찾아줘", {"age": 35})
        self.assertEqual(outside.documents, [])
        unknown = self.search.search("청년 우대 예금을 찾아줘")
        self.assertEqual(unknown.info["candidates"][0]["status"], "needs_confirmation")

    def test_employee_does_not_prove_salary_transfer(self):
        result = self.search.search("급여이체 우대 예금을 찾아줘", {"employment": "salaried"}, k=None)
        self.assertTrue(result.documents)
        for row in result.info["candidates"]:
            self.assertEqual(row["status"], "needs_confirmation")
            self.assertTrue(any("실적 확인 필요" in reason for reason in row["pending"]))

    def test_business_exclusion_and_existing_account_requirement(self):
        result = self.search.search("IBK기업은행 예금을 찾아줘", {"employment": "self_employed"})
        self.assertEqual(result.documents, [])
        toss = self.lookup["deposit:0017801:1001202000002"]
        self.assertEqual(eligibility(toss, SearchPlan(age=25))["status"], "needs_confirmation")

    def test_unknown_exclusion_and_out_of_scope_do_not_backfill(self):
        result = self.search.search("미즈월복리정기예금", {"gender": "female", "include_unknown": False})
        self.assertEqual(result.documents, [])
        result = self.search.search("주택담보대출 상품의 중도상환수수료를 비교해줘.")
        self.assertEqual(result.documents, [])
        self.assertEqual(self.store.calls, [])

    def test_full_candidate_table_is_separate_from_top3_context(self):
        result = self.search.search("스마트폰으로 가입할 수 있는 정기예금을 찾아줘.")
        self.assertEqual(len(result.documents), 3)
        self.assertEqual(result.info["candidate_count"], 38)
        self.assertEqual(result.info["selected_count"], 3)

    def test_first_customer_text_rerank_does_not_read_benchmark_labels(self):
        result = self.search.search("첫 고객에게 우대 금리를 주는 예금을 찾아 줘.", k=None)
        flags = [row["bonus_relevance"] for row in result.info["candidates"]]
        self.assertEqual(flags, sorted(flags, reverse=True))
        self.assertEqual(sum(flags), 6)

    def test_user_first_customer_question_and_youth_form_are_combined(self):
        filters = {"months": [3, 6, 12], "channels": ["영업점"], "gender": "male",
                   "age": 25, "employment": "other", "bonus_topic": "youth", "include_unknown": True}
        result = self.search.search("첫 거래 고객에게 우대금리를 주는 예금을 찾아 줘.", filters)
        self.assertEqual(set(result.info["filters"]["bonus_topics"]), {"first_customer", "youth"})
        self.assertEqual(result.documents, [])
        self.assertIn("첫 거래·신규고객", result.info["empty_reason"])
        self.assertIn("청년·MZ", result.info["empty_reason"])
        self.assertEqual(self.store.calls, [])

    def test_topic_merge_is_symmetric_and_multiple_question_topics_are_retained(self):
        forward = parse_query("첫 거래 우대 예금", self.products, {"bonus_topic": "youth"})
        reverse = parse_query("청년 우대 예금", self.products, {"bonus_topic": "first_customer"})
        natural = parse_query("첫 거래와 청년 우대가 모두 있는 예금", self.products)
        self.assertEqual(forward.bonus_topics, reverse.bonus_topics)
        self.assertEqual(forward.bonus_topics, natural.bonus_topics)
        repeated = parse_query("첫 거래 우대", self.products, {"bonus_topic": "first_customer"})
        self.assertEqual(repeated.bonus_topics, ["first_customer"])
        negative = parse_query("첫 거래 청년 우대, 급여이체는 어려워", self.products)
        self.assertNotIn("salary", negative.bonus_topics)

    def test_both_bonus_clauses_must_belong_to_the_same_product(self):
        template = self.lookup["deposit:0013175:10-003-1387-0001"]
        products = []
        for label, text in [("both", "첫 거래 고객 우대 0.1%p\n만 19~34세 MZ고객 우대 0.1%p"),
                            ("first", "첫 거래 고객 우대 0.1%p"),
                            ("youth", "만 19~34세 MZ고객 우대 0.1%p")]:
            product = deepcopy(template)
            product["product_id"] = "deposit:test:" + label
            product["base_info"]["spcl_cnd"] = text
            products.append(product)
        store = RecordingVectorStore(products)
        self.search.products = products
        self.search.vector_store = store
        result = self.search.search("첫 거래 청년 우대", {"age": 25}, k=None)
        self.assertEqual([d.metadata["product_id"] for d in result.documents], ["deposit:test:both"])
        self.assertEqual(store.calls[0]["ids"], {"deposit:test:both"})
        result = self.search.search("첫 거래 청년 우대", {"age": 35}, k=None)
        self.assertEqual(result.documents, [])

    def test_real_profile_conflicts_are_still_rejected(self):
        with self.assertRaises(FilterConflict):
            parse_query("만 40세 첫 거래 우대", self.products, {"age": 25, "bonus_topic": "youth"})
        with self.assertRaises(FilterConflict):
            parse_query("여성 첫 거래 우대", self.products, {"gender": "male", "bonus_topic": "youth"})


if __name__ == "__main__":
    unittest.main()
