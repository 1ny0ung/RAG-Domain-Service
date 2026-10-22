"""문서 선별의 상품 보존·출처·ID 경계를 API 없이 확인한다."""
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from select_documents import CandidateDecision, SelectionDraft, select_documents


class FakeSelector:
    def __init__(self, decisions):
        self.decisions = decisions
        self.calls = []

    def invoke(self, messages):
        self.calls.append(messages)
        return SelectionDraft(decisions=self.decisions)


class SelectionTests(unittest.TestCase):
    def setUp(self):
        self.packet = json.loads((ROOT / "examples/document_candidates/kakao_deposit.json").read_text(encoding="utf-8"))
        products = json.loads((ROOT / "data/bank_deposits_page1.json").read_text(encoding="utf-8"))["products"]
        self.product = next(p for p in products if p["product_id"] == self.packet["product_id"])

    def model(self, selected_ids=()):
        return FakeSelector([CandidateDecision(candidate_id=c["candidate_id"], selected=c["candidate_id"] in selected_ids,
                                              reason="테스트 선별 이유") for c in self.packet["candidates"]])

    def run_selection(self, model, **kwargs):
        return select_documents(self.product, self.packet["example_question"], self.packet, selection_model=model, **kwargs)

    def test_required_product_survives_model_rejection_and_zero_optional_limit(self):
        result = self.run_selection(self.model(), max_optional_documents=0)
        self.assertEqual([c["candidate_id"] for c in result["selected_documents"]], ["C01", "C02"])
        record = result["selected_documents"][0]
        self.assertFalse(record["llm_selected"])
        self.assertEqual(record["url"], self.packet["candidates"][0]["url"])
        self.assertFalse(result["body_collection_completed"])
        self.assertFalse(result["indexing_completed"])

    def test_model_cannot_select_nonofficial_source(self):
        result = self.run_selection(self.model(["C01", "C04"]))
        record = next(item for item in result["decisions"] if item["candidate_id"] == "C04")
        self.assertTrue(record["llm_selected"])
        self.assertFalse(record["selected"])
        self.assertEqual(record["selection_rule"], "outside_official_sources")

    def test_unknown_missing_or_duplicate_response_ids_are_rejected(self):
        for change in ["unknown", "missing", "duplicate"]:
            with self.subTest(change=change):
                model = self.model()
                if change == "unknown":
                    model.decisions[0].candidate_id = "MADE-UP-ID"
                elif change == "missing":
                    model.decisions.pop()
                else:
                    model.decisions.append(model.decisions[0])
                with self.assertRaises(ValueError):
                    self.run_selection(model)

    def test_missing_required_product_document_stops_before_model_call(self):
        self.packet["required_product_document_ids"] = []
        model = self.model()
        with self.assertRaises(ValueError):
            self.run_selection(model)
        self.assertEqual(model.calls, [])

    def test_wrong_product_packet_is_not_reused_for_another_product(self):
        self.packet["product_id"] = "deposit:another:product"
        model = self.model()
        with self.assertRaises(ValueError):
            self.run_selection(model)
        self.assertEqual(model.calls, [])

    def test_nonofficial_required_document_and_optional_overflow(self):
        self.packet["required_product_document_ids"] = ["C04"]
        with self.assertRaises(ValueError):
            self.run_selection(self.model())
        self.packet["required_product_document_ids"] = ["C01"]
        result = self.run_selection(self.model(["C02", "C03"]), max_optional_documents=1)
        self.assertEqual([c["candidate_id"] for c in result["selected_documents"]], ["C01", "C02"])
        # 후보 설명만 전달되며 수집한 본문은 모델 입력에 들어가지 않는다.
        model = self.model()
        self.run_selection(model)
        payload = json.loads(model.calls[0][1].content)
        self.assertTrue(all("body" not in candidate for candidate in payload["candidates"]))


if __name__ == "__main__":
    unittest.main()
