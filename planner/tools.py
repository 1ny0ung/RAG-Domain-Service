"""1일차 Tool 카탈로그. python tools.py [--record] 로 실호출과 실패 처리를 확인한다."""
import argparse
from dataclasses import dataclass
from datetime import date, datetime
from functools import partial
import json
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import Callable

if __package__:
    from . import finance_tools as finance
    from .finlife import BASE, ENDPOINTS, KST, ToolError, fetch_rows, read_key
else:
    import finance_tools as finance
    from finlife import BASE, ENDPOINTS, KST, ToolError, fetch_rows, read_key


def ok(data):
    return {"ok": True, "data": data}


def fail(code, message):
    return {"ok": False, "error": {"code": code, "message": message}}


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    func: Callable

    def run(self, **kwargs):
        try:
            props = self.parameters["properties"]
            if set(kwargs) - props.keys() or not set(self.parameters["required"]) <= kwargs.keys():
                raise ToolError("BAD_ARGUMENT", "필수 인자 또는 허용 인자를 확인하세요.")
            for name, value in kwargs.items():
                schema = props[name]
                if schema["type"] == "integer":
                    if type(value) is not int or value < schema["minimum"]:
                        raise ToolError("BAD_ARGUMENT", f"{name}은 양의 정수여야 합니다.")
                else:
                    if not isinstance(value, str) or not value.strip():
                        raise ToolError("BAD_ARGUMENT", f"{name}에 빈 값을 사용할 수 없습니다.")
                    kwargs[name] = value = value.strip()
                    if "enum" in schema and value not in schema["enum"]:
                        raise ToolError("BAD_ARGUMENT", f"{name}의 허용값을 확인하세요.")
                    if schema.get("format") == "date":
                        try:
                            if date.fromisoformat(value).isoformat() != value:
                                raise ValueError
                        except ValueError:
                            raise ToolError("BAD_ARGUMENT", "날짜는 YYYY-MM-DD 형식입니다.") from None
            return ok(self.func(**kwargs))
        except ToolError as error:
            return fail(error.code, str(error))
        except Exception:
            return fail("UPSTREAM_ERROR", "응답을 처리하지 못했습니다. 금감원 데이터 형식을 확인하세요.")


def make_tools(read):
    product_type = {"type": "string", "enum": ["deposit", "saving"], "description": "목돈 예금 또는 월납 적금"}
    channel = {"type": "string", "enum": ["스마트폰", "인터넷", "영업점"]}
    amount = {"type": "integer", "minimum": 1, "description": "예금은 예치액, 적금은 월 납입액(원)"}
    requested = {"type": "string", "format": "date", "description": "비교 기준 희망일"}
    definitions = [
        (finance.search_products, "예치·납입 방식과 가입 경로에 맞는 은행권 12개월 상품을 기본금리순으로 최대 두 개 찾을 때 사용합니다.",
         {"product_type": product_type, "channel": channel, "amount_krw": amount, "requested_on": requested,
          "saving_method": {"type": "string", "enum": list(finance.METHODS)}}, ["product_type", "channel"]),
        (finance.get_product_detail, "선택한 상품의 12개월 금리 유형, 우대조건과 납입 한도를 확인할 때 사용합니다.",
         {"product_type": product_type, "company_code": {"type": "string"}, "product_code": {"type": "string"},
          "amount_krw": amount, "requested_on": requested}, ["product_type", "company_code", "product_code"]),
        (finance.search_financial_companies, "선택한 금융회사의 공식 홈페이지·콜센터를 코드 또는 회사명으로 찾을 때 사용합니다.",
         {"query": {"type": "string"}}, ["query"]),
    ]
    return {func.__name__: Tool(func.__name__, desc, {"type": "object", "properties": props, "required": required,
            "additionalProperties": False}, partial(func, read)) for func, desc, props, required in definitions}


TOOLS = make_tools(lambda kind: fetch_rows(kind, read_key()))


def catalog():
    return [{"name": t.name, "description": t.description, "parameters": t.parameters} for t in TOOLS.values()]


