"""은행·저축은행 정기예금을 모든 페이지에서 수집한다. import만으로 API를 호출하지 않는다."""
import argparse
import json
import os
import time
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from uuid import uuid4

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent
ENDPOINT = "https://finlife.fss.or.kr/finlifeapi/depositProductsSearch.json"
GROUPS = {"020000": "은행", "030300": "저축은행"}
BASELINE_PATH = ROOT_DIR / "data/bank_deposits_page1.json"
OUTPUT_PATH = ROOT_DIR / "data/deposits_all.json"


class CollectionError(ValueError):
    """인증키나 요청 URL을 포함하지 않는 사용자 안내용 오류."""


def atomic_json(path, payload):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + "." + uuid4().hex + ".tmp")
    try:
        temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        temporary.replace(path)
    finally:
        if temporary.exists():
            temporary.unlink()


class FssClient:
    def __init__(self, api_key, *, session=None, interval=0.6, timeout=25):
        if not api_key:
            raise CollectionError(".env의 FSS_API_KEY를 확인하세요.")
        self.key = api_key
        self.session = session or requests.Session()
        self.session.headers["User-Agent"] = "FinlensRAG-SSAFY-Learning/0.1"
        self.interval, self.timeout = interval, timeout
        self.last_call = None

    def fetch(self, group, page):
        for attempt in range(3):
            if self.last_call is not None:
                time.sleep(max(0, self.interval - (time.monotonic() - self.last_call)))
            self.last_call = time.monotonic()
            try:
                response = self.session.get(ENDPOINT, params={"auth": self.key, "topFinGrpNo": group, "pageNo": page}, timeout=self.timeout)
            except requests.RequestException:
                if attempt == 2:
                    raise CollectionError(f"{GROUPS[group]} {page}페이지 연결에 실패했습니다. 기존 수집본은 유지됩니다.") from None
                time.sleep(2 ** attempt)
                continue
            if response.status_code in {429, 500, 502, 503, 504}:
                wait = response.headers.get("Retry-After", "")
                if wait and (not wait.isdigit() or int(wait) > 30):
                    raise CollectionError("금감원 API가 긴 대기 시간을 요청했습니다. 잠시 후 다시 실행하세요.")
                if attempt == 2:
                    raise CollectionError(f"금감원 API가 응답하지 않습니다. HTTP {response.status_code}")
                time.sleep(int(wait) if wait else 2 ** attempt)
                continue
            if response.status_code != 200:
                raise CollectionError(f"금감원 API 요청이 거절되었습니다. HTTP {response.status_code}")
            try:
                result = response.json()["result"]
            except (ValueError, KeyError, TypeError):
                raise CollectionError("금감원 API의 JSON 응답 형식을 확인할 수 없습니다.") from None
            if result.get("err_cd") != "000":
                raise CollectionError("금감원 API 응답 코드가 정상이 아닙니다. 인증키와 호출 한도를 확인하세요.")
            return result
        raise CollectionError("금감원 API 수집을 완료하지 못했습니다.")


def product_key(row):
    return tuple(str(row[name]) for name in ("fin_co_no", "fin_prdt_cd", "dcls_month"))


def normalize_products(result, group=None):
    """상품코드·금융회사코드·공시월 세 값이 모두 같은 금리 옵션만 연결한다."""
    base_lookup, option_lookup = {}, defaultdict(dict)
    for base in result["baseList"]:
        key = product_key(base)
        if key in base_lookup and base_lookup[key] != base:
            raise CollectionError("동일한 상품·공시월의 기본정보가 서로 다릅니다. 다시 수집하세요.")
        base_lookup[key] = base
    for option in result["optionList"]:
        key = product_key(option)
        if key not in base_lookup:
            raise CollectionError("기본정보가 없는 금리 옵션이 있습니다. 수집 결과를 완전한 것으로 저장하지 않습니다.")
        option_key = (str(option["save_trm"]), option["intr_rate_type"])
        if option_key in option_lookup[key] and option_lookup[key][option_key] != option:
            raise CollectionError("같은 상품·기간·금리 유형의 금리가 서로 다릅니다. 다시 수집하세요.")
        option_lookup[key][option_key] = option
    latest = {}
    for key, base in base_lookup.items():
        identity = key[:2]
        if identity not in latest or key[2] > latest[identity][2]:
            latest[identity] = key
    products = []
    for key in latest.values():
        base = base_lookup[key]
        product = {"product_id": f"deposit:{key[0]}:{key[1]}", "product_type": "deposit",
                   "base_info": base, "rate_options": list(option_lookup[key].values())}
        if group:
            product.update(financial_group=group, financial_group_name=GROUPS[group])
        products.append(product)
    return products


