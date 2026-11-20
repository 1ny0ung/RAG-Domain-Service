"""금융상품 한눈에 은행권 공시 조회. Finlens의 페이지 검사와 상품·옵션 결합 기준을 따른다."""
import math
import os
import shlex
from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests

BASE = "https://finlife.fss.or.kr/finlifeapi/"
ENDPOINTS = {"deposit": "depositProductsSearch", "saving": "savingProductsSearch", "company": "companySearch"}
BANK_GROUP = "020000"
KST = timezone(timedelta(hours=9))
HERE = Path(__file__).resolve().parent


class ToolError(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code = code


def read_key():
    key = os.getenv("FSS_API_KEY", "").strip()
    if key:
        return key
    for path in (HERE / ".env", HERE.parent / ".env"):
        if path.is_file():
            for line in path.read_text(encoding="utf-8-sig").splitlines():
                name, _, value = line.partition("=")
                if name.strip().removeprefix("export ") == "FSS_API_KEY":
                    try:
                        words = shlex.split(value, comments=True)
                    except ValueError:
                        raise ToolError("INVALID_KEY", "FSS_API_KEY 설정 형식을 확인하세요.") from None
                    if len(words) == 1 and words[0]:
                        return words[0]
    return ""


def upstream():
    return ToolError("UPSTREAM_ERROR", "금감원 응답이 불완전하거나 조회 중 변경되었습니다.")


def fetch_page(endpoint, key, page):
    try:
        reply = requests.get(BASE + endpoint + ".json",
                             params={"auth": key, "topFinGrpNo": BANK_GROUP, "pageNo": page},
                             timeout=(5, 12), allow_redirects=False)
        if reply.status_code in (401, 403):
            raise ToolError("INVALID_KEY", "금감원 인증키 또는 사용 권한을 확인하세요.")
        if reply.status_code != 200:
            raise ToolError("UPSTREAM_ERROR", f"금감원 HTTP 응답 {reply.status_code}")
        result = reply.json()["result"]
        code = result["err_cd"]
    except (requests.RequestException, ValueError, KeyError, TypeError):
        raise ToolError("UPSTREAM_ERROR", "금감원 연결 또는 응답 해석에 실패했습니다.") from None
    if code in ("010", "011", "012", "013"):
        raise ToolError("INVALID_KEY", "사용할 수 없는 금감원 인증키입니다.")
    if code == "020":
        raise ToolError("UPSTREAM_ERROR", "금감원 일일 조회 한도를 초과했습니다.")
    if code != "000":
        raise ToolError("UPSTREAM_ERROR", "금감원이 정상 데이터를 반환하지 않았습니다. 호출 한도와 서비스를 확인하세요.")
    return result


def counts(result):
    try:
        values = tuple(int(result[key]) for key in ("total_count", "max_page_no", "now_page_no"))
    except (KeyError, TypeError, ValueError):
        raise upstream() from None
    return values


def fetch_rows(kind, key):
    if not key:
        raise ToolError("INVALID_KEY", "FSS_API_KEY가 설정되지 않았습니다.")
    endpoint = ENDPOINTS[kind]
    base_rows, options = [], []
    first = fetch_page(endpoint, key, 1)
    total, pages, _ = counts(first)
    if total < 0 or pages < 0 or (total > 0 and pages == 0):
        raise upstream()
    for page in range(1, max(1, pages) + 1):
        result = first if page == 1 else fetch_page(endpoint, key, page)
        if counts(result) != (total, pages, page):
            raise upstream()
        for name, target in (("baseList", base_rows), ("optionList", options)):
            rows = result.get(name)
            if rows is None and total == 0:
                rows = []
            if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
                raise upstream()
            target.extend(rows)
    if len(base_rows) != total:
        raise upstream()
    return base_rows, options


def row_key(row, fields):
    if any(not isinstance(row.get(field), str) or not row[field].strip() for field in fields):
        raise upstream()
    return tuple(row[field] for field in fields)


def products(kind, base_rows, options):
    # Finlens product_key: 회사·상품 코드가 같아도 서로 다른 공시월의 옵션은 섞지 않는다.
    fields = ("fin_co_no", "fin_prdt_cd", "dcls_month")
    base_by_key = {}
    latest = {}
    for row in base_rows:
        key = row_key(row, fields)
        if key in base_by_key:
            raise upstream()
        base_by_key[key] = row
        latest[key[:2]] = max(latest.get(key[:2], key), key)
    grouped = defaultdict(dict)
    for option in options:
        key = row_key(option, fields)
        if key not in base_by_key:
            raise upstream()
        if str(option.get("save_trm")) != "12":
            continue
        option_key = (option.get("intr_rate_type"), option.get("rsrv_type") if kind == "saving" else None)
        previous = grouped[key].get(option_key)
        if previous is not None and previous != option:
            raise upstream()
        grouped[key][option_key] = option
    return [(base_by_key[k], list(grouped[k].values())) for k in latest.values()]


def rate(value):
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if not isinstance(value, bool) and math.isfinite(number) and number >= 0 else None
