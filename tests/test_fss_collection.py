"""실제 키 없이 전체 페이지 수집, 옵션 연결과 불완전 결과 저장 방지를 검증한다."""
import importlib
import json
import sys
import tempfile
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock, patch

import requests

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import fss_collection as collection


def base(company, code, month="202610"):
    return {"fin_co_no": company, "fin_prdt_cd": code, "dcls_month": month,
            "kor_co_nm": company + "은행", "fin_prdt_nm": "테스트예금 " + code}


def option(company, code, month="202610", rate=3.0):
    return {**{name: value for name, value in base(company, code, month).items()
               if name in {"fin_co_no", "fin_prdt_cd", "dcls_month"}},
            "save_trm": "12", "intr_rate_type": "S", "intr_rate_type_nm": "단리",
            "intr_rate": rate, "intr_rate2": rate}


def page(total, maximum, now, bases, options):
    return {"err_cd": "000", "total_count": total, "max_page_no": maximum,
            "now_page": now, "baseList": bases, "optionList": options}


class CollectionTests(unittest.TestCase):
    def client(self):
        pages = {("020000", 1): page(1, 1, 1, [base("bank", "same-code")], [option("bank", "same-code")]),
                 ("030300", 1): page(2, 2, 1, [base("saving", "same-code")], [option("saving", "same-code"), option("saving", "second")]),
                 ("030300", 2): page(2, 2, 2, [base("saving", "second")], [])}
        return Mock(fetch=Mock(side_effect=lambda group, number: pages[(group, number)]))

    def test_all_groups_and_pages_are_read_and_options_join_across_page_boundaries(self):
        client = self.client()
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            result = collection.collect_all(client, output_path=root / "all.json", runs_dir=root / "runs",
                baseline_path=root / "baseline.json", progress=lambda _: None)
            self.assertEqual(result["total_count"], 3)
            self.assertEqual(result["option_count"], 3)
            self.assertEqual(result["status"], "complete")
            self.assertEqual(len(client.fetch.call_args_list), 3)
            self.assertEqual(len(list((root / "runs").glob("*/raw/*/*.json"))), 3)
            self.assertEqual(len({p["product_id"] for p in result["products"]}), 3)
            for product in result["products"]:
                self.assertEqual(len(product["rate_options"]), 1)
                self.assertEqual(collection.product_key(product["base_info"]), collection.product_key(product["rate_options"][0]))

    def test_failed_later_page_does_not_replace_existing_output(self):
        client = self.client()
        original_fetch = client.fetch.side_effect
        def fetch(group, number):
            if group == "030300" and number == 2:
                raise collection.CollectionError("수집 실패")
            return original_fetch(group, number)
        client.fetch.side_effect = fetch
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            target = root / "all.json"
            target.write_text('{"previous": true}', encoding="utf-8")
            with self.assertRaises(collection.CollectionError):
                collection.collect_all(client, output_path=target, runs_dir=root / "runs",
                    baseline_path=root / "baseline.json", progress=lambda _: None)
            self.assertEqual(target.read_text(encoding="utf-8"), '{"previous": true}')
            report = json.loads(next((root / "runs").glob("*/summary.json")).read_text(encoding="utf-8"))
            self.assertEqual(report["status"], "failed")
            self.assertFalse(report["latest_output_updated"])

    def test_repeated_page_is_not_mistaken_for_complete_collection(self):
        client = self.client()
        original_fetch = client.fetch.side_effect
        def fetch(group, number):
            result = deepcopy(original_fetch(group, number))
            if group == "030300" and number == 2:
                result["baseList"] = [base("saving", "same-code")]
            return result
        client.fetch.side_effect = fetch
        with tempfile.TemporaryDirectory() as temp:
            with self.assertRaises(collection.CollectionError):
                collection.collect_all(client, output_path=Path(temp) / "all.json", runs_dir=Path(temp) / "runs",
                    baseline_path=Path(temp) / "baseline.json", progress=lambda _: None)
            self.assertFalse((Path(temp) / "all.json").exists())

    def test_baseline_output_is_protected_before_network_calls(self):
        client = self.client()
        with self.assertRaises(collection.CollectionError):
            collection.collect_all(client, output_path=collection.BASELINE_PATH)
        client.fetch.assert_not_called()

    def test_latest_month_null_rate_and_option_identity_are_preserved(self):
        result = collection.normalize_products({"baseList": [base("one", "a", "202609"), base("one", "a"), base("two", "a")],
            "optionList": [option("one", "a", "202609", 9), option("one", "a", rate=None), option("two", "a", rate=2)]})
        first = next(p for p in result if p["base_info"]["fin_co_no"] == "one")
        self.assertEqual(first["base_info"]["dcls_month"], "202610")
        self.assertEqual(len(first["rate_options"]), 1)
        self.assertIsNone(first["rate_options"][0]["intr_rate"])
        self.assertIn("기본금리 미공시", collection.build_product_document(first))
        with self.assertRaises(collection.CollectionError):
            collection.normalize_products({"baseList": [base("one", "a")], "optionList": [option("other", "a")]})

    def test_network_error_does_not_expose_key_or_full_request(self):
        session = Mock(headers={})
        session.get.side_effect = requests.Timeout("https://example.org?auth=PRIVATE-KEY")
        client = collection.FssClient("PRIVATE-KEY", session=session, interval=0)
        with patch.object(collection.time, "sleep"):
            with self.assertRaises(collection.CollectionError) as caught:
                client.fetch("020000", 1)
        self.assertNotIn("PRIVATE-KEY", str(caught.exception))
        self.assertEqual(session.get.call_count, 3)

    def test_entry_module_import_does_not_fetch_or_require_a_key(self):
        with patch.object(requests.Session, "get") as request:
            import FSSapi
            importlib.reload(FSSapi)
        request.assert_not_called()


if __name__ == "__main__":
    unittest.main()
