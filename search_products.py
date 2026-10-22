from openai import APIError

from index_products import DB_PATH, get_vector_store


TOP_K = 3


def main():
    if not DB_PATH.is_dir():
        raise SystemExit("벡터 DB가 없습니다. index_products.py를 먼저 실행하세요.")

    vector_store = get_vector_store()

    if not vector_store.get(limit=1)["ids"]:
        raise SystemExit("벡터 DB에 저장된 상품 문서가 없습니다.")

    print("상품 검색을 시작합니다. 끝내려면 '종료'를 입력하세요.")

    while True:
        question = input("\n찾고 싶은 상품: ").strip()

        if question == "종료":
            break

        if not question:
            continue

        try:
            documents = vector_store.similarity_search(
                query=question,
                k=TOP_K,
            )
        except APIError as error:
            status = getattr(error, "status_code", None)
            print(
                f"검색 요청 실패: {type(error).__name__}, "
                f"HTTP 상태: {status}"
            )
            continue

        print(f"\n검색 결과: {len(documents)}건")

        for rank, document in enumerate(documents, start=1):
            metadata = document.metadata
            product_name = " ".join(metadata["product_name"].split())

            print(
                f"\n[{rank}] {metadata['bank_name']} | "
                f"{product_name}"
            )
            print("상품 ID:", metadata["product_id"])
            print("공시월:", metadata["dcls_month"])
            print("출처:", metadata["source_name"])
            print("[검색된 본문]")
            print(document.page_content)


if __name__ == "__main__":
    main()