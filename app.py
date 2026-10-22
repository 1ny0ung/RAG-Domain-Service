"""실행: ./.venv/Scripts/python.exe -m streamlit run app.py"""
from __future__ import annotations

import html
import json
import uuid
from pathlib import Path

import streamlit as st


from comparison_service import (
    ComparisonService, MODE_NAMES, experiment_csv, fingerprint, load_cases,
    persist_review, persist_run, runtime_info,
)
from product_catalog import FINANCIAL_NOTICE
from product_panel import remember_service_selection, render_product_app

st.set_page_config(page_title="Finlens · 금융 AI 비교", page_icon="◈", layout="wide")
CSS_PATH = Path(__file__).resolve().parent / "assets" / "comparison.css"
if CSS_PATH.is_file():
    st.markdown(f"<style>{CSS_PATH.read_text(encoding='utf-8')}</style>", unsafe_allow_html=True)


@st.cache_resource(show_spinner=False)
def get_service(cache_key: tuple) -> ComparisonService:
    return ComparisonService()


def initialize_state():
    defaults = {
        "question_draft": "", "experiments": {}, "active_experiment": None,
        "run_history": [], "reviews": {},
    }
    for key, value in defaults.items():
        if key not in st.session_state:
            st.session_state[key] = value


def choose_question(question):
    st.session_state.question_draft = question


def choose_history():
    key = st.session_state.get("history_choice")
    if key and key in st.session_state.experiments:
        experiment = st.session_state.experiments[key]
        st.session_state.active_experiment = key
        st.session_state.question_draft = experiment["question"]
        filters = experiment.get("filters", {})
        st.session_state.filter_product = next(iter(filters.get("product_ids", [])), None)
        for name, default in {"bank_ids": [], "months": [], "channels": [], "age": None, "gender": None,
                              "employment": None, "bonus_topic": None, "include_unknown": True}.items():
            st.session_state[f"filter_{name}"] = filters.get(name, default)


def pretty_month(month):
    return f"{month[:4]}.{month[4:]}" if isinstance(month, str) and len(month) == 6 else "확인 전"


def duration(value):
    return f"{value / 1000:.2f}" if value is not None else "—"


def count(value):
    return f"{value:,}" if value is not None else "미제공"


def render_sidebar(info):
    with st.sidebar:
        st.markdown('<div class="lab-side-label">EXPERIMENT SETTINGS</div>', unsafe_allow_html=True)
        st.markdown('<div class="lab-side-title">비교 조건</div>', unsafe_allow_html=True)
        st.caption("세 모드는 같은 답변 모델을 사용합니다.")
        for label, value in [
            ("답변 생성", info["chat_model"]),
            ("RAG 임베딩", info["embedding_model"] or "설정 필요"),
            ("상세 근거", f"조건 필터 후 상위 {info['top_k']}개"),
        ]:
            st.markdown(
                f'<div class="lab-side-label">{html.escape(label)}</div>'
                f'<div class="lab-side-value">{html.escape(value)}</div>',
                unsafe_allow_html=True,
            )
        st.markdown('<div class="lab-side-label">CONNECTED DATA</div>', unsafe_allow_html=True)
        st.markdown(
            '<div class="lab-side-value"><span class="lab-side-dot"></span>금융감독원 공시 수집본</div>',
            unsafe_allow_html=True,
        )
        st.caption(f"은행 정기예금 {info['product_count']}개 · 금융회사 {info['bank_count']}곳")
        st.caption(f"검증된 상품 색인 {info.get('index_count') or '확인 전'}개")
        if info["collected_at"]:
            st.caption(f"수집일 {info['collected_at'][:10]}")
        st.markdown(
            '<div class="lab-side-hint">질문은 매번 독립적으로 처리합니다.<br>'
            '이전 대화와 다른 모드의 답변은 전달하지 않습니다.</div>',
            unsafe_allow_html=True,
        )
        if st.session_state.experiments:
            st.divider()
            st.selectbox(
                "이전 비교 불러오기",
                [None] + list(reversed(st.session_state.experiments)),
                format_func=lambda key: "질문 선택" if key is None else
                    st.session_state.experiments[key]["question"][:45],
                key="history_choice", on_change=choose_history,
            )
        with st.expander("측정·저장 안내"):
            st.caption("응답 시간은 연결 준비 이후의 질문 처리 시간입니다. 첫 연결 준비 시간은 따로 기록합니다.")
            st.caption("토큰은 답변 생성 LLM 사용량입니다. 임베딩 토큰은 포함하지 않으며, GMS가 미제공하면 미제공으로 표시합니다.")
            st.caption("실행 결과는 data/evaluations/runs, 수동 검토는 data/evaluations/reviews에 저장됩니다.")
            st.caption("모델·검색 설정이나 데이터가 바뀌면 새 비교로 분리됩니다.")


