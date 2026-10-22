"""공시 필드로 후보를 좁히고, 우대조건은 의미 검색과 문구 일치로 정렬한다.

평가셋/정답 ID는 읽지 않는다. 가입 제한과 우대조건을 구분하며 가입 가능을 보증하지 않는다.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from decimal import Decimal
from pathlib import Path

from langchain_core.documents import Document

SEARCH_VERSION = "structured-semantic-v3"
BONUS_LABELS = {"first_customer": "첫 거래·신규고객", "youth": "청년·MZ", "salary": "급여·소득 이체"}
BONUS_PATTERNS = {
    "first_customer": r"첫\s*거래|첫\s*예금\s*거래|최초\s*(?:거래\s*)?신규\s*고객|신규\s*고객",
    "youth": r"청년|MZ",
    "salary": r"급여|소득\s*이체",
}


def compact(text):
    return re.sub(r"[^0-9a-z가-힣]", "", str(text).lower())


class FilterConflict(ValueError):
    pass


@dataclass
class SearchPlan:
    financial_group: str | None = None
    bank_ids: list[str] = field(default_factory=list)
    excluded_bank_ids: list[str] = field(default_factory=list)
    product_ids: list[str] = field(default_factory=list)
    months: list[int] = field(default_factory=list)
    channels: list[str] = field(default_factory=list)
    interest_type: str | None = None
    equal_rates: bool = False
    age: int | None = None
    gender: str | None = None
    employment: str | None = None
    audience_only: str | None = None
    bonus_topics: list[str] = field(default_factory=list)
    include_unknown: bool = True
    block_reason: str | None = None
    warnings: list[str] = field(default_factory=list)


@dataclass
class SearchResult:
    documents: list[Document]
    info: dict


def age_bounds(text):
    lower = upper = None
    for match in re.finditer(r"(?:만\s*)?(\d{1,3})\s*세?\s*[~∼〜-]\s*(\d{1,3})\s*세", text):
        lower, upper = int(match[1]), int(match[2])
    for match in re.finditer(r"(?:만\s*)?(\d{1,3})\s*세\s*(이상|초과|이하|미만)", text):
        age, op = int(match[1]), match[2]
        if op in {"이상", "초과"}:
            bound = age + (op == "초과")
            lower = bound if lower is None else max(lower, bound)
        else:
            bound = age - (op == "미만")
            upper = bound if upper is None else min(upper, bound)
    return lower, upper


def eligibility(product, plan: SearchPlan):
    """가입대상 문구만으로 제한을 판정한다. 우대조건의 나이는 여기서 사용하지 않는다."""
    member = " ".join((product["base_info"].get("join_member") or "").split())
    known, pending, rejected = [], [], []
    normalized = compact(member)
    genders = {gender for gender, words in [("female", ["여성", "여자"]), ("male", ["남성", "남자"])]
               if any(word in member for word in words)}
    required_gender = next(iter(genders)) if len(genders) == 1 else None
    if re.search(r"(?:여성|여자|남성|남자)\s*(?:은|는|을|를)?\s*제외", member):
        forbidden = "female" if re.search(r"(?:여성|여자)\s*(?:은|는|을|를)?\s*제외", member) else "male"
        required_gender = None
        if plan.gender == forbidden:
            rejected.append("공시 가입대상에서 해당 성별 제외: " + member)
        elif plan.gender is None:
            pending.append("가입대상 성별 제외 조건 확인 필요: " + member)
    if required_gender:
        if plan.gender is None:
            pending.append("성별 확인 필요: " + member)
        elif plan.gender != required_gender:
            rejected.append("가입대상의 성별 조건과 다름: " + member)
        else:
            known.append("성별 조건 부합: " + member)
    if plan.audience_only in {"female", "male"} and required_gender != plan.audience_only:
        rejected.append("요청한 성별 전용 가입대상이 명시되지 않음")
    lower, upper = age_bounds(member)
    if lower is not None or upper is not None:
        if plan.age is None:
            pending.append("만 나이 확인 필요: " + member)
        elif (lower is not None and plan.age < lower) or (upper is not None and plan.age > upper):
            rejected.append("가입대상의 나이 범위와 다름: " + member)
        else:
            known.append("가입 나이 조건 부합: " + member)
    elif plan.age is not None and plan.age < 19:
        pending.append("미성년자의 가입 절차는 공시 문구만으로 확인되지 않음")
    worker_only = bool(re.search(r"(?:직장인|근로자|재직자)(?:만|에\s*한|\s*전용)", member))
    if worker_only:
        if plan.employment is None:
            pending.append("재직 여부 확인 필요: " + member)
        elif plan.employment != "salaried":
            rejected.append("가입대상에 재직 조건이 명시됨: " + member)
        else:
            known.append("입력한 재직 상태가 공시 조건과 부합")
    if plan.audience_only == "salaried" and not worker_only:
        rejected.append("직장인 전용 가입대상이 명시되지 않음")
    if plan.employment == "self_employed":
        if "개인사업자제외" in normalized:
            rejected.append("개인사업자 제외 상품: " + member)
        elif "개인사업자" not in member and "제한없음" not in normalized:
            pending.append("개인사업자의 가입 가능 여부 추가 확인 필요")
    if "통장" in member and "보유" in member:
        pending.append("보유 계좌 조건 확인 필요: " + member)
    note = product["base_info"].get("etc_note") or ""
    if "동의시 가입가능" in note.replace("\n", " ") or "동의시가입가능" in compact(note):
        pending.append("별도 동의 등 가입 요건 확인 필요: " + " ".join(note.split()))
    if not member:
        pending.append("가입대상 공시 정보 없음")
    return {"status": "excluded" if rejected else "needs_confirmation" if pending else "passes_known_conditions",
            "matched": known, "pending": pending, "rejected": rejected, "source": member}


def bank_aliases(name):
    aliases = {name, name.replace("주식회사", "").strip()}
    extra = {
        "한국스탠다드차타드은행": ["SC제일은행", "SC은행", "스탠다드차타드은행"],
        "중소기업은행": ["IBK기업은행", "기업은행"],
        "농협은행주식회사": ["농협은행", "NH농협은행", "NH농협"],
        "국민은행": ["KB국민은행"], "경남은행": ["BNK경남은행"],
        "부산은행": ["BNK부산은행"], "한국산업은행": ["KDB산업은행", "산업은행"],
        "아이엠뱅크": ["iM뱅크", "대구은행"], "수협은행": ["Sh수협은행"],
    }
    aliases.update(extra.get(name, []))
    return aliases


def product_aliases(name):
    without_parens = re.sub(r"\([^)]*\)", "", name)
    return {compact(s) for s in [name, without_parens] if len(compact(s)) >= 5}


def parse_query(question, products, explicit=None):
    plan = SearchPlan()
    text = compact(question)
    if "저축은행" in question and not re.search(r"은행\s*(?:과|및|·|\+)\s*저축은행", question):
        plan.financial_group = "030300"
    elif "시중은행" in question:
        plan.financial_group = "020000"
    bank_map = {p["base_info"]["fin_co_no"]: p["base_info"]["kor_co_nm"] for p in products}
    for bank_id, name in bank_map.items():
        matches = [compact(alias) for alias in bank_aliases(name) if compact(alias) in text]
        if matches:
            alias = max(matches, key=len)
            tail = text[text.index(alias)+len(alias):]
            if re.match(r"^(?:은|는|을|를)?(?:말고|제외|빼고)", tail):
                plan.excluded_bank_ids.append(bank_id)
            else:
                plan.bank_ids.append(bank_id)
    # 일반 상품 종류/지급 방식은 고유 상품명으로 인식하지 않는다.
    generic = re.compile(r"^(?:e|sb|비대면|인터넷|스마트|스마트폰|복리|단리|회전|정기|예금|보통|자유|거치식|만기일시지급식|정기예금|비대면정기예금|온라인|비과세|개인|기업|법인|정기예탁금)+$")
    product_hits = [(p["product_id"], max((a for a in product_aliases(p["base_info"]["fin_prdt_nm"])
                                         if a in text and not generic.fullmatch(a)), key=len, default="")) for p in products]
    plan.product_ids = [pid for pid, alias in product_hits if alias and not any(
        alias != other and alias in other for _, other in product_hits if other)]
    if len(plan.product_ids) > 1:
        # 상품명의 일부에만 은행명이 들어 있어도 비교 대상의 다른 은행을 버리지 않는다.
        plan.bank_ids = sorted(set(plan.bank_ids) | {p["base_info"]["fin_co_no"] for p in products
                                                   if p["product_id"] in plan.product_ids})
    for mention in re.findall(r"[A-Za-z가-힣]+은행", question):
        if mention in {"은행", "시중은행", "인터넷은행", "전체은행", "저축은행", "전체저축은행", "은행과저축은행"}:
            continue
        if not any(compact(alias) in compact(mention) for name in bank_map.values() for alias in bank_aliases(name)):
            plan.block_reason = "수집본에서 지정한 은행을 확인할 수 없습니다."
    month_matches = list(re.finditer(r"(\d{1,3})\s*(개월|년)", question))
    if month_matches:
        if re.search(r"\d\s*(?:개월|년)?\s*[~∼〜-]\s*\d|(?:개월|년)\s*(?:이상|이하|이내|미만|초과)", question):
            plan.warnings.append("기간 범위는 자동 확정하지 않았습니다. 기간 선택란에서 공시 옵션을 지정하세요.")
        else:
            plan.months = sorted({int(m[1]) * (12 if m[2] == "년" else 1) for m in month_matches})
    for channel in ["영업점", "인터넷", "스마트폰"]:
        for match in re.finditer(channel, question):
            tail = question[match.end():match.end()+12]
            if not re.match(r".{0,7}(?:없이|말고|제외|않고)", tail):
                plan.channels.append(channel)
                break
    if "모바일" in question and "스마트폰" not in plan.channels:
        plan.channels.append("스마트폰")
    if ("비대면" in question or re.search(r"영업점.{0,7}없이", question)) and not plan.channels:
        plan.channels = ["인터넷", "스마트폰"]
    if "단리" in question:
        plan.interest_type = "S"
    elif "복리" in question:
        plan.interest_type = "M"
    plan.equal_rates = bool("기본금리" in text and "최고금리" in text and re.search(r"같|동일", question))
    ages = list(re.finditer(r"(?:만\s*)?(\d{1,3})\s*세(?!\s*(?:이상|이하|미만|초과))", question))
    if ages and not re.search(r"\d\s*세?\s*[~∼〜-]\s*\d\s*세", question):
        plan.age = int(ages[0][1])
    if re.search(r"여성|여자", question):
        plan.gender = "female"
    elif re.search(r"남성|남자", question):
        plan.gender = "male"
    if "직장인" in question or "재직자" in question:
        plan.employment = "salaried"
    elif "개인사업자" in question or "자영업자" in question:
        plan.employment = "self_employed"
    elif "학생" in question:
        plan.employment = "student"
    if re.search(r"여성\s*전용|여성만\s*가입", question):
        plan.audience_only = "female"
    elif re.search(r"남성\s*전용|남성만\s*가입", question):
        plan.audience_only = "male"
    elif re.search(r"직장인\s*전용|직장인만\s*가입", question):
        plan.audience_only = "salaried"
    if re.search(r"청년|MZ", question, re.I):
        plan.bonus_topics.append("youth")
    if re.search(r"첫\s*(?:고객|거래|예금)|처음\s*거래|신규\s*고객", question):
        plan.bonus_topics.append("first_customer")
    if re.search(r"급여\s*이체|소득\s*이체", question):
        if re.search(r"(?:급여|소득)\s*이체.{0,7}(?:못|없|어렵|어려|불가|안\s*해)", question):
            plan.warnings.append("급여이체가 어렵다는 요청입니다. 이체 실적 우대는 충족으로 판정하지 않으며 상품별 확인이 필요합니다.")
        else:
            plan.bonus_topics.append("salary")
    if re.search(r"대출|주택담보|신용카드\s*상품|주식\s*종목", question) and not plan.product_ids:
        plan.block_reason = "현재 수집본은 은행 정기예금이며 질문에 해당하는 상품 유형이 없습니다."
    explicit = explicit or {}
    allowed = {"bank_ids", "product_ids", "months", "channels", "age", "gender", "employment", "bonus_topic", "include_unknown"}
    if set(explicit) - allowed:
        raise ValueError("지원하지 않는 필터 항목입니다.")
    for key in ["bank_ids", "product_ids", "months", "channels"]:
        values = explicit.get(key) or []
        if key == "months":
            values = [int(value) for value in values]
        previous = getattr(plan, key)
        if values and previous:
            values = [value for value in values if value in previous]
            if not values:
                raise FilterConflict("질문과 선택한 은행·기간·가입방법 조건이 서로 다릅니다.")
        if values:
            setattr(plan, key, sorted(set(values)))
    for key in ["age", "gender", "employment"]:
        value = explicit.get(key)
        if value is not None:
            previous = getattr(plan, key)
            if previous is not None and previous != value:
                label = {"age": "만 나이", "gender": "성별", "employment": "현재 상태"}[key]
                raise FilterConflict(f"질문과 선택란의 {label} 정보가 서로 다릅니다.")
            setattr(plan, key, value)
    # 우대항목은 동시에 존재할 수 있다. 질문과 선택값을 합쳐 모두 확인한다.
    topic = explicit.get("bonus_topic")
    if topic is not None:
        if not isinstance(topic, str) or topic not in BONUS_LABELS:
            raise ValueError("우대조건 선택값을 확인하세요.")
        plan.bonus_topics.append(topic)
    plan.bonus_topics = sorted(set(plan.bonus_topics))
    plan.include_unknown = explicit.get("include_unknown", True)
    if plan.age is not None and (isinstance(plan.age, bool) or not isinstance(plan.age, int) or not 0 <= plan.age <= 120):
        raise ValueError("만 나이는 0~120의 정수여야 합니다.")
    if plan.gender not in {None, "female", "male"} or plan.employment not in {None, "salaried", "self_employed", "student", "other"}:
        raise ValueError("가입자 정보 선택값을 확인하세요.")
    if not set(plan.bank_ids) <= set(bank_map) or not set(plan.channels) <= {"영업점", "인터넷", "스마트폰"}:
        raise ValueError("은행·가입방법 선택값을 확인하세요.")
    if not set(plan.product_ids) <= {p["product_id"] for p in products}:
        raise ValueError("선택한 상품을 수집본에서 확인할 수 없습니다.")
    if any(month <= 0 or month > 120 for month in plan.months):
        raise ValueError("공시 기간 선택값을 확인하세요.")
    return plan


def matching_options(product, plan):
    return [option for option in product["rate_options"]
            if (not plan.months or int(option["save_trm"]) in plan.months)
            and (not plan.interest_type or option["intr_rate_type"] == plan.interest_type)
            and option.get("intr_rate") is not None
            and (not plan.equal_rates or (option.get("intr_rate2") is not None
                 and Decimal(str(option["intr_rate"])) == Decimal(str(option["intr_rate2"]))))]


def bonus_matches(product, topic):
    conditions = product["base_info"].get("spcl_cnd") or ""
    return bool(re.search(BONUS_PATTERNS[topic], conditions, re.I))


def bonus_relevance(product, plan):
    return sum(bonus_matches(product, topic) for topic in plan.bonus_topics)


class ProductSearch:
    def __init__(self, vector_store, data_path: Path):
        self.vector_store = vector_store
        self.payload = json.loads(data_path.read_text(encoding="utf-8"))
        self.products = self.payload["products"]
        self.lookup = {product["product_id"]: product for product in self.products}

    def search(self, question, filters=None, k=3):
        plan = parse_query(question, self.products, filters)
        candidates, decisions = [], {}
        excluded = []
        for product in self.products:
            pid, base = product["product_id"], product["base_info"]
            if plan.financial_group and product.get("financial_group", "020000") != plan.financial_group:
                continue
            if (plan.block_reason or (plan.bank_ids and base["fin_co_no"] not in plan.bank_ids)
                    or base["fin_co_no"] in plan.excluded_bank_ids):
                continue
            if plan.product_ids and pid not in plan.product_ids:
                continue
            if plan.channels and not any(channel in (base.get("join_way") or "") for channel in plan.channels):
                continue
            options = matching_options(product, plan)
            if (plan.months or plan.interest_type or plan.equal_rates) and not options:
                continue
            if any(not bonus_matches(product, topic) for topic in plan.bonus_topics):
                continue
            decision = eligibility(product, plan)
            if plan.months and "회전주기" in (base.get("etc_note") or ""):
                decision["pending"].append("선택 기간은 가입기간이 아닌 회전주기 금리입니다. 가입기간 추가 확인 필요")
                if decision["status"] != "excluded":
                    decision["status"] = "needs_confirmation"
            if "youth" in plan.bonus_topics:
                youth_lines = [line for line in (base.get("spcl_cnd") or "").splitlines() if re.search(r"청년|MZ", line, re.I)]
                if not youth_lines:
                    continue
                if plan.age is None:
                    decision["pending"].append("청년 우대의 상품별 나이 범위와 비교하려면 만 나이가 필요함")
                    decision["status"] = "needs_confirmation" if decision["status"] != "excluded" else "excluded"
                else:
                    bounds = [age_bounds(line) for line in youth_lines]
                    if all(low is not None and high is not None and not low <= plan.age <= high for low, high in bounds):
                        decision["rejected"].append("공시된 청년 우대 나이 범위에 해당하지 않음")
                        decision["status"] = "excluded"
                    elif not any(low is not None and high is not None and low <= plan.age <= high for low, high in bounds):
                        decision["pending"].append("청년 우대의 정확한 나이 범위를 공시 문구에서 확인할 수 없음")
                        decision["status"] = "needs_confirmation" if decision["status"] != "excluded" else "excluded"
                    else:
                        decision["matched"].append("공시된 청년 우대 나이 범위에 해당: " + " / ".join(youth_lines))
            if "salary" in plan.bonus_topics:
                decision["pending"].append("재직 여부와 급여·소득 이체실적은 별도 조건이며 실적 확인 필요")
                decision["status"] = "needs_confirmation" if decision["status"] != "excluded" else "excluded"
            if decision["status"] == "excluded" or (not plan.include_unknown and decision["pending"]):
                excluded.append({"product_id": pid, "reasons": decision["rejected"] + decision["pending"]})
                continue
            decisions[pid] = decision
            candidates.append(product)
        # 먼저 하드 필터를 통과한 후보만 벡터 검색에 넘긴다. 필터 결과가 0이면 다른 상품으로 채우지 않는다.
        distances = {}
        if candidates:
            ids = [product["product_id"] for product in candidates]
            pairs = self.vector_store.similarity_search_with_score(
                question, k=len(ids), filter={"product_id": {"$in": ids}},
            )
            distances = {doc.metadata["product_id"]: float(distance) for doc, distance in pairs}
            if set(distances) != set(ids):
                raise ValueError("필터 후보와 벡터 색인의 상품이 다릅니다. 색인을 확인하세요.")
        ranked = sorted(candidates, key=lambda p: (
            -bonus_relevance(p, plan), distances[p["product_id"]], p["product_id"],
        ))
        rows, documents = [], []
        for rank, product in enumerate(ranked, 1):
            pid, base = product["product_id"], product["base_info"]
            decision = decisions[pid]
            rows.append({"rank": rank, "product_id": pid, "bank_name": base["kor_co_nm"],
                         "product_name": " ".join(base["fin_prdt_nm"].split()), "join_way": base.get("join_way", ""),
                         "status": decision["status"], "matched": decision["matched"], "pending": decision["pending"],
                         "distance": distances[pid], "bonus_relevance": bonus_relevance(product, plan)})
            explanation = "\n".join(decision["matched"] + decision["pending"])
            text = product["search_text"].strip() + ("\n공시 조건 검토:\n" + explanation if explanation else "")
            documents.append(Document(page_content=text, metadata={
                "product_id": pid, "product_type": product["product_type"], "bank_name": base["kor_co_nm"],
                "product_name": base["fin_prdt_nm"], "dcls_month": base["dcls_month"],
                **{field: self.payload[field] for field in ["source_type", "source_name", "source_url", "collected_at"]},
            }))
        info = {"version": SEARCH_VERSION, "filters": asdict(plan), "candidate_count": len(rows),
                "candidates": rows, "excluded_by_eligibility": excluded,
                "selected_count": min(k, len(rows)) if k is not None else len(rows),
                "notice": "공시자료에 명시된 조건의 검토이며 최종 가입 가능 여부·적용금리를 확정하지 않습니다. "
                          "요청한 우대항목을 모두 명시한 상품만 찾으며, 실제 충족 여부·중복 적용·합산 한도는 별도 확인이 필요합니다."}
        if not rows and plan.bonus_topics:
            labels = ", ".join(BONUS_LABELS[topic] for topic in plan.bonus_topics)
            info["empty_reason"] = (
                f"현재 수집본에서 요청한 우대항목({labels})을 모두 명시하고 "
                "선택한 은행·기간·가입방법·가입자 검토 조건에 맞는 상품을 찾지 못했습니다. "
                "우대항목을 함께 요청한 것은 입력 충돌이 아닙니다. "
                "추가 우대조건을 선택 해제하거나 다른 조건을 조정해 다시 검색할 수 있습니다."
            )
        return SearchResult(documents=documents[:k] if k is not None else documents, info=info)
