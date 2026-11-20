"""오프라인 회귀 검사. 합성 입력과 이전 Finlens의 2026-10 수집본을 사용한다."""
import json
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import requests

if __package__:
    from . import finlife, tools
else:
    import finlife, tools


def base(code, name, month="202610", **fields):
    return {"fin_co_no": "0010001", "fin_prdt_cd": code, "dcls_month": month, "kor_co_nm": "테스트은행",
            "fin_prdt_nm": name, "join_way": "인터넷,스마트폰", **fields}


def option(b, r, **fields):
    return {k: b[k] for k in ("fin_co_no", "fin_prdt_cd", "dcls_month")} | {
        "save_trm": "12", "intr_rate_type": "S", "intr_rate_type_nm": "단리", "intr_rate": r, **fields}


class DomainTests(unittest.TestCase):
    def setUp(self):
        self.a = base("A", "가 예금")
        self.b = base("B", "나 예금")
        self.c = base("C", "다 예금")
        self.rows = [self.a, self.b, self.c]
        self.opts = [option(self.a, 3), option(self.a, 4, intr_rate_type="M"), option(self.b, "10.0"), option(self.c, None)]
        self.registry = tools.make_tools(lambda kind: (self.rows, self.opts))

    def search(self, **args):
        return self.registry["search_products"].run(**({"product_type": "deposit", "channel": "스마트폰"} | args))

    def test_unique_numeric_order_and_missing_rate(self):
        data = self.search()["data"]
        self.assertEqual([(p["product_code"], p["base_rate"]) for p in data["candidates"]], [("B",10),("A",4)])
        self.assertEqual(data["needs_confirmation"][0]["product_code"], "C")

    def test_disclosure_month_and_zero_are_preserved(self):
        self.rows.append(base("A", "가 예금", "202609"))
        self.opts += [option(self.rows[-1], 99), option(self.c, 0, intr_rate_type="M")]
        data = self.search(requested_on="2099-01-01")["data"]
        self.assertEqual(data["matching_count"], 3)
        self.assertEqual(data["basis"]["disclosure_months"], ["202610"])
        self.assertTrue(data["basis"]["is_estimate"])
        self.assertEqual(data["candidates"][1]["base_rate"], 4)

    def test_detail_missing_rate_and_rotating_term(self):
        self.c["etc_note"] = "회전주기 금리"
        detail = self.registry["get_product_detail"].run(product_type="deposit", company_code="0010001", product_code="C")["data"]
        self.assertIsNone(detail["options"][0]["base_rate"])
        self.assertEqual(detail["term_status"], "확인 필요")
        self.assertEqual(self.registry["get_product_detail"].run(product_type="deposit", company_code="bad", product_code="C")["error"]["code"], "NOT_FOUND")

    def test_monthly_bounds_and_saving_options(self):
        self.a["etc_note"] = "1. 가입한도: 월 1만원 이상 50만원 이하 원단위"
        self.b["max_limit"] = 3000000  # 기간 불명의 최고한도를 월 한도로 쓰지 않는다.
        self.opts[:] = [option(self.a, 2, rsrv_type="S", rsrv_type_nm="정액적립식"),
                        option(self.a, 9, rsrv_type="F", rsrv_type_nm="자유적립식"),
                        option(self.b, 3, rsrv_type="S", rsrv_type_nm="정액적립식")]
        data = self.search(product_type="saving",amount_krw=200000)["data"]
        self.assertEqual([p["base_rate"] for p in data["candidates"]], [2])
        self.assertEqual(data["needs_confirmation"][0]["product_code"], "B")
        data = self.search(product_type="saving",amount_krw=510000)["data"]
        self.assertEqual(data["excluded_counts"]["outside_amount_bounds"], 1)
        self.assertEqual(data["candidates"], [])

    def test_filter_does_not_relax_channel(self):
        self.assertEqual(self.search(channel="영업점")["error"]["code"], "NO_DATA")

    def test_company_search_and_empty(self):
        self.a.update(homp_url="https://bank.example", cal_tel=None)
        self.rows[:] = [self.a]
        tool = self.registry["search_financial_companies"]
        for query in ("테스트 은행", "0010001"):
            self.assertIsNone(tool.run(query=query)["data"]["companies"][0]["call_center"])
        self.assertEqual(tool.run(query="000")["error"]["code"], "NO_DATA")

    def test_validation_precedes_network(self):
        for args in ({"channel":""},{"amount_krw":False},{"amount_krw":0},{"requested_on":"2026-02-31"},
                     {"saving_method":"정액적립식"},{"unknown": True}):
            with self.subTest(args=args):
                self.assertEqual(self.search(**args)["error"]["code"], "BAD_ARGUMENT")

    def test_previous_deposit_snapshot(self):
        path = Path(__file__).resolve().parents[1] / "data/deposits_all.json"
        if not path.is_file():
            self.skipTest("이전 Finlens 수집본을 함께 둔 저장소에서 실행")
        old = [p for p in json.loads(path.read_text(encoding="utf-8"))["products"] if p["financial_group"]=="020000"]
        self.rows[:] = [p["base_info"] for p in old]
        self.opts[:] = [o for p in old for o in p["rate_options"]]
        data = self.search()["data"]
        self.assertEqual(len({p["product_code"] for p in data["candidates"]}), 2)
        self.assertTrue(any("회전" in " ".join(p["reasons"]) for p in data["needs_confirmation"]))