def render_header(info):
    st.markdown(
        '<div class="lab-nav"><span class="lab-nav-note">FINANCE KNOWLEDGE LAB</span>'
        '<span class="lab-nav-note">RESPONSE COMPARISON · 01</span></div>'
        '<div class="lab-eyebrow">EVIDENCE MAKES A DIFFERENCE</div>'
        '<h1 class="lab-title">금융 AI의 답변을 비교해 보세요.</h1>'
        '<div class="lab-description">같은 질문을 기본 AI·금감원 RAG·공식 문서 RAG에 보내고, 답변과 근거의 차이를 확인합니다.</div>',
        unsafe_allow_html=True,
    )
    month = ", ".join(pretty_month(value) for value in info["months"]) or "확인 전"
    st.markdown(
        '<div class="lab-badges">'
        f'<span class="lab-badge"><strong>{info["product_count"]}</strong>개 상품 수집</span>'
        f'<span class="lab-badge"><strong>{info["bank_count"]}</strong>개 금융회사</span>'
        f'<span class="lab-badge">공시 기준 <strong>{html.escape(month)}</strong></span>'
        '<span class="lab-badge">동일 질문 · 독립 실행</span></div>',
        unsafe_allow_html=True,
    )
    cards = [
        ("mode_a", "A", "", "기본 AI", "외부 금융자료 조회 없이 모델의 지식으로 답변"),
        ("mode_b", "B", "b", "금융감독원 RAG", "조건으로 후보를 좁히고 우대조건 근거를 검색"),
        ("mode_c", "C", "c", "공식 문서 RAG", "공시정보와 공식 상품설명서·특약을 함께 근거로 답변"),
    ]
    for column, (key, letter, modifier, title, description) in zip(st.columns(3, gap="small"), cards):
        with column, st.container(key=key):
            st.markdown(
                f'<div class="lab-mode"><span class="lab-mode-letter {modifier}">{letter}</span>'
                f'<span class="lab-mode-title">{title}</span></div>'
                f'<p class="lab-mode-desc">{description}</p>', unsafe_allow_html=True,
            )


