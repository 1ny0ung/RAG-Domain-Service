from datetime import datetime
from pathlib import Path
import os
from threading import Lock
from typing import Literal
from uuid import UUID, uuid4

from fastapi import HTTPException
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from fastapi_offline import FastAPIOffline
from pydantic import AwareDatetime, BaseModel, Field, model_validator
from .agent import run
from .database import Store
from .events import EventBus, LoggingAgent
from .finlife import KST, fetch_rows, read_key
from .intent import make_model
from .tools import make_tools

HERE = Path(__file__).resolve().parent


class Chat(BaseModel):
    session_id: UUID
    message: str = Field(min_length=1,max_length=1200,pattern=r"\S")


class Review(BaseModel):
    product_type: Literal["deposit","saving"]
    company_code: str = Field(min_length=1,max_length=40)
    product_code: str = Field(min_length=1,max_length=120)
    product_name: str = Field(min_length=1,max_length=200)
    disclosure_month: str = Field(pattern=r"^\d{4}(0[1-9]|1[0-2])$")
    review_at: AwareDatetime
    end_at: AwareDatetime

    @model_validator(mode="after")
    def ordered(self):
        if self.end_at <= self.review_at:
            raise ValueError("검토 종료는 시작보다 늦어야 합니다.")
        return self

    def record(self):
        data = self.model_dump(mode="json")
        for key in ("review_at","end_at"):
            data[key] = getattr(self,key).astimezone(KST).isoformat(timespec="microseconds")
        return data


class Plan(Review):
    id: str
    created_at: AwareDatetime


class Saved(BaseModel):
    plan: Plan
    overlaps: list[Plan]


class Reply(BaseModel):
    run_id: str
    answer: str
    mode: str
    conditions: dict
    accepted: list[dict]
    excluded: list[dict]
    errors: list[dict]
    basis: dict
    companies: list[dict]
    events: list[dict]
    evaluation: dict


class LogSummary(BaseModel):
    session_id: str
    count: int
    last_at: datetime


def create_app(path=None, registry=None, use_model=True, logging=True, limit=2):
    app = FastAPIOffline(title="Finlens · 금융상품 검토 플래너",version="2.0",redoc_url=None)
    store = Store(path or os.environ.get("FINLENS_PLANNER_DB") or HERE/"storage/planner.sqlite3")
    model = make_model() if use_model else None
    locks = [Lock() for _ in range(32)]

    @app.exception_handler(RequestValidationError)
    async def invalid(request, error):
        return JSONResponse({"detail":"입력값을 확인하세요. 검토 종료는 시작보다 늦어야 합니다."},status_code=422)

    @app.post("/api/chat",response_model=Reply)
    def chat(request: Chat):
        sid, rid = str(request.session_id), uuid4().hex
        with locks[request.session_id.int % len(locks)]:
            bus = EventBus([LoggingAgent(store.subscriber(sid,rid))] if logging else [])
            snapshots = {}
            def read(kind):
                if kind not in snapshots:
                    snapshots[kind] = fetch_rows(kind,read_key())
                return snapshots[kind]
            active_tools = make_tools(read) if registry is None else registry
            result = run(request.message,store.recall(sid),active_tools,bus,model,limit)
            if result["conditions"]:
                store.remember(sid, {"conditions":result["conditions"],"answer":result["answer"][:400],
                                     "products":[p["product_name"] for p in result["accepted"]],
                                     "needs_input":any(e.get("intent")=="clarify" for e in bus.events)})
        return {**result,"run_id":rid,"events":bus.events}

    @app.get("/api/plans",response_model=list[Plan])
    def plans():
        return store.plans()

    @app.get("/api/plans/{plan_id}",response_model=Plan)
    def plan(plan_id:str):
        rows = store.plans(plan_id)
        if not rows:
            raise HTTPException(404,"검토 일정이 없습니다.")
        return rows[0]

    @app.post("/api/plans",response_model=Saved,status_code=201)
    def save(data:Review):
        return store.save(data.record())

    @app.put("/api/plans/{plan_id}",response_model=Saved)
    def change(plan_id:str,data:Review):
        try:
            return store.save(data.record(),plan_id)
        except KeyError:
            raise HTTPException(404,"검토 일정이 없습니다.") from None

    @app.delete("/api/plans/{plan_id}",status_code=204)
    def remove(plan_id:str):
        if not store.delete_plan(plan_id):
            raise HTTPException(404,"검토 일정이 없습니다.")

    @app.get("/api/logs",response_model=list[LogSummary])
    def logs():
        return store.logs()

    @app.get("/api/logs/{session_id}",response_model=list[dict])
    def log(session_id:UUID):
        events = store.events(str(session_id))
        if not events:
            raise HTTPException(404,"기록이 없습니다.")
        return events

    @app.delete("/api/logs/{session_id}",status_code=204)
    def clear(session_id:UUID):
        if not store.delete_logs(str(session_id)):
            raise HTTPException(404,"기록이 없습니다.")

    app.mount("/",StaticFiles(directory=HERE/"web",html=True),name="frontend")
    return app
