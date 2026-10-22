"""은행별 탐색·조건 검색·상품 비교에서 같은 상품별 상담으로 연결하는 화면."""
from pathlib import Path

import streamlit as st

from comparison_service import friendly_error, serialize_document
from index_products import DATA_PATH, ROOT_DIR
from product_catalog import FINANCIAL_NOTICE, ProductCatalog, clean, product_history, rate_text
from product_service import ProductService


@st.cache_resource(show_spinner=False)
def get_catalog(stamp):
    return ProductCatalog()


@st.cache_resource(show_spinner=False)
def get_product_service(cache_key):
    return ProductService()


def initialize():
    for key, value in {"service_bank": None, "browse_product": None, "active_product": None,
                       "product_threads": {}, "service_search_result": None, "service_compare_ids": [],
                       "service_compare_notice": ""}.items():
        if key not in st.session_state:
            st.session_state[key] = st.session_state.get("service_selection", {}).get(key, value)


def remember_service_selection():
    """다른 화면으로 이동할 때 삭제되는 위젯 값은 별도의 세션 상태에 보관한다."""
    saved = st.session_state.setdefault("service_selection", {})
    for key in ("service_bank", "browse_product", "service_compare_ids"):
        if key in st.session_state:
            value = st.session_state[key]
            saved[key] = list(value) if isinstance(value, list) else value


def bank_changed(catalog):
    pid = st.session_state.active_product
    bank = st.session_state.service_bank
    if pid and bank and catalog.product(pid)["base_info"]["fin_co_no"] != bank:
        st.session_state.active_product = None
    st.session_state.browse_product = st.session_state.active_product
    st.session_state.service_search_result = None


def activate_product(pid, catalog):
    catalog.product(pid)
    bank = st.session_state.service_bank
    actual_bank = catalog.product(pid)["base_info"]["fin_co_no"]
    if bank and bank != actual_bank:
        st.session_state.service_bank = actual_bank
        st.session_state.service_search_result = None
    st.session_state.active_product = pid
    st.session_state.browse_product = pid
    st.session_state.product_threads.setdefault(pid, [])


def browse_changed(catalog):
    pid = st.session_state.browse_product
    if pid:
        activate_product(pid, catalog)
    else:
        st.session_state.active_product = None


def add_comparison(pid):
    selected = list(st.session_state.service_compare_ids)
    st.session_state.service_compare_notice = ""
    if pid in selected:
        return
    if len(selected) >= 3:
        st.session_state.service_compare_notice = "비교할 상품은 최대 3개입니다. 상품 비교 탭에서 하나를 해제하세요."
        return
    st.session_state.service_compare_ids = selected + [pid]


def render_sources(sources, label="답변의 근거"):
    if not sources:
        st.caption("답변에 인용된 근거가 없습니다.")
        return
    with st.expander(f"{label} · {len(sources)}건"):
        for source in sources:
            metadata = source["metadata"]
            title = metadata.get("document_title") or clean(metadata.get("bank_name")) + " · " + clean(metadata.get("product_name"))
            st.markdown(f"**[근거 {source['number']}] {title}**")
            if metadata.get("source_type") == "official_pdf":
                st.caption(f"공식 PDF · {metadata.get('document_date')} 기준 · {metadata.get('page')}쪽")
            else:
                st.caption(f"금감원 공시 · {metadata.get('dcls_month')} · 수집 {str(metadata.get('collected_at', ''))[:10]}")
            if metadata.get("source_url"):
                st.markdown(f"[원출처 확인]({metadata['source_url']})")
            st.text(source["text"])


def render_browse(catalog):
    products = catalog.bank_products(st.session_state.service_bank)
    ids = [p["product_id"] for p in products]
    st.caption(f"선택한 범위에서 수집된 정기예금 {len(ids)}개입니다. 해당 은행의 모든 판매 상품을 의미하지 않습니다.")
    st.selectbox("질문할 예금 상품", [None] + ids,
                 format_func=lambda pid: "상품을 선택하세요" if pid is None else catalog.label(pid),
                 key="browse_product", on_change=browse_changed, args=(catalog,))
    rows = []
    for product in products:
        base = product["base_info"]
        options = product["rate_options"]
        twelve = [o for o in options if int(o["save_trm"]) == 12]
        rows.append({"은행": base["kor_co_nm"], "상품": clean(base["fin_prdt_nm"]),
                     "공시 기간(개월)": ", ".join(str(t) for t in sorted({int(o["save_trm"]) for o in options})),
                     "12개월 기본금리": " / ".join(rate_text(o.get("intr_rate")) + " " + o["intr_rate_type_nm"] for o in twelve) or "미공시",
                     "가입방법": clean(base.get("join_way"))})
    st.dataframe(rows, hide_index=True, width="stretch")