def query_panel(info, cases):
    with st.container(key="question_panel"):
        st.markdown('<div class="lab-section-caption">01 / ASK THE SAME QUESTION</div>', unsafe_allow_html=True)
        st.markdown("**어떤 내용을 비교할까요?**")
        labels = {case["id"]: case for case in cases}

        def use_selected_case():
            selected = st.session_state.get("case_choice")
            if selected in labels:
                choose_question(labels[selected]["question"])

        st.selectbox(
            "저장된 질문 선택", [None] + list(labels),
            format_func=lambda key: "직접 입력하거나 질문을 선택하세요" if key is None else
                f"{labels[key]['id']} · {labels[key]['category']} · {labels[key]['question']}",
            key="case_choice", on_change=use_selected_case,
            label_visibility="collapsed",
        )
        with st.form("question_form"):
            product_labels = dict(info.get("product_options", []))
            selected_product = st.selectbox("상세 확인할 상품 (선택)", [None] + list(product_labels),
                format_func=lambda value: "조건으로 상품 찾기" if value is None else product_labels[value],
                key="filter_product", help="특정 상품을 선택하면 세 모드 모두 같은 상품을 대상으로 비교합니다.")
            question = st.text_area(
                "비교할 질문", key="question_draft", height=105,
                placeholder="예: 첫 거래 고객에게 우대금리를 주는 예금을 찾아줘",
                label_visibility="collapsed",
            )
            with st.expander("상품 조건과 가입자 정보 (선택)"):
                bank_labels = dict(info.get("bank_options", []))
                first, second, third = st.columns(3)
                with first:
                    banks = st.multiselect("은행", list(bank_labels), format_func=lambda key: bank_labels[key], key="filter_bank_ids")
                with second:
                    months = st.multiselect("공시 금리 기간(개월)", info.get("term_options", [1, 3, 6, 9, 12, 24, 36]), key="filter_months")
                with third:
                    channels = st.multiselect("가입방법 (하나 이상 지원)", ["영업점", "인터넷", "스마트폰"], key="filter_channels")
                first, second, third = st.columns(3)
                with first:
                    gender = st.selectbox("성별", [None, "female", "male"],
                        format_func=lambda value: {None: "선택 안 함", "female": "여성", "male": "남성"}[value], key="filter_gender")
                with second:
                    age = st.number_input("만 나이", min_value=0, max_value=120, value=None, step=1,
                                          placeholder="선택 입력", key="filter_age")
                with third:
                    employment = st.selectbox("현재 상태", [None, "salaried", "self_employed", "student", "other"],
                        format_func=lambda value: {None: "선택 안 함", "salaried": "직장인", "self_employed": "개인사업자·자영업자",
                                                  "student": "학생", "other": "무직·기타"}[value], key="filter_employment")
                topic = st.selectbox("추가로 찾을 우대조건", [None, "first_customer", "youth", "salary"],
                    format_func=lambda value: {None: "선택 안 함", "first_customer": "첫 거래·신규고객", "youth": "청년·MZ", "salary": "급여·소득 이체"}[value],
                    key="filter_bonus_topic")
                include_unknown = st.checkbox("추가 확인이 필요한 후보도 표시", value=True, key="filter_include_unknown")
                st.caption("질문과 선택란의 우대항목을 모두 명시한 상품을 찾습니다. 우대금리의 중복 적용과 합산 한도는 별도 확인이 필요합니다.")
                st.caption("가입 제한과 우대조건을 구분합니다. 청년 나이는 상품별 공시 범위를 사용하며, 직장인 선택만으로 급여이체 실적을 충족했다고 판단하지 않습니다.")
                st.caption("기간은 공시된 금리 옵션 기준입니다. 회전예금의 회전주기 등은 별도 확인으로 표시합니다. 질문과 선택 조건이 충돌하면 실행 결과에 안내합니다.")
            filters = {"product_ids": [selected_product] if selected_product else [], "bank_ids": banks, "months": months, "channels": channels, "gender": gender,
                       "age": age, "employment": employment, "bonus_topic": topic, "include_unknown": include_unknown}
            compare, baseline, rag, official = st.columns([2, 1, 1, 1], gap="small")
            ready_a = bool(info["gms_configured"] and info["chat_model"])
            ready_b = bool(ready_a and info["embedding_model"] and info["index_present"])
            with compare:
                run_both = st.form_submit_button(
                    "A/B 한 번에 비교", type="primary", width="stretch",
                    key="run_compare", disabled=not ready_b,
                )
            with baseline:
                run_a = st.form_submit_button(
                    "A만 실행", width="stretch", key="run_baseline", disabled=not ready_a,
                )
            with rag:
                run_b = st.form_submit_button(
                    "B만 실행", width="stretch", key="run_rag", disabled=not ready_b,
                )
            with official:
                run_c = st.form_submit_button("C만 실행", width="stretch", key="run_official", disabled=not ready_b)
            run_all = st.form_submit_button("A/B/C 한 번에 비교", width="stretch", key="run_compare_all", disabled=not ready_b)
        st.caption("버튼을 누를 때만 실행합니다. 선택한 모드의 답변을 각각 새로 생성합니다.")
        if not ready_a:
            st.info(".env의 GMS_KEY와 CHAT_MODEL을 설정하면 실행할 수 있습니다.")
        elif not ready_b:
            st.info("A 모드는 사용할 수 있습니다. B 모드는 임베딩 설정과 상품 색인을 준비하면 활성화됩니다.")
        modes = ["baseline", "fss_rag", "official_rag"] if run_all else ["baseline", "fss_rag"] if run_both else (
            ["baseline"] if run_a else ["fss_rag"] if run_b else ["official_rag"] if run_c else []
        )
        case_id = next((case["id"] for case in cases if case["question"] == question.strip()), None)
        return modes, question.strip(), case_id, filters