def build_product_document(product):
    base = product["base_info"]
    lines = [f"금융회사: {base['kor_co_nm']}", f"상품명: {base['fin_prdt_nm']}", "상품유형: 정기예금",
             f"공시월: {base['dcls_month']}", f"가입방법: {base.get('join_way') or '미공시'}",
             f"가입대상: {base.get('join_member') or '미공시'}", f"우대조건: {base.get('spcl_cnd') or '미공시'}",
             f"기타 유의사항: {base.get('etc_note') or '미공시'}", f"만기 후 이자율: {base.get('mtrt_int') or '미공시'}",
             "기간별 공시금리:"]
    for option in product["rate_options"]:
        base_rate = "미공시" if option.get("intr_rate") is None else f"{option['intr_rate']}%"
        max_rate = "미공시" if option.get("intr_rate2") is None else f"{option['intr_rate2']}%"
        lines.append(f"- {option['save_trm']}개월 / {option['intr_rate_type_nm']} / 기본금리 {base_rate} / 최고금리 {max_rate}")
    return "\n".join(lines)


def collect_group(client, group, run_dir, progress=print):
    bases, options, pages = [], [], []
    first = client.fetch(group, 1)
    try:
        expected = int(first["total_count"])
        max_page = int(first["max_page_no"])
    except (KeyError, TypeError, ValueError):
        raise CollectionError("API의 전체 상품 수와 페이지 수를 확인할 수 없습니다.") from None
    if expected < 0 or not 1 <= max_page <= 100:
        raise CollectionError("API의 페이지 범위가 올바르지 않습니다.")
    for page in range(1, max_page + 1):
        result = first if page == 1 else client.fetch(group, page)
        if int(result["total_count"]) != expected or int(result["max_page_no"]) != max_page:
            raise CollectionError("수집 도중 공시 목록의 크기가 변경됐습니다. 처음부터 다시 실행하세요.")
        if result.get("now_page") is not None and int(result["now_page"]) != page:
            raise CollectionError("요청한 페이지와 응답 페이지가 다릅니다.")
        base_rows, option_rows = result["baseList"], result["optionList"]
        atomic_json(Path(run_dir) / "raw" / group / f"page_{page}.json", result)
        bases.extend(base_rows)
        options.extend(option_rows)
        pages.append({"page": page, "product_rows": len(base_rows), "option_rows": len(option_rows)})
        progress(f"{GROUPS[group]} {page}/{max_page}페이지: 상품 {len(base_rows)}개, 금리 옵션 {len(option_rows)}개")
    unique_rows = len({product_key(base) for base in bases})
    if len(bases) != expected or unique_rows != expected:
        raise CollectionError(f"{GROUPS[group]} 공시 건수({expected})와 수집한 고유 상품·공시월 수({unique_rows})가 다릅니다.")
    products = normalize_products({"baseList": bases, "optionList": options}, group)
    summary = {"code": group, "name": GROUPS[group], "api_total_count": expected, "pages": pages,
               "product_count": len(products), "company_count": len({p['base_info']['fin_co_no'] for p in products}),
               "option_count": sum(len(p["rate_options"]) for p in products),
               "older_month_rows_discarded": unique_rows - len(products)}
    return products, summary


