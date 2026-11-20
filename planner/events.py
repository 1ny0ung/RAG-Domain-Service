"""실행 사실을 발행하고 저장 및 선택적 이상 진단을 분리한다."""
from collections import Counter
from datetime import datetime
import json
from .finlife import KST


class EventBus:
    def __init__(self, subscribers=()):
        self.subscribers = list(subscribers)
        self.events = []

    def assessment(self, diagnose=None):
        for sub in self.subscribers:
            if isinstance(sub, LoggingAgent):
                return sub.evaluate(diagnose)
        return {"status":"판정 불가","reasons":[],"diagnosis":None}

    def emit(self, kind, **data):
        event = {"kind": kind, "at": datetime.now(KST).isoformat(timespec="milliseconds"), **data}
        self.events.append(event)
        for subscriber in self.subscribers:
            try:
                subscriber(event)
            except Exception:
                # 로깅 저장 실패로 사용자의 비교 작업을 중단하지 않는다.
                continue


class LoggingAgent:
    def __init__(self, save):
        self.save = save
        self.events = []

    def __call__(self, event):
        self.events.append(event)
        self.save(event)

    def evaluate(self, diagnose):
        return assess(self.events, diagnose)


def assess(events, diagnose=None):
    planned, calls, findings = set(), Counter(), []
    replans = 0
    for event in events:
        if event["kind"] == "plan":
            planned = set(event["tools"])
        elif event["kind"] == "replan":
            replans += 1
        elif event["kind"] == "tool.request":
            name = event["tool"]
            calls[name, json.dumps(event["args"], sort_keys=True)] += 1
            if name not in planned:
                findings.append("계획 밖 호출 · " + name)
    if not calls:
        return {"status": "판정 불가", "reasons": [], "diagnosis": None}
    findings.extend("동일 입력 반복 · " + name for (name, _), n in calls.items() if n > 1)
    if replans >= 2:
        findings.append("재계획 2회 이상")
    diagnosis = None
    if findings and diagnose:
        try:
            diagnosis = diagnose(findings)
        except Exception:
            diagnosis = "진단 모델 연결을 확인하세요."
    return {"status": "이상" if findings else "정상", "reasons": findings, "diagnosis": diagnosis}
