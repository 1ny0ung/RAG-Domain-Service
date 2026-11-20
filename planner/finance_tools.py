"""12개월 예·적금 비교에 필요한 값만 공시에서 추출한다."""
import re
from collections import Counter
from datetime import date, datetime

if __package__:
    from .finlife import BASE, ENDPOINTS, KST, ToolError, products, rate
else:
    from finlife import BASE, ENDPOINTS, KST, ToolError, products, rate


def basis(kind, months, requested_on):
    today = datetime.now(KST).date()
    requested = date.fromisoformat(requested_on) if requested_on else today
    months = sorted(set(months))
    estimate = requested != today or months != [requested.strftime("%Y%m")]
    return {"source": BASE + ENDPOINTS[kind] + ".json", "requested_on": requested.isoformat(),
            "queried_on": today.isoformat(), "disclosure_months": months, "is_estimate": estimate,
            "note": "요청일의 확정 금리를 확인할 수 없어 제공된 최신 공시를 사용했습니다." if estimate
                    else "조회일에 제공된 공시 기준입니다."}


def text_or_none(value):
    if isinstance(value, str):
        return " ".join(value.split()) or None
    return None


# 수식 범위가 명확한 공시 문구만 사용한다. 정액/자유별 한도가 있으면 해당 옵션의 행만 읽는다.
UNITS = {"": 1, "천": 1000, "만": 10000, "십만": 100000, "백만": 1000000, "천만": 10000000, "억": 100000000}
MONEY = r"([0-9][0-9,]*)\s*(천만|백만|십만|억|만|천)?\s*원"
RANGE = re.compile(r"(?:최소|최저)?\s*" + MONEY + r"\s*(?:이상)?\s*(?:[~～〜–-]|부터|최대|최고|\s)\s*"
                   + MONEY + r"\s*(?:이하|이내|까지)?(?:\s*\(?원\s*단위\)?)?[.。]?$")
CEILING = re.compile(r"(?:(?:최대|최고)\s*" + MONEY + r"\s*(?:이하|이내|까지)?|" + MONEY + r"\s*(?:이하|이내|까지))[.。]?$")
FLOOR = re.compile(r"(?:최소|최저)\s*" + MONEY + r"\s*(?:이상)?[.。]?$")
METHODS = {"정액적립식": "S", "자유적립식": "F"}


def won(number, unit):
    return int(number.replace(",", "")) * UNITS[unit or ""]


def amount_bounds(base, kind, method):
    lows, highs = set(), set()
    ceiling = base.get("max_limit")
    if kind == "deposit" and isinstance(ceiling, int) and not isinstance(ceiling, bool) and ceiling > 0:
        highs.add(ceiling)
    for raw in (base.get("etc_note") or "").splitlines():
        line = re.sub(r"^\s*(?:\d+[.)]|[-·※ㅇ])?\s*", "", raw).strip()
        if any(label in line and label != method for label in METHODS):
            continue
        if kind == "saving" and not re.search(r"(?:매월|월간|월)\s*(?:납입|적립|가입|최|[0-9])", line):
            continue
        line = re.sub(r"^(?:(?:정액적립식|자유적립식|가입금액은?|납입금액|가입한도|적립한도|납입한도|1인당|매월|월)\s*[:：]?\s*)+", "", line)
        line = line.replace("이하이다.", "이하")
        both = RANGE.fullmatch(line)
        if both:
            a, u, b, v = both.groups()
            lows.add(won(a, u))
            highs.add(won(b, v))
        elif kind == "saving" and (m := CEILING.fullmatch(line)):
            a, u, b, v = m.groups()
            highs.add(won(a, u) if a is not None else won(b, v))
        elif m := FLOOR.fullmatch(line):
            lows.add(won(*m.groups()))
    lower = next(iter(lows)) if len(lows) == 1 else None
    upper = next(iter(highs)) if len(highs) == 1 else None
    if lower is not None and upper is not None and lower > upper:
        return None, None
    return lower, upper


def amount_result(base, kind, method, amount):
    low, high = amount_bounds(base, kind, method)
    status = "not_requested"
    if amount is not None:
        if (low is not None and amount < low) or (high is not None and amount > high):
            status = "outside_bounds"
        elif low is None or high is None:
            status = "unconfirmed"
        else:
            status = "within_disclosed_bounds"
    return {"amount_krw": amount, "minimum_krw": low, "maximum_krw": high, "status": status}


def identity(base):
    return {"company_code": base["fin_co_no"], "product_code": base["fin_prdt_cd"],
            "company_name": text_or_none(base.get("kor_co_nm")), "product_name": text_or_none(base.get("fin_prdt_nm")),
            "disclosure_month": base["dcls_month"]}


def option_info(o):
    return {"interest_type": text_or_none(o.get("intr_rate_type_nm")),
            "saving_method": text_or_none(o.get("rsrv_type_nm")),
            "base_rate": rate(o.get("intr_rate")), "max_preferential_rate": rate(o.get("intr_rate2"))}