def execute(modes, question, case_id, info, filters=None):
    if not question:
        st.warning("비교할 질문을 먼저 입력하세요.")
        return
    code_paths = [Path(__file__).resolve(), Path(__file__).with_name("comparison_service.py")]
    code_stamp = tuple(path.stat().st_mtime_ns for path in code_paths if path.is_file())
    cache_key = (
        info["env_stamp"], info["chat_model"], info["embedding_model"],
        info["data_sha256"], info["index_present"], info.get("pipeline_stamp", ()), code_stamp,
    )
    signature = fingerprint(json.dumps(
        [question, filters or {}, cache_key], ensure_ascii=False, sort_keys=True,
    ))
    if signature not in st.session_state.experiments:
        st.session_state.experiments[signature] = {
            "experiment_id": uuid.uuid4().hex, "question": question,
            "case_id": case_id, "results": {}, "run_ids": [],
            "filters": filters or {},
        }
    experiment = st.session_state.experiments[signature]
    st.session_state.active_experiment = signature
    batch_id = uuid.uuid4().hex
    failures = 0
    with st.status("비교를 준비합니다...", expanded=True) as status:
        service = get_service(cache_key)
        for mode in modes:
            def progress(message, current_mode=mode):
                status.update(label=f"{MODE_NAMES[current_mode]} · {message}")
            record = service.run(
                mode, question, experiment_id=experiment["experiment_id"],
                batch_id=batch_id, case_id=case_id, on_progress=progress,
                filters=filters or {},
            )
            experiment["results"][mode] = record
            experiment["run_ids"].append(record["run_id"])
            st.session_state.run_history.append(record)
            if record["status"] == "error":
                failures += 1
            try:
                persist_run(record)
            except OSError:
                st.warning("실행 결과를 파일에 저장하지 못했습니다. 아래 JSON 다운로드로 결과를 보관할 수 있습니다.")
        status.update(
            label="비교 결과를 확인하세요." if not failures else "일부 요청을 완료하지 못했습니다. 결과 카드에서 확인하세요.",
            state="complete" if not failures else "error", expanded=False,
        )


