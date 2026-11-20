"""실습 ZIP의 교체 가능한 분석기를 사용한다. 모델이 없으면 제한된 입력 문법을 명시한다."""
import os
import re
from decimal import Decimal
from datetime import datetime, timedelta
from pathlib import Path
from typing import Literal

from dotenv import dotenv_values
from pydantic import BaseModel, Field
from .finlife import KST

Channel = Literal["스마트폰", "인터넷", "영업점"]
CHANNELS = {"스마트폰": "스마트폰", "모바일": "스마트폰", "인터넷": "인터넷", "영업점": "영업점"}


class RequestIntent(BaseModel):
    intent: Literal["compare","help","company","clarify"]
    followup: bool = False
    product_type: Literal["deposit","saving"] | None = Field(None,description="예금=deposit, 적금=saving")
    channels: list[Channel] | None = Field(None,description="스마트폰 또는 모바일은 스마트폰, 온라인 웹은 인터넷. 언급 순서")
    amount_krw: int | None = Field(None, gt=0)
    candidate_count: int | None = Field(None, gt=0, description="사용자가 명시한 서로 다른 상품 수")
    min_rate: float | None = Field(None, ge=0)
    months: int | None = Field(None, gt=0)
    saving_method: Literal["정액적립식","자유적립식"] | None = None
    requested_on: str | None = None
    review_at: str | None = None
    contacts: bool | None = None
    company: str | None = None
    reason: str = Field(max_length=240)


NUMBER = r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?"
SMALL_GROUP = re.compile(rf"(?:(?P<thousand>{NUMBER})?천)?(?:(?P<hundred>{NUMBER})?백)?"
                         rf"(?:(?P<ten>{NUMBER})?십)?(?P<ones>{NUMBER})?")
MONEY = re.compile(r"(?<![\d.,-])(\d[\d.,억만천백십]*(?:\s+[\d.,억만천백십]+)*)\s*원")


def parse_won(expression):
    """억·만 단위별로 나눈 뒤 각 묶음의 천·백·십을 합산한다."""
    groups = re.fullmatch(r"(?:(?P<eok>[^억만]*)억)?(?:(?P<man>[^억만]*)만)?(?P<won>[^억만]*)",
                          re.sub(r"\s+", "", expression))
    if not groups:
        raise ValueError
    total = Decimal(0)
    for name, scale in (("eok", 100000000), ("man", 10000), ("won", 1)):
        group = groups[name]
        if group is None or (name == "won" and not group):
            continue
        parts = SMALL_GROUP.fullmatch(group)
        if not parts:
            raise ValueError
        subtotal = Decimal(1 if not group else 0)
        for field, unit, multiplier in (("thousand","천",1000),("hundred","백",100),("ten","십",10),("ones","",1)):
            if parts[field] is not None:
                subtotal += Decimal(parts[field].replace(",", "")) * multiplier
            elif unit and unit in group:
                subtotal += multiplier
        total += subtotal * scale
    if total <= 0 or total != int(total):
        raise ValueError
    return int(total)


def rules(message, previous):
    text = message.strip()
    help_request = re.fullmatch(r"(안녕(?:하세요)?|도움말|사용법|어떻게 사용해)[?!. ]*", text)
    followup = bool(previous and (previous.get("needs_input") or re.search("같은|그대로|바꿔|이번엔|거기서|대신|에서만", text)))
    result = {"intent": "help" if help_request else "compare", "followup": followup,
              "reason": "인사·사용법 요청" if help_request else "입력에서 비교 조건 추출"}
    if help_request:
        return RequestIntent(**result)
    if "적금" in text:
        result["product_type"] = "saving"
    elif "예금" in text or "목돈" in text:
        result["product_type"] = "deposit"
    mentions = list(re.finditer("|".join(CHANNELS),text))
    excluded = {CHANNELS[m.group()] for m in mentions
                if re.match(r"\s*(?:은|는|을|를|으로는|으로|로는|로)?\s*(?:말고|빼고|제외|불가|싫|안\s*(?:돼|되|됨))",text[m.end():])}
    channels = list(dict.fromkeys(CHANNELS[m.group()] for m in mentions if CHANNELS[m.group()] not in excluded))
    if excluded and not channels:
        result.update(intent="clarify", channels=[], reason="제외한 경로 외에 허용하는 가입 경로를 알려 주세요.")
    if channels:
        if len(channels) > 1 and not re.search("허용|괜찮|대안|안 되면|부족하면|또는|가능", text):
            result.update(intent="clarify", reason="가입 경로를 바꿔도 되는지 알려 주세요.")
        result["channels"] = channels
    amounts = MONEY.findall(text)
    if amounts:
        try:
            if re.search(r"(?:억|만|천|원|\d)\s*(?:~|～|부터|에서)\s*\d", text):
                raise ValueError
            values = {parse_won(amount) for amount in amounts}
            if len(values) != 1:
                raise ValueError
            result["amount_krw"] = values.pop()
        except ValueError:
            result.update(intent="clarify", reason="비교할 예치액 또는 월 납입액 하나를 원 단위로 알려 주세요.")
    count = re.search(r"(\d+|한|하나|두|둘|세|네)\s*(?:개(?!월)|가지|종류|상품)", text)
    if count:
        counts = {"한":1,"하나":1,"두":2,"둘":2,"세":3,"네":4}
        n = counts.get(count[1]) or int(count[1])
        if n:
            result["candidate_count"] = n
        else:
            result.update(intent="clarify", reason="비교할 상품 수를 1개 또는 2개로 지정해 주세요.")
    term = re.search(r"(\d+)\s*(개월|년)(?!\d)",text)
    if term and len(term[1]) < 4:
        result["months"] = int(term[1]) * (12 if term[2]=="년" else 1)
    threshold = re.search(r"(\d+(?:\.\d+)?)\s*%\s*(이상|부터)", text)
    if threshold:
        result["min_rate"] = float(threshold[1])
    for name in ("정액","자유"):
        if name in text:
            result["saving_method"] = name + "적립식"
    if re.search("연락처|확인처|홈페이지|전화",text):
        result["contacts"] = True
        company = re.search(r"([가-힣A-Za-z]+은행|\d{7})\s*(?:의\s*)?(?:연락처|확인처|홈페이지|전화)",text)
        if company and not result.get("product_type") and not followup:
            result.update(intent="company",company=company[1],reason="금융회사 확인처만 요청")
    today = datetime.now(KST).date()
    iso = re.search(r"\d{4}-\d\d-\d\d",text)
    md = re.search(r"(?:(\d{4})년\s*)?(\d{1,2})월\s*(\d{1,2})일",text)
    day = iso[0] if iso else None
    if md:
        day = f"{int(md[1] or today.year):04}-{int(md[2]):02}-{int(md[3]):02}"
    if not day:
        for label, delta in (("오늘",0),("내일",1),("모레",2)):
            if label in text:
                day = (today + timedelta(days=delta)).isoformat()
                break
    tm = re.search(r"(오전|오후)?\s*(\d{1,2})(?:시(?:\s*(\d{1,2})분)?|:(\d{2}))",text)
    if day:
        if not (tm and re.search("검토|예약|일정",text)):
            result["requested_on"] = day
        if tm:
            hour = int(tm[2])
            if tm[1]:
                hour = hour % 12 + (12 if tm[1]=="오후" else 0)
            result["review_at"] = f"{day}T{hour:02}:{int(tm[3] or tm[4] or 0):02}:00+09:00"
    if re.search(r"이하|미만|세후|중도해지",text) or (not excluded and re.search(r"제외하고|빼고", text)):
        result.update(intent="clarify", reason="기간·가입 경로·금액·최저 기본금리 중 비교할 조건을 알려 주세요.")
    return RequestIntent(**result)