def collect_all(client, *, output_path=OUTPUT_PATH, runs_dir=None, baseline_path=BASELINE_PATH, progress=print):
    output_path, baseline_path = Path(output_path), Path(baseline_path)
    if output_path.resolve() == baseline_path.resolve():
        raise CollectionError("기존 39개 평가 수집본에는 덮어쓸 수 없습니다. 다른 출력 경로를 사용하세요.")
    run_id = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S") + "_" + uuid4().hex[:8]
    run_dir = Path(runs_dir or ROOT_DIR / "data/fss_collections") / run_id
    started_at = datetime.now().astimezone().isoformat(timespec="seconds")
    products, groups = [], []
    try:
        for group in GROUPS:
            group_products, summary = collect_group(client, group, run_dir, progress)
            products.extend(group_products)
            groups.append(summary)
        ids = [p["product_id"] for p in products]
        if len(set(ids)) != len(ids):
            raise CollectionError("은행·저축은행을 합친 결과에 중복 상품 ID가 있습니다.")
        for product in products:
            product["search_text"] = build_product_document(product)
        baseline = json.loads(baseline_path.read_text(encoding="utf-8")) if baseline_path.exists() else {"products": []}
        previous = {p["product_id"]: p for p in baseline["products"]}
        current = {p["product_id"]: p for p in products}
        comparison = {"previous_product_count": len(previous), "new_product_count": len(products),
            "retained_product_ids": sorted(set(previous) & set(current)),
            "added_product_ids": sorted(set(current) - set(previous)),
            "missing_previous_product_ids": sorted(set(previous) - set(current)),
            "updated_previous_product_ids": sorted(pid for pid in set(previous) & set(current)
                if previous[pid]["base_info"] != current[pid]["base_info"] or previous[pid]["rate_options"] != current[pid]["rate_options"])}
        payload = {"schema_version": 2, "source_name": "금융감독원 금융상품한눈에", "source_type": "fss_api",
            "source_url": ENDPOINT, "started_at": started_at,
            "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
            "status": "complete", "groups": groups, "total_count": len(products),
            "company_count": len({p["base_info"]["fin_co_no"] for p in products}),
            "option_count": sum(len(p["rate_options"]) for p in products),
            "disclosure_month_counts": dict(Counter(p["base_info"]["dcls_month"] for p in products)),
            "missing_option_product_ids": [p["product_id"] for p in products if not p["rate_options"]],
            "baseline_comparison": comparison, "products": products}
        atomic_json(run_dir / "products.json", payload)
        atomic_json(run_dir / "summary.json", {k: v for k, v in payload.items() if k != "products"})
        atomic_json(output_path, payload)
        return payload
    except Exception:
        atomic_json(run_dir / "summary.json", {"status": "failed", "started_at": started_at,
                                              "completed_groups": groups, "latest_output_updated": False})
        raise


def main():
    parser = argparse.ArgumentParser(description="은행·저축은행 정기예금을 모든 페이지에서 수집하고 별도 파일에 저장합니다.")
    parser.add_argument("--output", type=Path, default=OUTPUT_PATH)
    args = parser.parse_args()
    load_dotenv(ROOT_DIR / ".env")
    try:
        payload = collect_all(FssClient(os.getenv("FSS_API_KEY", "").strip()), output_path=args.output)
    except CollectionError as error:
        raise SystemExit(str(error)) from None
    except Exception as error:
        raise SystemExit(f"수집 또는 저장을 완료하지 못했습니다: {type(error).__name__}. 기존 수집본을 확인하세요.") from None
    print(f"전체 수집 완료: 금융회사 {payload['company_count']}곳, 상품 {payload['total_count']}개, 금리 옵션 {payload['option_count']}개")
    print(f"상품 ID 중복: 0개 / 금리 옵션 없는 상품: {len(payload['missing_option_product_ids'])}개")
    print(f"저장 위치: {args.output}")
    print("기존 39개 수집본과 벡터 DB는 보존했습니다. 새 파일을 앱과 연결하는 색인은 별도 단계입니다.")


if __name__ == "__main__":
    main()