def render_answer(mode, record):
    is_rag = mode != "baseline"
    title = "공식 문서 RAG" if mode == "official_rag" else "금융감독원 RAG" if is_rag else "기본 AI"
    note = "상품 공시와 공식 문서를 함께 확인한 답변" if mode == "official_rag" else "조건 필터 → 우대조건 검색 → 근거 기반 답변" if is_rag else "외부 금융자료 없이 답변"
    with st.container(key=f"result_{mode}"):
        st.markdown(
            f'<div class="lab-section-caption">{"C / WITH OFFICIAL DOCUMENTS" if mode == "official_rag" else "B / WITH RAG" if is_rag else "A / WITHOUT RAG"}</div>'
            f'<div class="lab-answer-title">{title}</div>'
            f'<div class="lab-answer-note">{note}</div>', unsafe_allow_html=True,
        )
        if record is None:
            st.markdown(
                '<div class="lab-empty"><span class="lab-empty-icon">↗</span>'
                '<p>질문을 입력하고 실행하면<br>이곳에서 답변을 확인할 수 있습니다.</p></div>',
                unsafe_allow_html=True,
            )
            return
        if record["status"] == "error":
            st.error(record["error"]["message"])
            details = record["error"]
            st.caption(f"{details['type']}" + (
                f" · HTTP {details['http_status']}" if details.get("http_status") else ""
            ))
            return
        metrics = record["metrics"]
        source_count = str(len(record["sources"])) if is_rag else "—"
        st.markdown(
            '<div class="lab-metrics">'
            f'<div><div class="lab-metric-label">응답 시간</div><div class="lab-metric-value">{duration(metrics["elapsed_ms"])} <span class="lab-metric-unit">초</span></div></div>'
            f'<div><div class="lab-metric-label">LLM 전체 토큰 (입력+출력)</div><div class="lab-metric-value">{count(metrics["total_tokens"])}</div></div>'
            f'<div><div class="lab-metric-label">인용 근거</div><div class="lab-metric-value">{source_count} <span class="lab-metric-unit">건</span></div></div>'
            '</div>', unsafe_allow_html=True,
        )
        retrieval = record.get("retrieval_info", {})
        if mode == "official_rag":
            for warning in retrieval.get("source_warnings", []):
                st.info(warning)
            st.caption(f"추가 공식 문서 {retrieval.get('official_document_count', 0)}개 확인 · 문서 근거 {retrieval.get('retrieved_document_chunks', 0)}개 검색")
            with st.expander("개발용 처리 상세 · 검색·선별·수집·색인"):
                st.json({"문서 처리": retrieval.get("document_reports", []),
                         "문서 검색 설정": retrieval.get("document_config", {}),
                         "병합 근거 수": retrieval.get("merged_evidence_count", 0),
                         "제거한 중복 수": retrieval.get("deduplicated_chunks", 0)}, expanded=False)
        if is_rag and "candidate_count" in retrieval:
            with st.expander(f"필터 적용 결과 · 후보 {retrieval['candidate_count']}개 / 상세 근거 {retrieval.get('selected_count', 0)}개"):
                st.caption("전체 후보는 명확한 필터를 통과한 상품입니다. 우대조건 적합 여부와 최종 가입 가능 여부는 추가 확인이 필요할 수 있습니다.")
                for warning in retrieval.get("filters", {}).get("warnings", []):
                    st.warning(warning)
                if retrieval.get("filters", {}).get("block_reason"):
                    st.info(retrieval["filters"]["block_reason"])
                rows = [{"은행": row["bank_name"], "상품": row["product_name"], "가입방법": row["join_way"],
                         "공시 조건 검토": "추가 확인 필요" if row["status"] == "needs_confirmation" else "명시 조건 통과",
                         "확인할 내용": " / ".join(row["pending"])} for row in retrieval.get("candidates", [])]
                if rows:
                    st.dataframe(rows, hide_index=True, width="stretch")
                st.caption("해석한 조건과 제외 사유")
                st.json({"조건": retrieval.get("filters", {}), "가입조건으로 제외": retrieval.get("excluded_by_eligibility", [])}, expanded=False)
        if retrieval.get("answer_model_skipped"):
            st.caption("후보가 없어 답변 생성 모델을 호출하지 않았습니다.")
        st.markdown(record["answer"])
        st.caption(f"실행 {record['finished_at'][11:19]} · {record['config']['chat_model']}")
        if record["invalid_citations"]:
            st.warning("답변에 실제 자료와 연결되지 않는 근거 번호가 있습니다. 검토가 필요합니다.")
        if not is_rag:
            st.caption("이 모드는 외부 금융자료를 근거로 사용하지 않았습니다.")
        elif not record["sources"]:
            st.caption("답변에 인용된 근거가 없습니다.")
        else:
            with st.expander(f"답변에 인용된 근거 {len(record['sources'])}건"):
                for source in record["sources"]:
                    metadata = source["metadata"]
                    product = " ".join(str(metadata.get("product_name") or "").split())
                    title = metadata.get("document_title") or f"{metadata.get('bank_name', '')} · {product}"
                    st.markdown(f"**[근거 {source['number']}] {title}**")
                    if metadata.get("source_type") == "official_pdf":
                        st.caption(f"{metadata.get('source_name', '')} · 문서 기준 {metadata.get('document_date', '미확인')} · {metadata.get('page')}쪽")
                    else:
                        st.caption(f"{metadata.get('source_name', '')} · {pretty_month(metadata.get('dcls_month'))} 공시")
                    st.text(source["text"])
                    if metadata.get("source_url"):
                        label = "원문 PDF" if metadata.get("source_type") == "official_pdf" else "원출처(API 주소)"
                        st.markdown(f"[{label}]({metadata['source_url']})")
                    st.caption(f"상품 ID: {metadata.get('product_id', '')}")
        with st.expander("실행 정보"):
            st.caption("시간은 준비와 질문 처리를 분리했습니다. 토큰은 답변 생성 LLM만 집계합니다.")
            st.json({
                "연결 준비(ms)": round(metrics["preparation_ms"], 1),
                "검색 단계(ms)": round(metrics["retrieval_ms"], 1) if metrics["retrieval_ms"] is not None else "해당 없음" if not is_rag else "미측정",
                "답변 생성(ms)": round(metrics["generation_ms"], 1) if metrics["generation_ms"] is not None else None,
                "입력 토큰": metrics["input_tokens"], "출력 토큰": metrics["output_tokens"],
                "요청 모델": record["config"]["chat_model"],
                "응답 모델": record["observed_models"] or "미제공",
                "검색 후보 수": len(record["documents"]),
                "대화 이력 사용": False,
            }, expanded=False)


