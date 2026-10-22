import os
import re
from typing import TypedDict

from langchain_core.documents import Document
from langchain_openai import ChatOpenAI
from langgraph.graph import END, START, StateGraph
from openai import APIError
from product_search import ProductSearch

from index_products import (
    DATA_PATH,
    DB_PATH,
    GMS_BASE_URL,
    get_vector_store,
)


TOP_K = 3

SYSTEM_PROMPT = """
너는 금융상품 공시자료를 설명하는 도우미다.
다음 규칙에 따라 한국어로 답한다.

1. 제공된 근거 자료에 있는 내용만 사용한다.
2. 검색된 상품 모두가 질문의 조건을 충족한다고 가정하지 않는다.
   조건에 해당하는 내용이 근거에 명시된 상품만 해당한다고 설명한다.
3. 서로 다른 상품의 정보를 섞지 않는다.
4. 자료에서 확인한 사실 뒤에 [근거 1]처럼 근거 번호를 붙인다.
   여러 근거를 쓰면 [근거 1] [근거 3]처럼 각각 표시한다.
5. 우대금리를 임의로 합산하거나 사용자의 최종 적용금리를 확정하지 않는다.
6. 만기 후 이자율을 중도해지 이자율로 설명하지 않는다.
7. 질문에 답할 근거가 없거나 적용 조건이 불명확하면
   '제공된 공시자료에서 확인되지 않습니다'라고 설명한다.
8. 가입 제한과 우대금리 조건을 구분한다. 청년의 나이 범위는 상품에 명시된 기준을 사용한다.
   직장인이라는 사실만으로 급여이체 실적 조건을 충족했다고 판단하지 않는다.
9. '공시 조건 검토'에서 추가 확인이 필요하다고 한 내용은 확정하지 않는다.
   검색된 상세 근거는 전체 후보의 일부일 수 있으므로 모든 상품을 나열했다고 단정하지 않는다.
10. bonus_topics에 우대항목이 여러 개 있으면 같은 상품에 각 항목이 모두 명시되었는지 설명한다.
    우대항목이 모두 있다는 사실만으로 동시 적용 가능 여부나 합산 금리를 확정하지 않는다.
"""


class RAGState(TypedDict):
    question: str
    documents: list[Document]
    answer: str
    filters: dict
    retrieval_info: dict


def build_rag_graph(strategy="filtered"):
    if strategy not in {"filtered", "semantic"}:
        raise ValueError("지원하지 않는 검색 방식입니다.")
    vector_store = get_vector_store()

    if not vector_store.get(limit=1)["ids"]:
        raise SystemExit("색인된 상품 문서가 없습니다.")
    searcher = ProductSearch(vector_store, DATA_PATH) if strategy == "filtered" else None

    # get_vector_store()에서 .env를 읽은 뒤 모델을 생성한다.
    model = ChatOpenAI(
        model=os.getenv("CHAT_MODEL", "gpt-5.4-nano").strip(),
        api_key=os.environ["GMS_KEY"],
        base_url=GMS_BASE_URL,
        timeout=40,
        max_retries=2,
    )

    def retrieve(state: RAGState):
        print("관련 상품 문서를 검색합니다...")

        if searcher is not None:
            result = searcher.search(state["question"], state.get("filters"), k=TOP_K)
            return {"documents": result.documents, "retrieval_info": result.info}
        documents = vector_store.similarity_search(query=state["question"], k=TOP_K)
        return {"documents": documents, "retrieval_info": {"version": "semantic-v1"}}

    def generate(state: RAGState):
        documents = state["documents"]

        if not documents:
            info = state.get("retrieval_info", {})
            reason = (info.get("filters", {}).get("block_reason") or info.get("empty_reason")
                      or "선택한 조건에 맞는 공시 상품을 찾지 못했습니다.")
            return {"answer": reason}

        context = "\n\n".join(
            f"[근거 {number}]\n"
            f"상품 ID: {doc.metadata['product_id']}\n"
            f"자료 종류: {doc.metadata['source_type']}\n"
            f"{doc.page_content}"
            for number, doc in enumerate(documents, start=1)
        )

        print("검색한 근거로 답변을 생성합니다...")

        response = model.invoke([
            ("system", SYSTEM_PROMPT),
            (
                "human",
                f"[질문]\n{state['question']}\n\n"
                f"[입력 조건 및 검토]\n{state.get('retrieval_info', {}).get('filters', {})}\n"
                f"전체 필터 후보 수: {state.get('retrieval_info', {}).get('candidate_count', '미제공')}. "
                f"아래는 상세 설명할 {len(documents)}개 근거입니다. 나머지 후보는 화면의 필터 결과 표에서 확인합니다.\n\n"
                f"[근거 자료]\n{context}",
            ),
        ])

        return {"answer": response.content}

    builder = StateGraph(RAGState)
    builder.add_node("retrieve", retrieve)
    builder.add_node("generate", generate)

    builder.add_edge(START, "retrieve")
    builder.add_edge("retrieve", "generate")
    builder.add_edge("generate", END)

    return builder.compile()


def show_used_sources(answer, documents):
    groups = re.findall(r"\[근거\s*([\d,\s]+)\]", answer)

    numbers = {
        int(number)
        for group in groups
        for number in group.split(",")
        if number.strip().isdigit()
    }

    used_sources = [
        (number, doc)
        for number, doc in enumerate(documents, start=1)
        if number in numbers
    ]

    if not used_sources:
        print("\n답변에 인용된 근거가 없습니다.")
        return

    print("\n[답변에 인용된 근거]")

    for number, doc in used_sources:
        metadata = doc.metadata
        name = " ".join(metadata["product_name"].split())

        print(f"[근거 {number}] {metadata['bank_name']} | {name}")
        print(
            f"출처: {metadata['source_name']} | "
            f"공시월: {metadata['dcls_month']}"
        )
        print("원출처:", metadata["source_url"])
        print("수집본:", DATA_PATH.name)
        print("상품 ID:", metadata["product_id"])


def main():
    if not DB_PATH.is_dir():
        raise SystemExit("벡터 DB가 없습니다. 먼저 색인을 실행하세요.")

    graph = build_rag_graph()
    print("근거 기반 질의응답을 시작합니다. 끝내려면 '종료'를 입력하세요.")

    while True:
        question = input("\n질문: ").strip()

        if question == "종료":
            break

        if not question:
            continue

        try:
            result = graph.invoke({
                "question": question,
                "documents": [],
                "answer": "",
            })
        except APIError as error:
            status = getattr(error, "status_code", None)
            print(f"요청 실패: {type(error).__name__}, HTTP 상태: {status}")
            continue

        print("\n[답변]")
        print(result["answer"])
        show_used_sources(result["answer"], result["documents"])


if __name__ == "__main__":
    main()