def render_search(catalog, runner):
    with st.form("service_search_form"):
        question = st.text_input("찾고 싶은 조건", key="service_search_query", placeholder="예: 12개월, 스마트폰 가입, 첫 거래 우대가 있는 예금")
        first, second = st.columns(2)
        months = first.multiselect("공시 금리 기간(개월)", catalog.terms, key="service_search_months")
        channels = second.multiselect("가입방법", ["영업점", "인터넷", "스마트폰"], key="service_search_channels")
        with st.expander("가입자 정보와 추가 우대조건 (선택)"):
            first, second, third = st.columns(3)
            age = first.number_input("만 나이", 0, 120, value=None, step=1, key="service_age")
            gender = second.selectbox("성별", [None, "female", "male"],
                format_func=lambda x: {None: "선택 안 함", "female": "여성", "male": "남성"}[x], key="service_gender")
            employment = third.selectbox("현재 상태", [None, "salaried", "self_employed", "student", "other"],
                format_func=lambda x: {None: "선택 안 함", "salaried": "직장인", "self_employed": "개인사업자·자영업자", "student": "학생", "other": "무직·기타"}[x], key="service_employment")
            topic = st.selectbox("추가로 찾을 우대조건", [None, "first_customer", "youth", "salary"],
                format_func=lambda x: {None: "선택 안 함", "first_customer": "첫 거래·신규고객", "youth": "청년·MZ", "salary": "급여·소득 이체"}[x], key="service_bonus")
            unknown = st.checkbox("추가 확인이 필요한 후보도 표시", value=True, key="service_unknown")
            st.caption("청년 우대의 나이는 상품별 공시 기준입니다. 직장인 선택만으로 급여이체 실적을 충족했다고 판단하지 않습니다.")
        submitted = st.form_submit_button("조건에 맞는 상품 찾기", key="service_search_submit", type="primary")
    if submitted:
        if not question.strip():
            st.warning("찾고 싶은 상품 조건을 입력하세요.")
            return
        bank = st.session_state.service_bank
        filters = {"bank_ids": [bank] if bank else [], "months": months, "channels": channels, "age": age,
                   "gender": gender, "employment": employment, "bonus_topic": topic, "include_unknown": unknown}
        try:
            with st.spinner("공시 조건과 우대항목을 확인합니다..."):
                result = runner().search(question, filters)
            st.session_state.service_search_result = {"question": question, "info": result.info, "error": None}
        except (Exception, SystemExit) as error:
            st.session_state.service_search_result = {"question": question, "info": {}, "error": friendly_error(error)}
    result = st.session_state.service_search_result
    if not result:
        return
    if result["error"]:
        st.error(result["error"]["message"])
        return
    info = result["info"]
    st.markdown(f"**검색한 조건: {result['question']}**")
    for warning in info.get("filters", {}).get("warnings", []):
        st.info(warning)
    candidates = info.get("candidates", [])
    if not candidates:
        st.info(info.get("empty_reason") or info.get("filters", {}).get("block_reason") or "현재 수집본에서 조건에 맞는 상품을 찾지 못했습니다.")
        return
    st.caption(f"조건 검토 후보 {len(candidates)}개 · 가입 가능 여부와 우대 적용은 별도 확인이 필요합니다.")
    page_count = (len(candidates) + 4) // 5
    page = st.selectbox("검색 결과 페이지", list(range(1, page_count + 1)), key="service_results_page")
    for candidate in candidates[(page - 1) * 5:page * 5]:
        pid = candidate["product_id"]
        with st.container(border=True):
            st.markdown(f"**{catalog.label(pid)}**")
            st.caption("가입방법: " + candidate["join_way"])
            for pending in candidate.get("pending", []):
                st.caption("확인 필요: " + pending)
            st.caption("근거: 금융감독원 공시의 가입대상·가입방법·금리 옵션·우대조건")
            first, second = st.columns(2)
            first.button("이 상품에 질문하기", key=f"candidate_chat_{pid}", on_click=activate_product, args=(pid, catalog), width="stretch")
            second.button("비교에 추가", key=f"candidate_compare_{pid}", on_click=add_comparison, args=(pid,), width="stretch")
    if st.session_state.active_product:
        st.markdown("[선택 상품 상담으로 이동](#product-chat)")


