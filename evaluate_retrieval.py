"""현재 RAG 검색만 평가한다. GPT 답변 생성이나 검색 코드 수정은 하지 않는다."""
from __future__ import annotations

import argparse
import csv
import hashlib
import io
import json
import re
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

K_VALUES = (3, 5, 10)


def sha256(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def select_gold(products: list[dict], rule: dict) -> list[str]:
    """모델의 검색 결과를 보지 않고 전체 수집본의 필드/검수한 ID로 정답을 결정한다."""
    op = rule["op"]
    known_ids = {product["product_id"] for product in products}
    if op == "product_ids":
        ids = rule["ids"]
        if len(set(ids)) != len(ids) or not set(ids) <= known_ids:
            raise ValueError("정답 상품 ID가 중복되었거나 수집본에 없습니다.")
        return list(ids)

    def matches(product):
        base = product["base_info"]
        if op == "join_way_contains":
            return rule["value"] in (base.get("join_way") or "")
        if op == "bank_id":
            return base["fin_co_no"] == rule["value"]
        if op not in {"rate_option", "equal_rates"}:
            raise ValueError("지원하지 않는 정답 규칙입니다.")
        for option in product["rate_options"]:
            if (str(option["save_trm"]) != rule["months"]
                    or option["intr_rate_type"] != rule["rate_type"]
                    or option.get("intr_rate") is None):
                continue
            if op == "rate_option":
                return True
            if option.get("intr_rate2") is not None and (
                Decimal(str(option["intr_rate"])) == Decimal(str(option["intr_rate2"]))
            ):
                return True
        return False

    return [product["product_id"] for product in products if matches(product)]


def score_ranking(gold_ids: list[str], ranked_ids: list[str], k: int) -> dict:
    if k <= 0:
        raise ValueError("k는 양수여야 합니다.")
    gold = set(gold_ids)
    # 한 상품이 여러 번 등장해도 정답 수가 늘지 않는다.
    retrieved = list(dict.fromkeys(ranked_ids))[:k]
    hits = [product_id for product_id in retrieved if product_id in gold]
    if not gold:
        precision = recall = ceiling = None
    else:
        precision = len(hits) / k
        recall = len(hits) / len(gold)
        ceiling = min(k, len(gold)) / len(gold)
    return {
        "k": k, "gold_count": len(gold), "returned_count": len(retrieved),
        "hit_count": len(hits), "precision": precision, "recall": recall,
        "recall_ceiling": ceiling,
        "retrieved_ids": retrieved, "hit_ids": hits,
        "missed_ids": sorted(gold - set(retrieved)),
    }


def load_benchmark(project: Path, cases_path: Path) -> tuple[dict, dict, dict]:
    cases = json.loads(cases_path.read_text(encoding="utf-8"))
    raw = (project / "data" / "bank_deposits_page1.json").read_bytes()
    if sha256(raw) != cases["snapshot_sha256"]:
        raise ValueError("평가 기준 수집본이 바뀌었습니다. 정답을 검수하고 새 평가셋 버전을 만드세요.")
    payload = json.loads(raw.decode("utf-8"))
    products = payload["products"]
    lookup = {product["product_id"]: product for product in products}
    if len(lookup) != len(products):
        raise ValueError("수집본에 중복 상품 ID가 있습니다.")
    seen = set()
    for case in cases["cases"]:
        if case["id"] in seen:
            raise ValueError("중복 평가 문항 ID입니다.")
        seen.add(case["id"])
        case["gold_ids"] = select_gold(products, case["gold_rule"])
        if case["status"] == "scored" and not case["gold_ids"]:
            raise ValueError("채점 문항의 정답이 비었습니다.")
        for product_id, quote in case.get("evidence_quotes", {}).items():
            if quote not in lookup[product_id]["base_info"]["spcl_cnd"]:
                raise ValueError("정답 검수 문구가 수집본과 다릅니다.")
    return cases, payload, lookup


def normalized_question(text: str) -> str:
    return re.sub(r"[\s.!?。]+", "", text)


def score_case(case: dict, ranking: list[dict], **extra) -> dict:
    return {
        "case_id": case["id"], "question": case["question"],
        "category": case["category"], "label_status": case["status"],
        "label_note": case["label_note"], "gold_ids": case["gold_ids"],
        "answerable_from_snapshot": case.get("answerable_from_snapshot"),
        "status": "success", "ranking": ranking,
        "metrics": [score_ranking(case["gold_ids"], [r["product_id"] for r in ranking], k)
                    for k in K_VALUES], **extra,
    }


def evaluate_saved(project: Path, cases: dict) -> tuple[list[dict], list[dict]]:
    index = {}
    for case in cases["cases"]:
        for question in [case["question"]] + case.get("aliases", []):
            index[normalized_question(question)] = case
    rows, skipped = [], []
    for path in sorted((project / "data" / "evaluations" / "runs").glob("*.json")):
        run = json.loads(path.read_text(encoding="utf-8"))
        case = index.get(normalized_question(run.get("question", "")))
        if run.get("mode") != "fss_rag" or run.get("status") != "success" or not case:
            continue
        if run.get("config", {}).get("requested_filters"):
            skipped.append({"run_id": run["run_id"], "reason": "평가 문항에 없는 추가 조건"})
            continue
        if run.get("config", {}).get("data_sha256") != cases["snapshot_sha256"]:
            skipped.append({"run_id": run["run_id"], "reason": "다른 수집본"})
            continue
        ranking = [{"rank": i, "product_id": doc["metadata"]["product_id"]}
                   for i, doc in enumerate(run["documents"], start=1)]
        row = score_case(case, ranking, saved_run_id=run["run_id"])
        # 당시 실제로 저장된 검색 개수까지만 평가한다. 상위 3건으로 @5/@10을 추정하지 않는다.
        top_k = run.get("config", {}).get("top_k", len(ranking))
        row["metrics"] = [metric for metric in row["metrics"] if metric["k"] <= top_k]
        rows.append(row)
    return rows, skipped


def verify_index(saved: dict, lookup: dict):
    ids = saved["ids"]
    if len(ids) != len(lookup) or set(ids) != set(lookup):
        raise ValueError("벡터 DB의 상품 집합이 평가 수집본과 다릅니다. 자동 재색인은 하지 않습니다.")
    for product_id, text in zip(ids, saved["documents"]):
        if text != lookup[product_id]["search_text"].strip():
            raise ValueError("벡터 DB 본문이 현재 수집본과 다릅니다.")


def evaluate_live(project: Path, cases: dict, lookup: dict, strategy="semantic") -> tuple[list[dict], dict]:
    sys.path.insert(0, str(project))
    from index_products import get_vector_store
    from rag_pipeline import TOP_K
    import os
    store = get_vector_store(db_path=project / "storage" / "chroma")
    verify_index(store.get(include=["documents"]), lookup)
    from product_search import ProductSearch, SEARCH_VERSION
    filtered = ProductSearch(store, project / "data" / "bank_deposits_page1.json") if strategy == "filtered" else None
    rows = []
    for case in cases["cases"]:
        print(f"[{case['id']}] {case['question']}", flush=True)
        started = time.perf_counter()
        try:
            # 현재 TOP_K=3 방식과 같은 유사도 순위다. 질문 임베딩은 문항당 1회만 요청한다.
            # 39개 전체 순위에서 @3/@5/@10을 잘라 비교하므로 k별 시간을 비교하지 않는다.
            search_info = None
            if filtered is not None:
                result = filtered.search(case["question"], k=None)
                ranking = [{key: row[key] for key in ["rank", "product_id", "distance"]} for row in result.info["candidates"]]
                search_info = result.info
            else:
                pairs = store.similarity_search_with_score(case["question"], k=len(lookup))
                ranking = [{"rank": rank, "product_id": doc.metadata["product_id"],
                            "distance": float(distance)}
                           for rank, (doc, distance) in enumerate(pairs, start=1)]
            ranked_ids = [row["product_id"] for row in ranking]
            if (len(set(ranked_ids)) != len(ranked_ids) or not set(ranked_ids) <= set(lookup)
                    or (filtered is None and set(ranked_ids) != set(lookup))):
                raise ValueError("검색 순위에 누락 또는 중복 상품이 있습니다.")
            rows.append(score_case(case, ranking, elapsed_ms=(time.perf_counter() - started) * 1000,
                                   search_info=search_info))
        except Exception as error:
            rows.append({"case_id": case["id"], "question": case["question"],
                         "category": case["category"], "label_status": case["status"],
                         "status": "error", "error_type": type(error).__name__,
                         "http_status": getattr(error, "status_code", None)})
            print(f"  실패: {type(error).__name__}", flush=True)
    return rows, {"embedding_model": os.getenv("EMBEDDING_MODEL", ""), "current_pipeline_top_k": TOP_K,
                  "strategy": strategy, "version": SEARCH_VERSION if filtered else "semantic-v1"}


def compare_reports(before: dict, after: dict) -> list[dict]:
    if (before["snapshot_sha256"] != after["snapshot_sha256"]
            or before["cases_sha256"] != after["cases_sha256"]):
        raise ValueError("같은 수집본과 같은 평가 질문으로 실행한 결과만 비교할 수 있습니다.")
    changes = []
    for current in after["summary"]:
        previous = next((row for row in before["summary"]
                         if row["group"] == current["group"] and row["k"] == current["k"]), None)
        if previous is None or previous["case_count"] != current["case_count"]:
            raise ValueError("비교할 평가 문항 수가 다릅니다.")
        changes.append({"group": current["group"], "k": current["k"], "case_count": current["case_count"],
                        **{f"{name}_{suffix}": value for name in ["precision", "recall"]
                           for suffix, value in [("before", previous[name]), ("after", current[name]),
                                                  ("change_pp", (current[name] - previous[name]) * 100)]}})
    return changes


def summarize(rows: list[dict]) -> list[dict]:
    summary = []
    scored = [row for row in rows if row["status"] == "success" and row["label_status"] == "scored"]
    for group in ["all"] + sorted({row["category"] for row in scored}):
        selected = scored if group == "all" else [r for r in scored if r["category"] == group]
        for k in K_VALUES:
            metrics = [metric for row in selected for metric in row["metrics"] if metric["k"] == k]
            if metrics:
                summary.append({"group": group, "k": k, "case_count": len(metrics),
                                **{name: statistics.mean(m[name] for m in metrics)
                                   for name in ["precision", "recall", "recall_ceiling"]}})
    return summary


def percent(value):
    return "해당 없음" if value is None else f"{value * 100:.1f}%"


def render_markdown(report: dict, lookup: dict) -> str:
    lines = ["# 정기예금 검색 평가", "", f"- 평가셋: {report['dataset_id']}",
             f"- 실행: {report['created_at']} / {report['mode']}",
             f"- 수집본 SHA-256: `{report['snapshot_sha256']}`", "",
             "검색만 채점한 공개 개발용 진단입니다. GPT 답변의 정확도나 최종 서비스 성능 점수가 아닙니다.",
             f"검색 방식: {report.get('retriever', {}).get('strategy', report['mode'])}. 상세 근거 상한은 3개로 유지하고 @3/@5/@10을 비교합니다.",
             "첫 고객 문항은 해석 범위가 모호한 잠정 정답이며 전체 평균에서 제외했습니다. 정답 없는 문항도 평균에서 제외했습니다.",
             "정답이 k개보다 많으면 Recall@k는 구조적으로 100%에 도달하지 못하므로 상한도 함께 표시합니다.",
             "상품 하나를 지정한 질문의 Precision@k는 관련 상품 1개와 다른 상품 k-1개를 가져오면 1/k입니다. 분류별 수치를 함께 보세요.", "",
             "## 문항별 결과", "", "| 문항 | 분류 / 라벨 | k | 정답 수 | 적중 수 | Precision | Recall | Recall 상한 |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    for row in report["results"]:
        if row["status"] != "success":
            lines.append(f"| {row['case_id']} | 요청 실패 | — | — | — | — | — | — |")
            continue
        for metric in row["metrics"]:
            lines.append(f"| {row['case_id']} | {row['category']} / {row['label_status']} | {metric['k']} | "
                         f"{metric['gold_count']} | {metric['hit_count']} | {percent(metric['precision'])} | "
                         f"{percent(metric['recall'])} | {percent(metric['recall_ceiling'])} |")
    lines += ["", "## 분류별 평균", "", "| 분류 | k | 문항 수 | 평균 Precision | 평균 Recall | 평균 Recall 상한 |",
              "|---|---:|---:|---:|---:|---:|"]
    for row in report["summary"]:
        lines.append(f"| {row['group']} | {row['k']} | {row['case_count']} | {percent(row['precision'])} | "
                     f"{percent(row['recall'])} | {percent(row['recall_ceiling'])} |")
    if report.get("comparison"):
        lines += ["", "## 개선 전후 비교", "", "동일한 수집본과 동일한 평가셋 SHA-256을 확인했습니다. 문항 평균이며 최종 답변 정확도가 아닙니다.",
                  "필터 후보가 k개보다 적어도 기존과 동일하게 Precision@k의 분모는 k입니다. 반환된 후보 중 정답 비율과 구분하세요.",
                  "", "| 분류 | k | 문항 수 | 이전 Precision | 적용 후 Precision | 이전 Recall | 적용 후 Recall |", "|---|---:|---:|---:|---:|---:|---:|"]
        for change in report["comparison"]:
            lines.append(f"| {change['group']} | {change['k']} | {change['case_count']} | {percent(change['precision_before'])} | "
                         f"{percent(change['precision_after'])} | {percent(change['recall_before'])} | {percent(change['recall_after'])} |")
    lines += ["", "## 정답과 검색 순위 검수", ""]
    for row in report["results"]:
        if row["status"] != "success":
            continue
        lines += [f"### {row['case_id']} · {row['question']}", "", row["label_note"], ""]
        ranks = {r["product_id"]: r["rank"] for r in row["ranking"]}
        for product_id in row["gold_ids"]:
            base = lookup[product_id]["base_info"]
            name = " ".join(base["fin_prdt_nm"].split())
            lines.append(f"- {base['kor_co_nm']} / {name}: {ranks.get(product_id, '저장된 검색 범위 밖')}위 / `{product_id}`")
        if not row["gold_ids"]:
            lines.append("- 정답 없음. 반환된 유사 상품이 관련 근거라는 뜻은 아닙니다.")
        lines.append("")
    return "\n".join(lines)


def save_report(report: dict, lookup: dict, output: Path) -> list[Path]:
    output.mkdir(parents=True, exist_ok=True)
    paths = [output / "report.json", output / "metrics.csv", output / "report.md"]
    paths[0].write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    stream = io.StringIO(newline="")
    fields = ["case_id", "category", "label_status", "k", "gold_count", "returned_count", "hit_count",
              "precision", "recall", "recall_ceiling"]
    writer = csv.DictWriter(stream, fieldnames=fields)
    writer.writeheader()
    for row in report["results"]:
        for metric in row.get("metrics", []):
            writer.writerow({key: (row[key] if key in row else metric[key]) for key in fields})
    paths[1].write_text(stream.getvalue(), encoding="utf-8-sig")
    paths[2].write_text(render_markdown(report, lookup), encoding="utf-8")
    return paths


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=["plan", "saved", "live"], default="plan")
    parser.add_argument("--project-dir", type=Path, default=Path(__file__).resolve().parent)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--output", type=Path)
    parser.add_argument("--retriever", choices=["semantic", "filtered"], default="semantic")
    parser.add_argument("--compare-to", type=Path)
    args = parser.parse_args()
    project = args.project_dir.resolve()
    cases_path = args.cases or project / "evaluation" / "retrieval_cases.json"
    cases, payload, lookup = load_benchmark(project, cases_path)
    created_at = datetime.now(timezone(timedelta(hours=9)))
    report = {"schema_version": 1, "created_at": created_at.isoformat(timespec="seconds"),
              "dataset_id": cases["dataset_id"], "mode": args.mode,
              "snapshot_sha256": cases["snapshot_sha256"], "source_collected_at": payload["collected_at"],
              "cases_sha256": sha256(cases_path.read_bytes()), "product_count": len(lookup),
              "answer_generation_evaluated": False, "scoring_unit": "unique_product_id",
              "results": [], "summary": []}
    if args.mode == "plan":
        report["gold_cases"] = cases["cases"]
        for case in cases["cases"]:
            print(f"{case['id']} [{case['status']}] 정답 {len(case['gold_ids'])}개 / {case['question']}")
    elif args.mode == "saved":
        report["results"], report["skipped"] = evaluate_saved(project, cases)
    else:
        report["results"], report["retriever"] = evaluate_live(project, cases, lookup, args.retriever)
    report["summary"] = summarize(report["results"])
    report["error_count"] = sum(row["status"] != "success" for row in report["results"])
    if args.compare_to:
        before = json.loads(args.compare_to.read_text(encoding="utf-8"))
        if report["error_count"] or before.get("error_count"):
            raise ValueError("요청 실패가 있는 결과는 전후 평균으로 비교하지 않습니다.")
        report["comparison"] = compare_reports(before, report)
        report["baseline_report"] = str(args.compare_to.resolve())
    output = args.output or project / "data" / "evaluations" / "retrieval" / (
        created_at.strftime("%Y%m%d_%H%M%S_%f") + "_" + args.mode)
    for path in save_report(report, lookup, output):
        print(path)
    if report["error_count"]:
        raise SystemExit(2)


if __name__ == "__main__":
    main()
