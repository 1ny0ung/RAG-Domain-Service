"""공식 문서 캐시·색인·근거 병합의 경계를 외부 API 없이 확인한다."""
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

from langchain_core.documents import Document
from langchain_core.messages import AIMessage

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import document_collection as collection
import official_rag
from comparison_service import cited_sources, serialize_document


class MemoryStore:
    def __init__(self):
        self.docs = {}
        self.add_calls = 0
        self.search_calls = []

    def get(self, ids=None, where=None, include=None, **kwargs):
        rows = {key: doc for key, doc in self.docs.items() if ids is None or key in ids}
        if where:
            conditions = where.get("$and", [where])
            rows = {key: doc for key, doc in rows.items() if all(
                doc.metadata.get(name) == value for part in conditions for name, value in part.items())}
        return {"ids": list(rows), "documents": [doc.page_content for doc in rows.values()],
                "metadatas": [doc.metadata for doc in rows.values()]}

    def add_documents(self, docs, ids):
        self.add_calls += 1
        self.docs.update(zip(ids, docs))

    def delete(self, ids):
        for key in ids:
            self.docs.pop(key, None)

    def similarity_search(self, query, k, filter):
        self.search_calls.append(filter)
        active = set(filter["chunk_id"]["$in"])
        return [doc for key, doc in self.docs.items() if key in active][:k]