def render_comparison(catalog):
    st.caption("은행이 다른 상품도 2~3개 선택할 수 있습니다. 같은 공시 금리 기간으로 비교합니다.")
    ids = st.multiselect("비교할 상품", list(catalog.by_id), format_func=catalog.label,
                         max_selections=3, key="service_compare_ids")
    months = st.selectbox("비교할 공시 금리 기간(개월)", catalog.terms,
                          index=catalog.terms.index(12) if 12 in catalog.terms else 0, key="service_compare_months")
    if len(ids) < 2:
        st.info("상품을 2개 이상 선택하면 비교표와 공시 근거가 표시됩니다.")
        return
    result = catalog.comparison(ids, months)
    st.dataframe(result["rows"], hide_index=True, width="stretch")
    st.caption("기본금리와 최고금리를 구분합니다. 최고금리는 개인의 확정 적용금리가 아닙니다. 단리·복리 유형이 다르면 숫자만으로 유불리를 판단할 수 없습니다. 기간은 공시 금리 옵션 기준이며 회전주기 등은 별도 확인합니다.")
    for number, pid in enumerate(ids, 1):
        base = catalog.product(pid)["base_info"]
        with st.container(border=True):
            st.markdown(f"**{catalog.label(pid)} [근거 {number}]**")
            st.markdown("**가입대상**")
            st.text(base.get("join_member") or "미공시")
            st.markdown("**우대조건**")
            st.text(base.get("spcl_cnd") or "미공시")
            st.markdown("**기타 유의사항**")
            st.text(base.get("etc_note") or "미공시")
            st.button("이 상품에 질문하기", key=f"comparison_chat_{pid}", on_click=activate_product, args=(pid, catalog))
    sources = [{"number": n, **serialize_document(doc)} for n, doc in enumerate(result["documents"], 1)]
    render_sources(sources, "상품 비교의 공시 근거")


def render_chat(catalog, runner, ready):
    st.markdown('<div id="product-chat"></div>', unsafe_allow_html=True)
    pid = st.session_state.active_product
    if not pid:
        st.info("은행별 목록이나 검색 결과에서 상품을 선택하면 이곳에서 질문을 이어갈 수 있습니다.")
        return
    product = catalog.product(pid)
    base = product["base_info"]
    st.markdown("### 선택 상품 상담")
    st.markdown(f"**{catalog.label(pid)}**")
    st.caption(f"공시월 {base['dcls_month']} · 가입방법 {clean(base.get('join_way'))}")
    st.button("이 상품을 비교에 추가", key="active_add_comparison", on_click=add_comparison, args=(pid,))
    with st.expander("선택 상품의 공시 상세정보"):
        st.text(product["search_text"])
    st.caption("대화는 현재 브라우저 세션 동안 상품별로 보관합니다. 최근 6개 메시지를 질문의 문맥에 사용하며, 다른 상품의 대화는 전달하지 않습니다.")
    thread = st.session_state.product_threads.setdefault(pid, [])

    def show_message(message):
        with st.chat_message(message["role"]):
            if message.get("error"):
                st.error(message["content"])
                return
            st.markdown(message["content"])
            record = message.get("record")
            if record:
                for warning in record.get("retrieval_info", {}).get("source_warnings", []):
                    st.info(warning)
                if record.get("invalid_citations"):
                    st.warning("자료와 연결되지 않는 근거 번호가 있습니다. 원문 확인이 필요합니다.")
                render_sources(record.get("sources", []))
                elapsed = record.get("metrics", {}).get("elapsed_ms")
                if elapsed is not None:
                    st.caption(f"응답 {elapsed / 1000:.2f}초 · 답변마다 해당 상품의 근거를 다시 확인합니다.")
    for message in thread:
        show_message(message)
    question = st.chat_input("선택한 상품에 대해 질문하세요", key=f"product_chat_{pid}", disabled=not ready, max_chars=3000)
    if question:
        history = product_history(st.session_state.product_threads, pid)
        user_message = {"role": "user", "content": question, "product_id": pid}
        thread.append(user_message)
        show_message(user_message)
        with st.status("선택 상품의 근거를 확인합니다...", expanded=False) as status:
            try:
                record = runner().answer(pid, question, history=history,
                    on_progress=lambda text: status.update(label=text))
            except (Exception, SystemExit) as error:
                record = {"status": "error", "error": friendly_error(error), "sources": [], "metrics": {}}
            failed = record["status"] == "error"
            status.update(label="답변을 확인하세요." if not failed else "답변을 완료하지 못했습니다.", state="error" if failed else "complete")
        message = {"role": "assistant", "product_id": pid,
                   "content": record["error"]["message"] if failed else record["answer"],
                   "error": failed, "record": record}
        thread.append(message)
        show_message(message)


