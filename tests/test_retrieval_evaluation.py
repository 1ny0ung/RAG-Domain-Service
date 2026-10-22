"""검색 평가의 분모, 진단 문항 제외, 과거 기록 범위와 수집본 일치를 확인한다."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import evaluate_retrieval as evaluator


def case(case_id="Q1", status="scored"):
    return {"id": case_id, "question": "질문", "category": "set_search", "status": status,
            "label_note": "테스트", "gold_ids": ["a", "b", "c", "d", "e", "f"]}


class EvaluationTests(unittest.TestCase):
    def test_before_after_comparison_requires_identical_data_and_cases(self):
        summary = [{"group": "all", "k": 3, "case_count": 10, "precision": 0.5, "recall": 0.6}]
        before = {"snapshot_sha256": "data", "cases_sha256": "cases", "summary": summary}
        after = {**before, "summary": [{**summary[0], "recall": 0.8}]}
        self.assertAlmostEqual(evaluator.compare_reports(before, after)[0]["recall_change_pp"], 20)
        with self.assertRaises(ValueError):
            evaluator.compare_reports(before, {**after, "cases_sha256": "edited-cases"})

    def test_precision_recall_and_recall_ceiling_have_different_denominators(self):
        score = evaluator.score_ranking(["a", "b", "c", "d", "e", "f"], ["a", "x", "c"], 3)
        self.assertAlmostEqual(score["precision"], 2 / 3)
        self.assertAlmostEqual(score["recall"], 2 / 6)
        self.assertEqual(score["recall_ceiling"], 0.5)
        self.assertEqual(score["missed_ids"], ["b", "d", "e", "f"])

    def test_duplicate_product_does_not_count_as_two_correct_products(self):
        score = evaluator.score_ranking(["a", "b"], ["a", "a", "x", "b"], 3)
        self.assertEqual(score["hit_count"], 2)
        self.assertEqual(score["retrieved_ids"], ["a", "x", "b"])

    def test_empty_gold_does_not_create_zero_or_perfect_accuracy(self):
        score = evaluator.score_ranking([], ["irrelevant"], 3)
        self.assertIsNone(score["precision"])
        self.assertIsNone(score["recall"])
        self.assertIsNone(score["recall_ceiling"])

    def test_provisional_and_failed_cases_do_not_inflate_macro_average(self):
        row = evaluator.score_case(case(), [{"product_id": "a"}])
        provisional = evaluator.score_case(case("DEV", "provisional"), [{"product_id": "a"}])
        summary = evaluator.summarize([row, provisional, {"status": "error", "label_status": "scored"}])
        all_at_3 = next(r for r in summary if r["group"] == "all" and r["k"] == 3)
        self.assertEqual(all_at_3["case_count"], 1)
        self.assertAlmostEqual(all_at_3["recall"], 1 / 6)

    def test_rates_must_match_product_term_type_and_null_is_not_zero(self):
        def product(pid, months, kind, basic, maximum):
            return {"product_id": pid, "base_info": {}, "rate_options": [
                {"save_trm": months, "intr_rate_type": kind, "intr_rate": basic, "intr_rate2": maximum}]}
        products = [product("zero", "12", "S", 0, 0), product("null", "12", "S", None, None),
                    product("compound", "12", "M", 3, 3), product("month", "6", "S", 3, 3),
                    product("different", "12", "S", 3, 3.1)]
        selected = evaluator.select_gold(products, {"op": "equal_rates", "months": "12", "rate_type": "S"})
        self.assertEqual(selected, ["zero"])

    def test_stale_vector_index_is_rejected_before_api_queries(self):
        lookup = {"a": {"search_text": "current"}}
        evaluator.verify_index({"ids": ["a"], "documents": ["current"]}, lookup)
        with self.assertRaises(ValueError):
            evaluator.verify_index({"ids": ["a"], "documents": ["old"]}, lookup)
        with self.assertRaises(ValueError):
            evaluator.verify_index({"ids": ["b"], "documents": ["current"]}, lookup)

    def test_saved_top3_cannot_be_used_to_estimate_top5_or_top10(self):
        run = {"run_id": "test", "mode": "fss_rag", "status": "success", "question": "질문",
               "config": {"data_sha256": "snapshot", "top_k": 3},
               "documents": [{"metadata": {"product_id": pid}} for pid in ["a", "x", "c"]]}
        with patch.object(Path, "glob", return_value=[Path("saved.json")]), \
                patch.object(Path, "read_text", return_value=json.dumps(run)):
            rows, skipped = evaluator.evaluate_saved(Path("project"), {"snapshot_sha256": "snapshot", "cases": [case()]})
        self.assertFalse(skipped)
        self.assertEqual([m["k"] for m in rows[0]["metrics"]], [3])


if __name__ == "__main__":
    unittest.main()