def make_model():
    root = Path(__file__).resolve().parent
    config = {**dotenv_values(root.parent/".env"), **dotenv_values(root/".env"), **os.environ}
    key = config.get("GMS_API_KEY") or config.get("GMS_KEY")
    if not key:
        return None
    from langchain_openai import ChatOpenAI
    return ChatOpenAI(model="claude-haiku-5-5", api_key=key,
                      base_url="https://gms.ssafy.io/gmsapi/api.anthropic.com/v1",
                      default_headers={"x-api-key": key}, timeout=15, max_retries=0)


def analyze(message, memory, model):
    if model is None:
        return rules(message, memory), "규칙 모드"
    system = ("금감원 12개월 예적금 비교 요청을 분류한다. 명시적으로 말한 조건만 추출하고 나머지는 null. "
              "예금 또는 적금과 가입 경로만 명확하면 compare. 금액과 금리 하한은 선택값이며 없어도 비교 가능. "
              "channels는 사용자가 허용한 순서만. 명시된 변경만 추출. 비교 기준일과 검토 예약 시각을 구분. "
              "기간·금액·기본금리 하한·경로 외 지원하지 않는 필수 조건은 clarify. "
              "reason에는 조건이나 되물을 질문 한 문장. 오늘은 " + datetime.now(KST).date().isoformat())
    result = model.with_structured_output(RequestIntent, method="function_calling", strict=False).invoke([
        ("system",system), ("human",f"직전 요청 요약: {memory}\n현재 요청: {message}")])
    # 통화 단위와 명시한 경로는 원문에서 재확인한다. 모델이 명시값을 누락해도 보존한다.
    explicit = rules(message,memory)
    fields = explicit.model_dump(exclude_none=True,exclude={"intent","reason","followup"})
    if explicit.intent == "clarify":
        fields.update(intent="clarify",reason=explicit.reason)
    # 짧은 지원 문법만으로 구성된 요청은 추가 조건을 되물을 필요가 없다.
    vocabulary = r"영업점|스마트폰|모바일|인터넷|정기예금|예금|적금|기본금리|연|이상|부족하면|대안으로|또는|허용|개월|만원|원|[0-9%.,\s]"
    if (result.intent=="clarify" and explicit.intent=="compare" and explicit.product_type and
            explicit.channels and not re.sub(vocabulary,"",message)):
        fields.update(intent="compare",reason="명시된 상품과 가입 경로로 비교할 수 있습니다.")
    if explicit.product_type and explicit.channels and result.intent == "company" and explicit.intent == "compare":
        fields.update(intent="compare",reason="상품 비교와 함께 은행 확인처를 요청했습니다.")
    date_words = re.search(r"\d{4}-\d|\d+\s*[월일]|오늘|내일|모레|요일|이번 주|다음 주|어제",message)
    if not date_words:
        fields.update(requested_on=None,review_at=None)
    elif explicit.review_at and not explicit.requested_on and not re.search("기준|공시",message):
        fields["requested_on"] = None
    if explicit.followup:
        fields["followup"] = True
    if not re.search("개월|[일이삼사오육칠팔구십0-9]\\s*년",message):
        fields["months"] = None
    return result.model_copy(update=fields), "GMS"
