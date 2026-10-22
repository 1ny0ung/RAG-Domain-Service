"""문서 검색어 생성과 후보 선별을 앱에서 실행하는 화면."""
import json

import streamlit as st

from comparison_service import safe_source_url
from document_workflow import load_document_catalog, persist_document_workflow, run_document_workflow


def product_label(product):
    base = product["base_info"]
    return f"{base['kor_co_nm']} · {' '.join(base['fin_prdt_nm'].split())}"


def render_document_panel(info):
    products, packets, warnings = load_document_catalog()
    for warning in warnings:
        st.info(warning)
    if not products:
        return
    lookup = {product["product_id"]: product for product in products}
    product_ids = sorted(lookup, key=lambda pid: (pid not in packets, product_label(lookup[pid])))
    if st.session_state.get("document_product") not in lookup:
        st.session_state.document_product = product_ids[0]

    def example_question(pid):
        return packets.get(pid, {}).get("example_question") or f"{product_label(lookup[pid])}의 가입조건은 어떻게 돼?"

    def change_product():
        st.session_state.document_question = example_question(st.session_state.document_product)
        st.session_state.document_result = None

    if "document_question" not in st.session_state:
        st.session_state.document_question = example_question(st.session_state.document_product)

    with st.container(key="document_panel"):
        st.markdown('<div class="lab-section-caption">C / DOCUMENT PREPARATION</div>', unsafe_allow_html=True)
        st.markdown("**상품의 공식 문서 근거를 준비해 보세요.**")
        st.caption("검색어 생성 → 저장된 후보 준비 → 후보 선별. 현재 단계는 문서 수집 대상을 정하는 과정입니다.")
        pid = st.selectbox("문서 근거를 확인할 상품", product_ids,
            format_func=lambda value: product_label(lookup[value]) + (" · 후보 준비됨" if value in packets else ""),
            key="document_product", on_change=change_product)
        packet = packets.get(pid)
        if packet:
            st.info(f"이 상품의 저장된 검색 후보 {len(packet['candidates'])}개를 사용합니다. "
                    "이 화면은 초기 단계 검증용입니다. 실서비스는 official_rag.py의 검색·선별·수집 흐름을 사용합니다.")
            with st.expander(f"검토할 검색 후보 {len(packet['candidates'])}개"):
                for candidate in packet["candidates"]:
                    st.write(f"{candidate['candidate_id']} · {candidate['title']}")
                    st.caption(candidate.get("snippet", ""))
        else:
            st.info("이 상품은 검색어 생성까지 실행할 수 있습니다. 선별할 문서 후보는 아직 준비되지 않았습니다.")
        with st.form("document_workflow_form"):
            question = st.text_area("선택 상품에서 확인할 내용", key="document_question", height=100)
            clicked = st.form_submit_button("검색어 생성·후보 선별", key="run_documents", type="primary",
                                           disabled=not bool(info["gms_configured"] and info["chat_model"]))
        st.caption("버튼을 누를 때만 모델을 호출합니다. 화면 새로고침이나 결과 다운로드는 다시 호출하지 않습니다.")
        if not info["gms_configured"]:
            st.info(".env에 GMS_KEY를 설정하면 실행할 수 있습니다.")
        if clicked:
            if not question.strip():
                st.warning("확인할 내용을 입력하세요.")
            else:
                with st.status("문서 검색 준비를 시작합니다...", expanded=True) as status:
                    record = run_document_workflow(lookup[pid], question, packet,
                        on_progress=lambda message: status.update(label=message))
                    st.session_state.document_result = record
                    try:
                        persist_document_workflow(record)
                    except OSError:
                        st.warning("실행 기록을 저장하지 못했습니다. 결과 JSON을 다운로드할 수 있습니다.")
                    label = {"success": "검색어 생성과 후보 선별을 완료했습니다.",
                             "awaiting_candidates": "검색어를 생성했습니다. 문서 후보 준비가 필요합니다.",
                             "error": "문서 검색 준비 중 확인할 사항이 있습니다."}[record["status"]]
                    status.update(label=label, state="error" if record["status"] == "error" else "complete", expanded=False)

        record = st.session_state.get("document_result")
        if not record:
            return
        st.divider()
        st.markdown(f"**{record['bank_name']} · {record['product_name']}**")
        st.write(record["question"])
        if record["question"] != question.strip():
            st.caption("아래는 마지막으로 실행한 질문의 결과입니다. 변경한 질문은 실행 버튼을 누르면 반영됩니다.")
        if record.get("error"):
            st.error(record["error"]["message"])
        plan = record.get("query_plan")
        if plan:
            st.markdown("**1. 생성된 문서 검색어**")
            for item in plan["queries"]:
                label = "상품 자체 자료" if item["purpose"] == "product" else "질문 관련 자료"
                st.write(f"• {label}: {item['query']}")
        selection = record.get("selection")
        if selection:
            st.markdown(f"**2. 후보 선별 결과 · {selection['candidate_count']}개 중 {selection['selected_count']}개 선택**")
            st.caption("저장된 후보의 제목과 설명으로 선별했습니다. 원문 본문 확인과 색인은 아직 수행하지 않았습니다.")
            for decision in selection["decisions"]:
                with st.expander(f"{'선택' if decision['selected'] else '제외'} · {decision['title']}", expanded=decision["selected"]):
                    if decision["required_product_document"]:
                        st.caption("선택 상품 자체의 공식 자료 · 필수 수집 대상")
                    st.write(decision["reason"])
                    if decision["selected"] and not decision["llm_selected"]:
                        st.caption("선택 상품 자체의 자료는 필수 포함 규칙을 우선 적용했습니다.")
                    url = safe_source_url(decision["url"])
                    if url:
                        st.link_button("원출처 보기", url)
            st.info("다음 단계: 선택한 원문 수집 → 본문 청킹·별도 색인 → 기존 상품 근거와 병합해 답변")
        elif record["status"] == "awaiting_candidates":
            st.info("생성된 검색어는 저장했습니다. 이 상품의 검색 후보가 준비되면 같은 화면에서 선별할 수 있습니다.")
        metrics = record["metrics"]
        st.caption(f"검색 준비 처리 시간 {metrics['elapsed_ms'] / 1000:.2f}초 · 본문 수집 전 · 추가 문서 색인 전")
        st.download_button("문서 검색 준비 결과 JSON", json.dumps(record, ensure_ascii=False, indent=2),
            file_name=f"document_workflow_{record['run_id'][:8]}.json", mime="application/json",
            on_click="ignore", key="download_document_workflow")