def review_panel(experiment):
    valid = {
        mode: result for mode, result in experiment["results"].items()
        if result["status"] == "success"
    }
    if not valid:
        return
    with st.container(key="review_panel"):
        st.markdown('<div class="lab-section-caption">03 / REVIEW THE ANSWERS</div>', unsafe_allow_html=True)
        st.markdown("**답변은 어땠나요?**")
        st.caption("정확성은 자동 점수가 아닙니다. 기준 자료와 대조한 뒤 검토 결과를 남겨 주세요.")
        with st.form(f"review_form_{experiment['experiment_id']}"):
            entries = {}
            for column, mode in zip(st.columns(len(valid)), valid):
                record = valid[mode]
                run_id = record["run_id"]
                previous = st.session_state.reviews.get(run_id, {})
                with column:
                    st.markdown(f"**{MODE_NAMES[mode]}**")
                    fields = {}
                    for field, label, options in [
                        ("facts", "사실·조건의 정확성", ["미평가", "정확", "부분정확", "오류"]),
                        ("sources", "인용 근거의 적절성", ["미평가", "내용을 뒷받침함", "불충분·불일치", "해당없음"]),
                        ("uncertainty", "정보 부족 시 처리", ["미평가", "적절", "부적절", "해당없음"]),
                    ]:
                        default = "해당없음" if field == "sources" and mode == "baseline" else previous.get(field, "미평가")
                        fields[field] = st.selectbox(
                            label, options, index=options.index(default),
                            key=f"{run_id}_{field}",
                            disabled=field == "sources" and mode == "baseline",
                        )
                    fields["notes"] = st.text_area(
                        "검토 메모", value=previous.get("notes", ""), height=80,
                        key=f"{run_id}_notes", placeholder="어떤 조건을 맞혔거나 놓쳤는지 적어 주세요.",
                    )
                    entries[run_id] = fields
            submitted = st.form_submit_button("검토 결과 저장", key="save_review")
        if submitted:
            saved = True
            for run_id, fields in entries.items():
                st.session_state.reviews[run_id] = fields
                try:
                    persist_review(run_id, fields)
                except OSError:
                    saved = False
            if saved:
                st.success("검토 결과를 저장했습니다.")
            else:
                st.warning("화면에는 보관했지만 파일 저장에 실패했습니다. JSON 다운로드를 이용하세요.")


