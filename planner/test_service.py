"""python -m unittest -v planner.test_service. 외부 접속 없이 실패 조건을 재현한다."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from uuid import uuid4
from unittest.mock import Mock

from fastapi.testclient import TestClient
from .api import create_app
from .events import EventBus, assess, LoggingAgent
from .tools import make_tools
from .finlife import ToolError
from .intent import RequestIntent, analyze, rules
from .agent import run


def fixture(fail_company=False):
    def read(kind):
        if kind == "company":
            if fail_company:
                raise ToolError("INVALID_KEY","금융회사 테스트 키 누락")
            return [{"fin_co_no":"0000001","kor_co_nm":"검증은행","dcls_month":"202610","homp_url":"https://bank.example"}],[]
        rows, opts = [], []
        for code,channel,rate in (("A","스마트폰,인터넷",2.0),("B","인터넷",4.0)):
            key = dict(fin_co_no="0000001",fin_prdt_cd=code,dcls_month="202610")
            rows.append(dict(key,kor_co_nm="검증은행",fin_prdt_nm="검증상품 "+code,join_way=channel,etc_note="가입금액: 1만원~1억원"))
            opts.append(dict(key,save_trm="12",intr_rate_type="S",intr_rate=rate))
        return rows, opts
    return make_tools(read)


CASES = [
    ("즉시 충족","스마트폰 예금 12개월, 300만원. 은행 연락처도 알려 줘.",["A"],0),
    ("재계획","스마트폰 예금 기본금리 3% 이상. 부족하면 인터넷도 허용.",["B"],1),
    ("상한 도달","영업점 예금 기본금리 9% 이상. 대안으로 스마트폰 또는 인터넷 허용.",[],2),
    ("Tool 부분 실패","스마트폰 예금과 은행 연락처를 찾아줘.",["A"],0),
    ("Tool 없는 요청","안녕",[],0),
]


def chat(client, msg, session=None):
    response = client.post("/api/chat",json={"session_id":session or str(uuid4()),"message":msg})
    response.raise_for_status()
    return response.json()


def scenarios(out=None):
    records = []
    for label, msg, expected, attempts in CASES:
        with TemporaryDirectory() as tmp:
            client = TestClient(create_app(Path(tmp)/"db",fixture(label=="Tool 부분 실패"),use_model=False))
            result = chat(client,msg)
            ids = [p["product_code"] for p in result["accepted"]]
            events = result["events"]
            assert ids == expected and sum(e["kind"]=="replan" for e in events)==attempts,(label,ids)
            if label=="재계획":
                assert any(e["kind"]=="cache.hit" for e in events)
            if label=="상한 도달":
                assert "상한" in result["answer"] and result["evaluation"]["status"]=="이상"
            if label=="Tool 부분 실패":
                assert result["errors"][0]["code"]=="INVALID_KEY"
            if label=="Tool 없는 요청":
                assert not any(e["kind"]=="tool.request" for e in events)
            records.append(dict(scenario=label, request=msg,expected_codes=expected,expected_replans=attempts,
                                difference="없음",result=result))
    if out:
        Path(out).write_text(json.dumps(records,ensure_ascii=False,indent=2),encoding="utf8")
    return records


class ServiceTests(unittest.TestCase):
    def setUp(self):
        tmp=TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db=Path(tmp.name)/"db"
        self.client=TestClient(create_app(self.db,fixture(),use_model=False))
        self.sid=str(uuid4())

    def test_scenarios(self):
        self.assertEqual(len(scenarios()),5)

    def test_compound_won_and_cap(self):
        for text, amount in (("1억 2천만원",120000000),("1억 2천5백만원",125000000),
                             ("1억 2,000만 원",120000000),("1.2억원",120000000),
                             ("3백만원",3000000),("2만 5천원",25000)):
            with self.subTest(text=text):
                self.assertEqual(rules(text,{}).amount_krw,amount)
        reply = chat(self.client,"스마트폰 예금에 1억 2천만원을 예치하고 싶어.")
        self.assertEqual(reply["conditions"]["amount_krw"],120000000)
        self.assertEqual(reply["accepted"],[])
        self.assertEqual(rules("예금 1억~2억원",{}).intent,"clarify")

    def test_excluded_channel_does_not_return_from_model(self):
        model = Mock()
        model.with_structured_output.return_value.invoke.return_value = RequestIntent(
            intent="compare",product_type="deposit",channels=["스마트폰","인터넷"],reason="채널 추출")
        for text in ("스마트폰 말고 인터넷으로만 예금", "인터넷 예금, 모바일은 빼고"):
            self.assertEqual(analyze(text,{},model)[0].channels,["인터넷"])
        req,_ = analyze("스마트폰 제외하고 예금",{},model)
        self.assertEqual((req.intent,req.channels),("clarify",[]))
        r = chat(self.client,"스마트폰 말고 인터넷으로만 예금을 비교해 줘.")
        calls = [e["args"]["channel"] for e in r["events"] if e.get("kind")=="tool.request" and e["tool"]=="search_products"]
        self.assertEqual(calls,["인터넷"])

    def test_target_count_and_partial_results(self):
        r = chat(self.client,"스마트폰 예금 두 개를 비교해줘. 부족하면 인터넷도 허용해.")
        self.assertEqual([p["product_code"] for p in r["accepted"]],["B","A"])
        self.assertEqual([p["matched_channel"] for p in r["accepted"]],["인터넷","스마트폰"])
        self.assertEqual(sum(e["kind"]=="replan" for e in r["events"]),1)
        partial = chat(self.client,"스마트폰 예금 두 개를 찾아줘. 부족하면 영업점도 허용해.")
        self.assertEqual([p["product_code"] for p in partial["accepted"]],["A"])
        self.assertIn("2개 중 1개",partial["answer"])
        one = chat(self.client,"인터넷 예금 한 개를 비교해줘")
        self.assertEqual([p["product_code"] for p in one["accepted"]],["B"])

    def test_memory_and_logs(self):
        r=chat(self.client,"스마트폰 예금 300만원",self.sid)
        r=chat(self.client,"같은 조건에서 인터넷으로 바꿔줘",self.sid)
        self.assertEqual((r["conditions"]["amount_krw"],r["conditions"]["channels"]),(3000000,["인터넷"]))
        chat(self.client,"안녕")
        self.assertEqual(len(self.client.get("/api/logs").json()),2)
        path="/api/logs/"+self.sid
        self.assertEqual(len({e["run_id"] for e in self.client.get(path).json()}),2)
        self.assertNotEqual(self.client.put(path,json={}).status_code,200)
        self.assertEqual(self.client.delete(path).status_code,204)
        self.assertEqual(self.client.get(path).status_code,404)

    def test_clarify_and_resume(self):
        self.assertEqual(chat(self.client,"예금 300만원",self.sid)["accepted"],[])
        self.assertTrue(chat(self.client,"스마트폰",self.sid)["accepted"])

    def test_logging_optional(self):
        other=TestClient(create_app(self.db,fixture(),use_model=False,logging=False))
        self.assertTrue(chat(other,"스마트폰 예금")["accepted"])
        self.assertEqual(other.get("/api/logs").json(),[])
        bus=EventBus([LoggingAgent(lambda event: 1/0)])
        bus.emit("stage.start",stage="test")
        self.assertEqual(len(bus.events),1)

    def test_schedule(self):
        data=dict(product_type="deposit",company_code="0000001",product_code="A",product_name="검증상품 A",
                  disclosure_month="202610",review_at="2026-11-20T10:00:00+09:00",end_at="2026-11-20T10:30:00+09:00")
        post=lambda d:self.client.post("/api/plans",json=d)
        first=post(data)
        self.assertEqual(first.status_code,201)
        plan_id=first.json()["plan"]["id"]
        self.assertEqual(post(data).json()["overlaps"][0]["id"],plan_id)
        path="/api/plans/"+plan_id
        data.update(review_at=data["end_at"],end_at="2026-11-20T11:00:00+09:00")
        self.assertEqual(self.client.put(path,json=data).json()["overlaps"],[])
        self.assertEqual(self.client.get(path).json()["product_code"],"A")
        self.assertEqual(post(dict(data,end_at=data["review_at"])).status_code,422)
        reopened=TestClient(create_app(self.db,fixture(),use_model=False))
        self.assertEqual(len(reopened.get("/api/plans").json()),2)
        self.assertEqual(reopened.delete(path).status_code,204)
        self.assertEqual(reopened.get(path).status_code,404)

    def test_anomaly_diagnosis(self):
        calls=[]
        def diagnose(r):
            calls.append(r)
            return "테스트 모델 진단"
        p={"kind":"plan","tools":["X"]}
        t={"kind":"tool.request","tool":"X","args":{"a":1}}
        self.assertEqual(assess([],diagnose)["status"],"판정 불가")
        self.assertEqual(assess([p,t],diagnose)["status"],"정상")
        self.assertFalse(calls)
        for events in ([p,t,t],[p,t,{"kind":"replan"},{"kind":"replan"}],[t]):
            self.assertEqual(assess(events,diagnose)["diagnosis"],"테스트 모델 진단")
        self.assertEqual(len(calls),3)

    def test_structured_model_routing(self):
        model = Mock()
        model.with_structured_output.return_value.invoke.return_value = RequestIntent(
            intent="compare",channels=["영업점","스마트폰","인터넷"],product_type="deposit",
            min_rate=9,reason="가입 경로와 금리 하한이 지정된 비교 요청")
        model.invoke.return_value.content = "두 대안 경로가 모두 금리 조건에 미달했습니다."
        bus = EventBus([LoggingAgent(lambda e: None)])
        result = run("비교 요청",{},fixture(),bus,model)
        self.assertEqual(result["mode"],"GMS")
        self.assertEqual(result["evaluation"]["diagnosis"],model.invoke.return_value.content)
        model.invoke.assert_called_once()