class TransportTests(unittest.TestCase):
    def test_missing_key(self):
        with patch.object(finlife.requests, "get") as http:
            for kind in finlife.ENDPOINTS:
                with self.assertRaises(finlife.ToolError) as ctx:
                    finlife.fetch_rows(kind, "")
                self.assertEqual(ctx.exception.code,"INVALID_KEY")
            http.assert_not_called()

    def test_failure_codes_and_no_credential_in_message(self):
        denied = Mock(status_code=200)
        denied.json.return_value = {"result":{"err_cd":"010"}}
        for response,code in [(denied,"INVALID_KEY"),(Mock(status_code=429),"UPSTREAM_ERROR"),(Mock(status_code=500),"UPSTREAM_ERROR")]:
            with patch.object(finlife.requests, "get", return_value=response), self.assertRaises(finlife.ToolError) as ctx:
                finlife.fetch_rows("deposit","not-a-real-key")
            self.assertEqual(ctx.exception.code,code)
            self.assertNotIn("not-a-real-key",str(ctx.exception))
        with patch.object(finlife.requests,"get",side_effect=requests.Timeout()), self.assertRaises(finlife.ToolError) as ctx:
            finlife.fetch_rows("company","fake")
        self.assertEqual(ctx.exception.code,"UPSTREAM_ERROR")

    def test_options_join_across_pages_and_inconsistent_counts_fail(self):
        b = base("a", "a")
        other = base("b", "b")
        first = {"total_count":2,"max_page_no":2,"now_page_no":1,"baseList":[b],"optionList":[option(other,2)]}
        last = {**first,"now_page_no":2,"baseList":[other],"optionList":[option(b,1)]}
        with patch.object(finlife,"fetch_page",side_effect=[first,last]):
            joined = finlife.products("deposit", *finlife.fetch_rows("deposit","fake"))
        self.assertEqual([opts[0]["intr_rate"] for _,opts in joined],[1,2])
        with patch.object(finlife,"fetch_page",side_effect=[first,first]), self.assertRaises(finlife.ToolError):
            finlife.fetch_rows("deposit","fake")

    def test_broken_response(self):
        response = Mock(status_code=200)
        response.json.return_value = {"result":{"err_cd":"000","total_count":1,"max_page_no":1,"now_page_no":1,"baseList":[],"optionList":[]}}
        with patch.object(finlife.requests,"get",return_value=response), self.assertRaises(finlife.ToolError):
            finlife.fetch_rows("saving","fake")


if __name__ == "__main__":
    unittest.main()
