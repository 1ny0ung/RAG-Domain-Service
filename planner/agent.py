from datetime import datetime
from time import monotonic
from typing import TypedDict

from langgraph.graph import END, START, StateGraph

from .intent import analyze

SEARCH = "search_products"
DETAIL = "get_product_detail"
COMPANY = "search_financial_companies"
NOTICE = "금감원 공시를 비교한 결과입니다. 금융 전문가의 조언을 대신하지 않습니다."


class State(TypedDict, total=False):
    message: str
    previous: dict
    conditions: dict
    intent: str
    explanation: str
    mode: str
    tools: list
    index: int
    cache: dict
    accepted: list
    excluded: list
    errors: list
    companies: list
    basis: dict
    retry: bool
    reason: str
    answer: str


def run(message, previous, registry, bus, model=None, limit=2):
    def analyze_node(s):
        try:
            req, mode = analyze(message, previous, model)
        except Exception:
            return {"intent":"clarify", "explanation":"입력 형식 또는 GMS 설정을 확인하고 다시 요청해 주세요.",
                    "conditions":{}, "mode":"분석 실패"}
        conditions = dict(previous.get("conditions", {})) if req.followup else {}
        changes = req.model_dump(exclude_none=True, exclude={"intent","followup","reason"})
        if changes.get("product_type") and changes["product_type"] != conditions.get("product_type"):
            conditions.pop("saving_method",None)
            if "amount_krw" not in changes:
                conditions.pop("amount_krw",None)
        conditions.update(changes)
        intent, why = req.intent, req.reason
        if intent == "compare":
            if not conditions.get("product_type") or not conditions.get("channels"):
                intent, why = "clarify", "예금·적금 중 어느 상품인지, 원하는 가입 경로는 어디인지 알려 주세요."
            elif conditions.get("months",12) != 12:
                intent, why = "clarify", "현재 12개월 상품을 비교합니다. 12개월로 조회할까요?"
            elif conditions.get("candidate_count", 1) > 2:
                intent, why = "clarify", "한 번에 최대 두 상품을 비교합니다. 한 개 또는 두 개로 조회할까요?"
        if intent == "company" and not conditions.get("company"):
            intent, why = "clarify", "확인하려는 은행명을 알려 주세요."
        bus.emit("decision", intent=intent, mode=mode, reason=why, conditions=conditions)
        return {"conditions":conditions,"intent":intent,"explanation":why,"mode":mode}

    def plan(s):
        names = []
        if s["intent"] == "compare":
            names = [SEARCH, DETAIL]
            if s["conditions"].get("contacts"):
                names.append(COMPANY)
        elif s["intent"] == "company":
            names = [COMPANY]
        bus.emit("plan", tools=names, attempt=s["index"]+1)
        return {"tools":names}

    def execute(s):
        cache, errors = dict(s["cache"]), list(s["errors"])
        def call(name, **args):
            key = (name, tuple(sorted(args.items())))
            if key in cache:
                bus.emit("cache.hit", tool=name, args=args)
                return cache[key]
            bus.emit("tool.request", tool=name, args=args)
            start = monotonic()
            res = registry[name].run(**args)
            data = res.get("data",{})
            if name == SEARCH:
                summary = {"candidates":[p["product_code"] for p in data.get("candidates",[])],
                           "matching_count":data.get("matching_count"), "basis":data.get("basis")}
            elif name == DETAIL:
                summary = {k:data.get(k) for k in ("product_code","term_status","rate_status","options")}
            else:
                summary = {"companies":data.get("companies",[])}
            bus.emit("tool.response", tool=name, ok=res["ok"], code=res.get("error",{}).get("code"),
                     elapsed_ms=round((monotonic()-start)*1000), result=summary if res["ok"] else res["error"])
            if not res["ok"]:
                errors.append({"tool":name, **res["error"]})
            cache[key] = res
            return res

        c = s["conditions"]
        accepted, excluded = list(s["accepted"]), list(s["excluded"])
        companies, basis = [], s["basis"]
        if SEARCH in s["tools"]:
            args = {k:c[k] for k in ("product_type","amount_krw","requested_on","saving_method") if k in c}
            res = call(SEARCH, channel=c["channels"][s["index"]], **args)
            data = res.get("data",{})
            basis = data.get("basis",basis)
            excluded.extend({"product":p["product_name"],"reason":" · ".join(p["reasons"])} for p in data.get("needs_confirmation",[]))
            excluded.extend({"product":"후보 "+str(n)+"개","reason":label} for label,n in data.get("excluded_counts",{}).items())
            for p in data.get("candidates",[]):
                detail = call(DETAIL, **{k:v for k,v in args.items() if k!="saving_method"},
                              company_code=p["company_code"], product_code=p["product_code"])
                if not detail["ok"]:
                    excluded.append({"product":p["product_name"],"reason":"상세 조회 실패"})
                    continue
                company = {}
                if COMPANY in s["tools"]:
                    contacts = call(COMPANY, query=p["company_code"]).get("data",{}).get("companies",[])
                    company = contacts[0] if contacts else {}
                accepted.append({**p,"product_type":c["product_type"],"company":company,
                                 "matched_channel":c["channels"][s["index"]],
                                 "preferential_conditions":detail["data"]["preferential_conditions"]})
        elif COMPANY in s["tools"]:
            companies = call(COMPANY, query=c["company"]).get("data",{}).get("companies",[])
        return {"cache":cache,"accepted":accepted,"excluded":excluded,"errors":errors,"basis":basis,"companies":companies}

    def judge(s):
        c = s["conditions"]
        by_product, excluded = {}, list(s["excluded"])
        for p in s["accepted"]:
            rate = p["base_rate"]
            if rate < c.get("min_rate",0):
                excluded.append({"product":p["product_name"],"reason":f"기본금리 {rate}%가 요청 하한 {c['min_rate']}% 미만"})
                continue
            by_product.setdefault((p["company_code"],p["product_code"]),p)
        accepted = sorted(by_product.values(), key=lambda p: (-p["base_rate"],p["company_code"],p["product_code"]))
        accepted = accepted[:c.get("candidate_count",2)]
        required = c.get("candidate_count",1)
        reason, retry = "", False
        if s["intent"]=="compare" and len(accepted) < required:
            if any(e["tool"] == SEARCH and e["code"] not in ("NO_DATA","NOT_FOUND") for e in s["errors"]):
                reason = "조회 오류로 조건 충족을 확인할 수 없습니다."
            elif s["index"] >= limit:
                reason = f"재계획 상한 {limit}회에 도달했습니다."
            elif s["index"]+1 < len(c["channels"]):
                reason, retry = f"충족 후보가 {len(accepted)}개로 목표 {required}개에 미달해 다음 가입 경로를 조회합니다.", True
            else:
                reason = f"허용한 가입 경로에서 목표 {required}개 중 {len(accepted)}개를 확인했습니다."
        bus.emit("constraint.result", channel=c.get("channels",[])[s["index"]] if c.get("channels") else None,
                 accepted=len(accepted), excluded=len(excluded), reason=reason,
                 last_exclusions=excluded[-2:])
        if retry:
            bus.emit("replan", reason=reason, channel=c["channels"][s["index"]+1])
        return {"accepted":accepted,"excluded":excluded,"retry":retry,"reason":reason,"index":s["index"]+int(retry)}

    def respond(s):
        c = s["conditions"]
        if s["intent"]=="help":
            answer = "예: 스마트폰으로 가입할 12개월 예금에 300만 원을 넣고 싶어. 은행 확인처도 알려 줘."
        elif s["intent"]=="clarify":
            answer = s["explanation"]
        elif s["intent"]=="company":
            answer = "\n".join(f"{p['company_name']} · {p['homepage'] or '홈페이지 미공시'} · {p['call_center'] or '전화 미공시'}" for p in s["companies"]) or "은행 확인처를 찾지 못했습니다."
        else:
            paths = " → ".join(c["channels"][:s["index"]+1])
            lines = [f"{paths} 조회 · 12개월 · 세전 연 기본금리 기준"]
            for p in s["accepted"]:
                lines.append(f"{p['company_name']} · {p['product_name']} · {p['base_rate']}% · {p['matched_channel']} 가입")
            if c.get("amount_krw"):
                factor = 12 if c["product_type"]=="saving" else 1
                lines.append(f"12개월 납입 원금 {c['amount_krw']*factor:,}원. 금액 조건은 공시 최저·최고 한도와 비교했습니다.")
            if c.get("min_rate") is not None:
                lines.append(f"필요 기본금리는 연 {c['min_rate']}% 이상입니다. 개인별 우대금리는 확정할 수 없습니다.")
            if s["reason"]:
                lines.append(s["reason"])
            if s["basis"]:
                lines.append("금감원 공시월 " + ", ".join(s["basis"]["disclosure_months"]) + " · " + s["basis"]["note"])
            answer = "\n".join(lines)
        if s["errors"]:
            answer += "\n" + "\n".join(dict.fromkeys(e["message"] for e in s["errors"]))
        return {"answer":answer+"\n"+NOTICE}

    graph = StateGraph(State)
    for name, fn in (("analyze",analyze_node),("plan",plan),("execute",execute),("judge",judge),("respond",respond)):
        def wrapped(state, func=fn, label=name):
            bus.emit("stage.start",stage=label)
            try:
                return func(state)
            finally:
                bus.emit("stage.end",stage=label)
        graph.add_node(name,wrapped)
    graph.add_edge(START,"analyze")
    graph.add_edge("analyze","plan")
    graph.add_conditional_edges("plan",lambda s: "execute" if s["tools"] else "respond",["execute","respond"])
    graph.add_edge("execute","judge")
    graph.add_conditional_edges("judge",lambda s: "plan" if s["retry"] else "respond",["plan","respond"])
    graph.add_edge("respond",END)
    state = graph.compile().invoke({"message":message,"previous":previous,"index":0,"cache":{},"accepted":[],
                                    "errors":[],"excluded":[],"companies":[],"basis":{}})
    def diagnose(reasons):
        evidence = [e for e in bus.events if e["kind"] in ("replan","constraint.result")]
        return model.invoke(f"로그로 확인되는 원인을 한국어 한 문장으로 설명하세요. 징후 {reasons}, 판단 기록 {evidence}").content
    diagnosis = diagnose if model else None
    evaluation = bus.assessment(diagnosis)
    bus.emit("evaluation", **evaluation)
    return {k:state[k] for k in ("answer","mode","conditions","accepted","excluded","errors","basis","companies")} | {"evaluation":evaluation}