def term_uncertain(base):
    return "회전주기" in re.sub(r"\s+", "", base.get("etc_note") or "")


def search_products(read, product_type, channel, amount_krw=None, requested_on=None, saving_method=None):
    if product_type == "deposit" and saving_method:
        raise ToolError("BAD_ARGUMENT", "적립 방식은 적금에만 지정하세요.")
    method = (saving_method or "정액적립식") if product_type == "saving" else None
    rows, opts = read(product_type)
    entries = products(product_type, rows, opts)
    ranked, pending, excluded = [], [], Counter()
    today = datetime.now(KST).date().isoformat()
    as_of = max(requested_on or today, today).replace("-", "")
    for base, options in entries:
        channels = [x.strip() for x in (base.get("join_way") or "").split(",")]
        if channel not in channels:
            excluded["requested_channel_unconfirmed"] += 1
            continue
        if base.get("dcls_strt_day") and base["dcls_strt_day"] > as_of:
            excluded["disclosure_not_started"] += 1
            continue
        if base.get("dcls_end_day") and base["dcls_end_day"] < as_of:
            excluded["disclosure_ended"] += 1
            continue
        choices = [o for o in options if method is None or o.get("rsrv_type") == METHODS[method]]
        if not choices:
            excluded["requested_option_unavailable"] += 1
            continue
        amount = amount_result(base, product_type, method, amount_krw)
        if amount["status"] == "outside_bounds":
            excluded["outside_amount_bounds"] += 1
            continue
        priced = [o for o in choices if rate(o.get("intr_rate")) is not None]
        reasons = []
        if not priced:
            reasons.append("기본금리 미공시")
        if term_uncertain(base):
            reasons.append("회전주기 공시로 12개월 가입기간 확인 필요")
        if amount["status"] == "unconfirmed":
            reasons.append("요청 금액의 최저·최고 범위 확인 필요")
        if reasons:
            pending.append({**identity(base), "reasons": reasons})
            continue
        best = max(priced, key=lambda o: rate(o["intr_rate"]))
        ranked.append({**identity(base), **option_info(best), "amount_check": amount,
                       "join_way": base.get("join_way"), "join_member": text_or_none(base.get("join_member"))})
    ranked.sort(key=lambda p: (-p["base_rate"], p["company_code"], p["product_code"]))
    if not ranked and not pending:
        raise ToolError("NO_DATA", "요청한 채널·기간·금액 조건으로 비교할 상품이 없습니다.")
    return {"criteria": {"product_type": product_type, "months": 12, "channel": channel,
                         "saving_method": method, "amount_krw": amount_krw},
            "basis": basis(product_type, [b["dcls_month"] for b, _ in entries], requested_on),
            "matching_count": len(ranked), "candidates": ranked[:2], "needs_confirmation": pending,
            "excluded_counts": dict(excluded)}


def get_product_detail(read, product_type, company_code, product_code, amount_krw=None, requested_on=None):
    for base, options in products(product_type, *read(product_type)):
        if (base["fin_co_no"], base["fin_prdt_cd"]) != (company_code, product_code):
            continue
        details = []
        for o in options:
            item = option_info(o)
            item["amount_check"] = amount_result(base, product_type, item["saving_method"], amount_krw)
            details.append(item)
        return {**identity(base), "product_type": product_type, "months": 12, "join_way": text_or_none(base.get("join_way")),
                "join_member": text_or_none(base.get("join_member")), "preferential_conditions": text_or_none(base.get("spcl_cnd")),
                "published_note": text_or_none(base.get("etc_note")), "options": details,
                "term_status": "확인 필요" if term_uncertain(base) or not details else "12개월 옵션 공시",
                "rate_status": "기본금리 확인 필요" if not details or any(o["base_rate"] is None for o in details) else "기본금리 공시",
                "basis": basis(product_type, [base["dcls_month"]], requested_on)}
    raise ToolError("NOT_FOUND", "해당 금융회사·상품 코드 조합을 찾을 수 없습니다.")


def search_financial_companies(read, query):
    rows, _ = read("company")
    term = "".join(query.split()).casefold()
    found = {}
    for row in rows:
        code = row["fin_co_no"]
        name = text_or_none(row.get("kor_co_nm"))
        matches = code == term if term.isdigit() else term in "".join((name or "").split()).casefold()
        if matches:
            current = found.get(code)
            if current is None or row["dcls_month"] > current["disclosure_month"]:
                found[code] = {"company_code": code, "company_name": name,
                               "homepage": text_or_none(row.get("homp_url")), "call_center": text_or_none(row.get("cal_tel")),
                               "disclosure_month": row["dcls_month"]}
    if not found:
        raise ToolError("NO_DATA", "금융회사 검색 결과가 없습니다.")
    return {"companies": list(found.values()), "basis": basis("company", [r["disclosure_month"] for r in found.values()], None)}