class OfficialDocumentTests(unittest.TestCase):
    def setUp(self):
        products = json.loads((ROOT / "data/bank_deposits_page1.json").read_text(encoding="utf-8"))["products"]
        self.product = next(p for p in products if p["product_id"] == "deposit:0015130:10-01-20-388-0002")
        self.packet = json.loads((ROOT / "examples/document_candidates/kakao_deposit.json").read_text(encoding="utf-8"))
        self.config = collection.load_document_config(ROOT / "rag_config.toml")
        self.store = MemoryStore()
        self.body = {"source_url": self.packet["candidates"][0]["url"], "title": "공식 설명서", "document_date": "2026-09-23",
            "collected_at": "2026-10-22T12:00:00+09:00", "content_sha256": "a" * 64,
            "pages": [{"page": 3, "text": "중도해지 이율에 관한 공식 문서 본문입니다.\n" * 90}]}

    def selection(self):
        first = {**self.packet["candidates"][0], "required_product_document": True}
        return {"selected_documents": [first], "selected_count": 1}

    def test_chunks_preserve_pages_overlap_and_product_specific_ids(self):
        chunks = collection.make_chunks(self.body, self.product, self.config)
        self.assertGreater(len(chunks), 1)
        self.assertTrue(all(len(doc.page_content) <= self.config["chunk_size"] for doc in chunks))
        self.assertTrue(all(doc.metadata["page"] == 3 for doc in chunks))
        self.assertEqual([d.metadata["chunk_id"] for d in chunks],
                         [d.metadata["chunk_id"] for d in collection.make_chunks(self.body, self.product, self.config)])
        other = deepcopy(self.product)
        other["product_id"] = "deposit:another:product"
        other_ids = {d.metadata["chunk_id"] for d in collection.make_chunks(self.body, other, self.config)}
        self.assertFalse(other_ids & {d.metadata["chunk_id"] for d in chunks})
        segments = list(collection.split_page("가" * 2500, 1000, 200))
        self.assertEqual([offset for offset, _ in segments], [0, 800, 1600])
        with self.assertRaises(ValueError):
            list(collection.split_page("본문", 100, 100))

    def test_same_question_reuses_manifest_without_models_downloads_or_embeddings(self):
        packet = deepcopy(self.packet)
        packet["required_product_document_ids"] = ["C01"]
        with tempfile.TemporaryDirectory() as temp:
            collector = collection.DocumentCollector(self.store, self.config, root=temp)
            with patch.object(collection, "build_query_plan", return_value={"queries": []}) as planner, \
                    patch.object(collection, "select_documents", return_value=self.selection()) as selector, \
                    patch.object(collector, "fetch_pdf", return_value=(self.body, False)) as fetch:
                first = collector.prepare(self.product, "중도해지", packet)
                second = collector.prepare(self.product, "중도해지", packet)
            self.assertFalse(first["cache_hit"])
            self.assertTrue(second["cache_hit"])
            self.assertTrue(first["required_documents_completed"])
            self.assertEqual(planner.call_count, 1)
            self.assertEqual(selector.call_count, 1)
            self.assertEqual(fetch.call_count, 1)
            self.assertEqual(self.store.add_calls, 1)

    def test_failed_required_document_is_not_cached_as_a_completed_collection(self):
        packet = deepcopy(self.packet)
        packet["required_product_document_ids"] = ["C01"]
        with tempfile.TemporaryDirectory() as temp:
            collector = collection.DocumentCollector(self.store, self.config, root=temp)
            with patch.object(collection, "build_query_plan", return_value={}), \
                    patch.object(collection, "select_documents", return_value=self.selection()), \
                    patch.object(collector, "fetch_pdf", side_effect=RuntimeError("PRIVATE-DATA")) as fetch:
                for _ in range(2):
                    result = collector.prepare(self.product, "중도해지", packet)
                    self.assertFalse(result["required_documents_completed"])
                    self.assertEqual(result["chunk_ids"], [])
                    self.assertTrue(result["warnings"])
                    self.assertNotIn("PRIVATE-DATA", json.dumps(result))
                self.assertEqual(fetch.call_count, 2)

    def test_robots_disallow_stops_before_fetching_document(self):
        with tempfile.TemporaryDirectory() as temp:
            collector = collection.DocumentCollector(self.store, self.config, root=temp)
            response = Mock(status_code=200, text="User-agent: *\nDisallow: /\n")
            collector.session.get = Mock(return_value=response)
            with self.assertRaises(ValueError):
                collector.fetch_pdf(self.packet["candidates"][0], self.packet)
            self.assertEqual(collector.session.get.call_count, 1)
            self.assertTrue(collector.session.get.call_args.args[0].endswith("robots.txt"))

    def test_duplicate_doc_text_is_removed_without_removing_distinct_product_metadata(self):
        first = Document(page_content="같은 공시 본문", metadata={"source_type": "fss_api", "product_id": "one"})
        second = Document(page_content="같은 공시 본문", metadata={"source_type": "fss_api", "product_id": "two"})
        doc = Document(page_content="공식 문서 본문", metadata={"source_type": "official_pdf"})
        duplicate = Document(page_content="공식  문서\n본문", metadata={"source_type": "official_pdf"})
        self.assertEqual(official_rag.merge_evidence([first, second], [doc, duplicate]), [first, second, doc])

    def test_exact_clause_can_recover_a_semantic_search_miss_without_crossing_product_scope(self):
        self.store.docs = {
            "generic": Document(page_content="정기예금 상품 안내 고객센터 문의", metadata={"chunk_id": "generic"}),
            "other": Document(page_content="다른 상품 중도해지 이율표 99%", metadata={"chunk_id": "other"}),
            "table": Document(page_content="중도해지 이율표: 예치기간에 따라 적용률이 다릅니다.", metadata={"chunk_id": "table"}),
        }
        result = official_rag.search_document_chunks(self.store, "중도해지 이율표를 알려줘", ["generic", "table"], 1)
        self.assertEqual(result[0].metadata["chunk_id"], "table")
        self.assertEqual(set(self.store.search_calls[0]["chunk_id"]["$in"]), {"generic", "table"})

    def test_pdf_table_keeps_formula_and_minimum_rate_in_different_columns(self):
        source = "예치기간 적용금리 최저보장금리\n1개월 미만 가입(자동연장) 시 기본금리 x 10% x경과일수/계약일수 0.10"
        structured = official_rag.evidence_text(source)
        rows = json.loads(structured.split("\n")[1])
        self.assertEqual(rows[0]["최저보장금리(연 %)"], "0.10")
        self.assertEqual(rows[0]["적용금리 산식"], "가입(자동연장) 시 기본금리 x 10% x경과일수/계약일수")
        self.assertTrue(structured.endswith(source))
        self.assertEqual(official_rag.evidence_text("일반 본문"), "일반 본문")

    def test_real_graph_scopes_docs_to_active_ids_and_preserves_pdf_citation(self):
        from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
        chunks = collection.make_chunks(self.body, self.product, self.config)
        active = chunks[0]
        poison = Document(page_content="다른 상품의 사용하면 안 되는 금리 99%", metadata={"chunk_id": "other", "product_id": "other"})
        self.store.docs = {active.metadata["chunk_id"]: active, "other": poison}
        meta = Document(page_content=self.product["search_text"], metadata={"source_type": "fss_api", "product_id": self.product["product_id"],
            "product_name": "카카오뱅크 정기예금", "dcls_month": "202610"})
        search_result = Mock(documents=[meta], info={"filters": {}, "candidate_count": 1, "selected_count": 1})
        searcher = Mock(products=[self.product])
        searcher.search.return_value = search_result
        model = GenericFakeChatModel(messages=iter([AIMessage(content="공식 조항에 따라 확인합니다. [근거 2]",
            usage_metadata={"input_tokens": 30, "output_tokens": 10, "total_tokens": 40})]))
        report = {"chunk_ids": [active.metadata["chunk_id"]], "documents": [{"title": "공식 설명서"}], "warnings": []}
        with patch.object(official_rag, "get_vector_store", side_effect=lambda name="product_meta": self.store), \
                patch.object(official_rag, "ProductSearch", return_value=searcher), \
                patch.object(official_rag, "DocumentCollector") as factory, \
                patch.object(official_rag, "ChatOpenAI", return_value=model), \
                patch.dict("os.environ", {"GMS_KEY": "test-only"}):
            factory.return_value.prepare.return_value = report
            result = official_rag.build_official_graph().invoke({"question": "중도해지", "filters": {}})
        self.assertEqual(result["documents"], [meta, active])
        self.assertNotIn(poison, result["documents"])
        self.assertEqual(result["answer_usage"]["total_tokens"], 40)
        sources, invalid = cited_sources(result["answer"], [serialize_document(doc) for doc in result["documents"]])
        self.assertEqual(invalid, [])
        self.assertEqual(sources[0]["metadata"]["page"], 3)
        self.assertEqual(sources[0]["metadata"]["document_title"], "공식 설명서")


if __name__ == "__main__":
    unittest.main()