def verify_live():
    key = read_key()
    fetched, sources = {}, {}
    def read(kind):
        if kind not in fetched:
            rows, options = fetch_rows(kind, key)
            fetched[kind] = rows, options
            sources[kind] = {"url": BASE + ENDPOINTS[kind] + ".json", "provider_code": "000",
                             "rows": len(rows), "options": len(options),
                             "disclosure_months": sorted({b["dcls_month"] for b in rows})}
        return fetched[kind]

    live = make_tools(read)
    no_key = make_tools(lambda kind: fetch_rows(kind, ""))
    checks = []
    def check(registry, name, case, args, expected):
        result = registry[name].run(**args)
        actual = "OK" if result["ok"] else result["error"]["code"]
        checks.append({"tool": name, "case": case, "expected": expected, "actual": actual, "passed": actual == expected})
        return result.get("data", {})

    search, detail, company = "search_products", "get_product_detail", "search_financial_companies"
    args = {"product_type": "deposit", "channel": "스마트폰"}
    candidates = check(live, search, "정상", args, "OK").get("candidates", [])
    picked = candidates[0] if candidates else {"company_code": "0010001", "product_code": "WR0001B"}
    lookup = {"product_type": "deposit", "company_code": picked["company_code"], "product_code": picked["product_code"]}
    company_args = {"query": picked["company_code"]}
    details = check(live, detail, "정상", lookup, "OK")
    companies = check(live, company, "정상", company_args, "OK").get("companies", [])
    for name, valid_args, field in [(search, args, "channel"), (detail, lookup, "product_code"), (company, company_args, "query")]:
        check(live, name, "빈 입력", {**valid_args, field: ""}, "BAD_ARGUMENT")
        check(no_key, name, "키 누락", valid_args, "INVALID_KEY")
    check(live, company, "검색 결과 없음", {"query": "일치하지않는기관_QZ910"}, "NO_DATA")
    check(live, detail, "없는 상품", {**lookup, "product_code": "NO_SUCH_PRODUCT_QZ910"}, "NOT_FOUND")
    examples = {}
    for label, case_args in (("목돈 300만 원", {**args, "amount_krw": 3000000}),
                             ("월 20만 원 정액적금", {"product_type": "saving", "channel": "스마트폰", "amount_krw": 200000}),
                             ("가입 경로 변경", {**args, "channel": "인터넷", "amount_krw": 3000000})):
        result = live[search].run(**case_args)
        if result["ok"]:
            data = result["data"]
            examples[label] = {"criteria": data["criteria"], "basis": data["basis"], "candidates": data["candidates"],
                               "needs_confirmation_count": len(data["needs_confirmation"])}
        else:
            examples[label] = result["error"]
    return {"checked_at": datetime.now(KST).isoformat(timespec="seconds"), "sources": sources, "checks": checks,
            "examples": examples, "detail_example": {k: details.get(k) for k in ("product_name","disclosure_month","options")},
            "company_example": companies[:1],
            "passed": len(sources) == 3 and all(c["passed"] for c in checks) and all("basis" in ex for ex in examples.values())}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--record", action="store_true", help="검증 결과를 day1-live.json에 저장")
    args = parser.parse_args()
    for item in catalog():
        print("[Tool]", item["name"], item["description"])
    report = verify_live()
    for row in report["checks"]:
        print("PASS" if row["passed"] else "FAIL", row["tool"], row["case"], row["actual"])
    for kind, source in report["sources"].items():
        print("[실호출]", kind, source["rows"], "건 / 공시월", ", ".join(source["disclosure_months"]))
    for name, result in report["examples"].items():
        print("[사례]", name, [row["product_name"] for row in result.get("candidates", [])], result.get("code", ""))
    if args.record and report["passed"]:
        report_path = Path(__file__).with_name("day1-live.json")
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=report_path.parent,
                                prefix="day1-live-", suffix=".tmp", delete=False) as output:
            temporary = Path(output.name)
        try:
            temporary.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(report_path)
        finally:
            temporary.unlink(missing_ok=True)
    raise SystemExit(0 if report["passed"] else 1)
