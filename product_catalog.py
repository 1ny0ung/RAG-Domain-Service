"""금감원 수집본으로 은행별 목록, 상품 상세와 같은 기간의 비교표를 만든다."""
import json
from pathlib import Path

from langchain_core.documents import Document

from index_products import DATA_PATH

FINANCIAL_NOTICE = (
    "이 서비스는 금융상품 정보 확인과 학습을 위한 도구이며, 금융 전문가의 조언을 대신하지 않습니다. "
    "개인의 가입 가능 여부와 적용금리를 보장하지 않습니다. 실제 가입 전 해당 금융회사의 최신 상품설명서와 약관을 확인하세요."
)


def clean(value):
    return " ".join(str(value or "").split())


def rate_text(value):
    return "미공시" if value is None else f"{value:g}%"


class ProductCatalog:
    def __init__(self, path=DATA_PATH):
        self.payload = json.loads(Path(path).read_text(encoding="utf-8"))
        self.products = self.payload["products"]
        self.by_id = {row["product_id"]: row for row in self.products}
        if len(self.by_id) != len(self.products):
            raise ValueError("수집본에 중복 상품 ID가 있습니다.")
        self.banks = dict(sorted({(p["base_info"]["fin_co_no"], p["base_info"]["kor_co_nm"])
                                  for p in self.products}, key=lambda pair: pair[1]))
        self.terms = sorted({int(o["save_trm"]) for p in self.products for o in p["rate_options"]})

    def product(self, product_id):
        if product_id not in self.by_id:
            raise ValueError("수집본에서 선택한 상품을 찾을 수 없습니다.")
        return self.by_id[product_id]

    def bank_products(self, bank_id=None):
        if bank_id is not None and bank_id not in self.banks:
            raise ValueError("수집본에서 선택한 은행을 찾을 수 없습니다.")
        return sorted((p for p in self.products if bank_id is None or p["base_info"]["fin_co_no"] == bank_id),
                      key=lambda p: self.label(p["product_id"]))

    def label(self, product_id):
        base = self.product(product_id)["base_info"]
        return clean(base["kor_co_nm"]) + " · " + clean(base["fin_prdt_nm"])

    def document(self, product_id):
        product = self.product(product_id)
        base = product["base_info"]
        return Document(page_content=product["search_text"], metadata={
            "product_id": product_id, "product_type": product["product_type"],
            "bank_name": base["kor_co_nm"], "product_name": clean(base["fin_prdt_nm"]),
            "dcls_month": base["dcls_month"],
            **{key: self.payload[key] for key in ("source_type", "source_name", "source_url", "collected_at")},
        })

    def comparison(self, product_ids, months):
        if len(product_ids) != len(set(product_ids)) or not 2 <= len(product_ids) <= 3:
            raise ValueError("서로 다른 상품 2~3개를 선택하세요.")
        if isinstance(months, bool) or not isinstance(months, int) or months not in self.terms:
            raise ValueError("공시 금리 기간을 선택하세요.")
        rows, documents = [], []
        for number, product_id in enumerate(product_ids, 1):
            product = self.product(product_id)
            base = product["base_info"]
            options = [o for o in product["rate_options"] if int(o["save_trm"]) == months]
            documents.append(self.document(product_id))
            for option in options or [None]:
                rows.append({"은행": base["kor_co_nm"], "상품": clean(base["fin_prdt_nm"]),
                    "공시 금리 기간": f"{months}개월", "금리 유형": option["intr_rate_type_nm"] if option else "해당 기간 미공시",
                    "기본금리": rate_text(option.get("intr_rate")) if option else "미공시",
                    "최고금리": rate_text(option.get("intr_rate2")) if option else "미공시",
                    "가입방법": clean(base.get("join_way")), "공시월": base["dcls_month"], "근거": f"[근거 {number}]"})
        return {"rows": rows, "documents": documents, "product_ids": list(product_ids), "months": months}


def product_history(threads, product_id):
    """상품 ID가 같은 메시지만 꺼낸다. 오류 응답은 다음 모델 입력에 넣지 않는다."""
    return [{"role": m["role"], "content": m["content"], "product_id": product_id}
            for m in threads.get(product_id, [])
            if m.get("product_id") == product_id and m.get("role") in {"user", "assistant"}
            and not m.get("error")][-6:]