def render_product_app(info):
    initialize()
    with st.sidebar:
        st.caption("CONNECTED DATA")
        st.markdown(f"**수집 상품 {info['product_count']}개 · 금융회사 {info['bank_count']}곳**")
        if info.get("index_count") is not None:
            st.caption(f"검증된 상품 색인 {info['index_count']}개 · 은행·저축은행 정기예금")
        if info.get("index_error"):
            st.warning(info["index_error"])
        st.caption("현재 수집본 기준입니다. 다른 은행이나 모든 판매 상품을 포함하지 않을 수 있습니다.")
        st.caption("상품을 바꾸어도 같은 세션의 대화 기록은 유지됩니다.")
    with st.container(key="product_service"):
        st.markdown('<div class="lab-eyebrow">FINLENS · PRODUCT EXPLORER</div><h1 class="service-title">내 조건에서 살펴볼 예금을 찾아보세요.</h1>', unsafe_allow_html=True)
        st.caption("은행별 상품을 둘러보거나 조건으로 찾은 뒤, 공시정보와 공식 문서를 근거로 질문할 수 있습니다.")
        st.info(FINANCIAL_NOTICE)
        try:
            catalog = get_catalog(DATA_PATH.stat().st_mtime_ns)
        except (OSError, ValueError, KeyError):
            st.error("상품 수집본을 읽을 수 없습니다. FSSapi.py의 저장 결과를 확인하세요.")
            return
        ready = bool(info.get("gms_configured") and info.get("chat_model") and info.get("embedding_model") and info.get("index_present"))
        if not ready:
            st.warning("상품 목록과 비교표는 사용할 수 있습니다. 조건 검색·상담은 GMS 키, 모델 설정과 상품 색인을 준비하면 사용할 수 있습니다.")
        own_stamp = tuple((ROOT_DIR / name).stat().st_mtime_ns for name in ("product_service.py", "product_catalog.py", "product_panel.py"))
        cache_key = (info.get("env_stamp"), info.get("data_sha256"), info.get("pipeline_stamp"), own_stamp)
        runner = lambda: get_product_service(cache_key)
        st.selectbox("은행", [None] + list(catalog.banks),
            format_func=lambda bank: "전체 은행" if bank is None else catalog.banks[bank],
            key="service_bank", on_change=bank_changed, args=(catalog,))
        st.caption("은행 선택은 상품 목록과 조건 검색에 적용됩니다. 상품 비교에서는 여러 은행을 함께 선택할 수 있습니다.")
        if st.session_state.service_compare_notice:
            st.info(st.session_state.service_compare_notice)
        browse, search, compare = st.tabs(["은행별 상품", "조건으로 찾기", "상품 비교"])
        with browse:
            render_browse(catalog)
        with search:
            render_search(catalog, runner)
        with compare:
            render_comparison(catalog)
        st.divider()
        render_chat(catalog, runner, ready)
