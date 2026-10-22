import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from index_products import index_snapshot
from product_search import parse_query, ProductSearch
from candidate_search import search_candidates, web_candidates


class ExpandedTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.products = json.loads((ROOT / "data/deposits_all.json").read_text(encoding="utf-8"))["products"]

    def test_generic_deposit_does_not_pin_named_products(self):
        for q in ["스마트폰으로 가입할 12개월 정기예금", "저축은행 정기예금", "은행과 저축은행 정기예금"]:
            with self.subTest(q=q):
                plan = parse_query(q, self.products)
                self.assertEqual(plan.product_ids, [])
                self.assertIsNone(plan.block_reason)
        self.assertEqual(parse_query("저축은행 정기예금", self.products).financial_group, "030300")
        self.assertIsNone(parse_query("은행과 저축은행 정기예금", self.products).financial_group)

    def test_named_bank_product_and_savings_group_are_scoped(self):
        from test_product_search import RecordingVectorStore
        search = ProductSearch(RecordingVectorStore(self.products), ROOT / "data/deposits_all.json")
        result = search.search("SBI저축은행 12개월 스마트폰 정기예금", k=None)
        self.assertTrue(result.documents)
        self.assertTrue(all(d.metadata["bank_name"] == "SBI저축은행" for d in result.documents))
        result = search.search("저축은행 정기예금", k=None)
        self.assertEqual({d.metadata["product_id"] for d in result.documents},
                         {p["product_id"] for p in self.products if p["financial_group"] == "030300"})

    def test_rerun_index_does_not_embed_unchanged_or_keep_stale_products(self):
        product = self.products[0]
        payload = json.loads((ROOT / "data/deposits_all.json").read_text(encoding="utf-8"))
        payload["products"] = [product]
        docs = {product["product_id"]: product["search_text"].strip(), "obsolete": "old"}
        store = Mock()
        store.get.side_effect = lambda **kw: {"ids": list(docs), "documents": list(docs.values())}
        store.delete.side_effect = lambda ids: [docs.pop(pid) for pid in ids]
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp)/"data.json"
            path.write_text(json.dumps(payload), encoding="utf-8")
            report = index_snapshot(path, Path(temp)/"db", store=store)
            self.assertEqual(report["embedded_count"], 0)
            self.assertEqual(report["removed_count"], 1)
            store.add_documents.assert_not_called()
            store._collection.update.assert_called_once()


class CandidateSearchTests(unittest.TestCase):
    def test_generated_queries_are_used_before_selection_and_required_is_preserved(self):
        packet = {"product_id": "test", "official_domains": ["bank.test"], "required_product_document_ids": ["own"],
                  "candidates": [{"candidate_id": "own", "title": "상품설명서", "url": "https://bank.test/own"},
                    {"candidate_id": "hit", "title": "긴급출금 안내", "url": "https://bank.test/hit"},
                    {"candidate_id": "miss", "title": "주식거래", "url": "https://bank.test/miss"}]}
        with patch("candidate_search.search_enabled", return_value=False):
            result = search_candidates({"queries": [{"purpose": "question", "query": "긴급출금"}]}, packet, root=ROOT)
        self.assertEqual({c["candidate_id"] for c in result["candidates"]}, {"own", "hit"})
        self.assertEqual(result["search_report"]["queries"], ["긴급출금"])
        self.assertFalse(result["search_report"]["live_search_performed"])

    def test_naver_filters_domains_and_sanitizes_html_without_downloading_body(self):
        session = Mock()
        response = Mock(status_code=200)
        response.json.return_value = {"items": [{"title": "<b>설명서</b>", "link": "https://bank.test/doc.pdf", "description": "안내"},
                                               {"title": "가짜", "link": "https://bank.test.evil/doc.pdf"}]}
        session.get.return_value = response
        rows = web_candidates(["상품설명서"], ["bank.test"], session=session, sleep=lambda _: None)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["title"], "설명서")
        self.assertEqual(session.get.call_count, 1)

    def test_cached_search_does_not_repeat_http_and_never_serializes_credentials(self):
        packet = {"product_id": "test", "official_domains": ["bank.test"], "required_product_document_ids": ["own"],
                  "candidates": [{"candidate_id": "own", "title": "상품설명서", "url": "https://bank.test/own"}]}
        with tempfile.TemporaryDirectory() as temp, patch("candidate_search.search_enabled", return_value=True), \
                patch("candidate_search.web_candidates", return_value=[]) as web:
            first = search_candidates({"queries": ["상품설명서"]}, packet, root=temp)
            second = search_candidates({"queries": ["상품설명서"]}, packet, root=temp)
            self.assertTrue(first["search_report"]["live_search_performed"])
            self.assertFalse(second["search_report"]["live_search_performed"])
            self.assertTrue(second["search_report"]["cache_hit"])
            self.assertEqual(web.call_count, 1)


class EvidencePromptTests(unittest.TestCase):
    def test_special_table_instructions_are_only_added_for_actual_pdf_table(self):
        from langchain_core.documents import Document
        from official_rag import table_rules
        fss = Document(page_content="만기 후 0.1%, 12개월 기본금리 3%", metadata={"source_type": "fss_api"})
        self.assertEqual(table_rules([fss]), "")
        pdf = Document(page_content="예치기간 적용금리 최저보장금리", metadata={"source_type": "official_pdf"})
        self.assertIn("세 열", table_rules([pdf]))