def downloads(experiment):
    records = [
        record for record in st.session_state.run_history
        if record["run_id"] in experiment["run_ids"]
    ]
    if not records:
        return
    bundle = {
        "schema_version": 1, "experiment_id": experiment["experiment_id"],
        "question": experiment["question"], "filters": experiment.get("filters", {}), "runs": records,
        "reviews": {
            record["run_id"]: st.session_state.reviews[record["run_id"]]
            for record in records if record["run_id"] in st.session_state.reviews
        },
    }
    json_col, csv_col, note_col = st.columns([1, 1, 2])
    with json_col:
        st.download_button(
            "비교 결과 JSON", json.dumps(bundle, ensure_ascii=False, indent=2),
            file_name=f"comparison_{experiment['experiment_id'][:8]}.json",
            mime="application/json", on_click="ignore", width="stretch",
            key="download_json",
        )
    with csv_col:
        st.download_button(
            "측정·검토 CSV", experiment_csv(records, st.session_state.reviews).encode("utf-8-sig"),
            file_name=f"comparison_{experiment['experiment_id'][:8]}.csv",
            mime="text/csv", on_click="ignore", width="stretch",
            key="download_csv",
        )
    with note_col:
        st.caption("JSON에는 답변과 검색 후보 본문이 함께 들어 있습니다. CSV에는 측정값과 검토 결과가 담깁니다.")


def main():
    initialize_state()
    info = runtime_info()
    with st.sidebar:
        st.markdown(
            '<div class="lab-brand"><span class="lab-brand-symbol">F</span>'
            '<span>finlens<span style="font-weight:400;color:#9aa6b8"> / lab</span></span></div>',
            unsafe_allow_html=True,
        )
        view = st.radio("화면 선택", ["상품 서비스", "A/B/C 비교"], key="app_view", on_change=remember_service_selection)
    if view == "상품 서비스":
        render_product_app(info)
        return
    cases, case_warning = load_cases()
    render_sidebar(info)
    render_header(info)
    if info["data_error"]:
        st.info(info["data_error"])
    if case_warning:
        st.info(case_warning)
    modes, question, case_id, filters = query_panel(info, cases)
    if modes:
        execute(modes, question, case_id, info, filters)
    st.markdown("")
    st.markdown('<div class="lab-section-caption">02 / COMPARE THE RESPONSES</div>', unsafe_allow_html=True)
    experiment = st.session_state.experiments.get(st.session_state.active_experiment)
    if experiment:
        st.markdown(
            f'<div class="lab-result-question">{html.escape(experiment["question"])}</div>',
            unsafe_allow_html=True,
        )
        if question != experiment["question"] or filters != experiment.get("filters", {}):
            st.caption("아래는 마지막으로 실행한 질문·조건의 결과입니다. 입력한 조건은 실행 버튼을 누르면 새 비교로 저장됩니다.")
    results = experiment["results"] if experiment else {}
    for column, mode in zip(st.columns(2, gap="medium"), ("baseline", "fss_rag")):
        with column:
            render_answer(mode, results.get(mode))
    if "official_rag" in results:
        st.markdown("")
        render_answer("official_rag", results["official_rag"])
    if experiment:
        st.markdown("")
        review_panel(experiment)
        st.markdown("")
        downloads(experiment)
    st.markdown(
        f'<div class="lab-footer">{html.escape(FINANCIAL_NOTICE)}<br>'
        'FINLENS LAB · 기본 AI / 공시정보 RAG / 공식 문서 확장 비교</div>',
        unsafe_allow_html=True,
    )


if __name__ == "__main__":
    main()

