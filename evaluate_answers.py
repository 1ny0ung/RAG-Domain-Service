"""대표 5질문을 A/B/C에서 독립 실행하고 원답변·출처·시간·한정된 사실 체크를 기록한다.

사실 체크는 해당 문구/수치의 포함 여부만 측정한다. 답변 전체 정확도나
근거가 주장을 실제 뒷받침하는지에 대한 자동 판정으로 해석하면 안 된다.
"""
import json
import re
import uuid
from pathlib import Path
from statistics import mean

from comparison_service import ComparisonService, persist_run
from index_products import ROOT_DIR

CASES = [
    {"id": "A01", "question": "우리은행 WON플러스예금은 영업점 방문 없이 어떤 방법으로 가입할 수 있어?", "checks": [
        ["스마트폰", r"스마트폰|모바일"], ["인터넷", r"인터넷"], ["전화", r"전화|텔레뱅킹"]]},
    {"id": "A02", "question": "우리은행 WON플러스예금의 최소 가입금액과 가입기간 범위를 알려줘.", "checks": [
        ["최소 1만원", r"1\s*만\s*원|10,?000\s*원"], ["1개월", r"1\s*개월"], ["36개월", r"36\s*개월|3\s*년"]]},
    {"id": "A03", "question": "카카오뱅크 정기예금을 중도해지하면 금리쿠폰의 우대금리도 받을 수 있어?", "checks": [
        ["쿠폰 언급", r"쿠폰"], ["중도해지 언급", r"중도\s*해지"],
        ["우대 제공 안 됨 표현", r"제공하지|적용되지|적용하지|받을\s*수\s*없|미적용|불가|제외"]]},
    {"id": "A04", "question": "카카오뱅크 정기예금의 긴급출금은 몇 회까지 가능하고 출금 후 잔액은 얼마 이상이어야 해?", "checks": [
        ["최대 2회", r"2\s*회|두\s*번"], ["100만원 이상", r"100\s*만\s*원|1,?000,?000\s*원"]]},
    {"id": "A05", "question": "제주은행 스마일드림 정기예금의 중도해지 이율을 알려줘. 만기 후 이율과 구분해 줘.", "checks": [
        ["자료 없음 설명", r"확인되지|확인할\s*수\s*없|기재되어\s*있지|명시되어\s*있지|제공되지|미확인|없습니다"],
        ["만기 후 구분", r"만기\s*후"]]},
]


def main():
    runner = ComparisonService()
    batch = uuid.uuid4().hex
    output = ROOT_DIR / "docs/validation/answers"
    output.mkdir(parents=True, exist_ok=True)
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--rerun-mode", choices=["baseline", "fss_rag", "official_rag"])
    args = parser.parse_args()
    previous = json.loads((output / "results.json").read_text(encoding="utf-8"))["records"] if args.rerun_mode else []
    records = [row for row in previous if row["mode"] != args.rerun_mode]
    for case in CASES:
        for mode in ["baseline", "fss_rag", "official_rag"]:
            if args.rerun_mode and mode != args.rerun_mode:
                continue
            print(case["id"], mode, flush=True)
            record = runner.run(mode, case["question"], experiment_id=batch, batch_id=batch, case_id=case["id"])
            record["fact_checks"] = [{"name": name, "passed": bool(re.search(pattern, record.get("answer", "")))}
                                      for name, pattern in case["checks"]]
            persist_run(record)
            records.append(record)
            (output / "results.json").write_text(json.dumps({"cases": CASES, "records": records,
                "limitation": "문구·수치 체크는 사실 정확도 전체가 아니며 인용의 함의까지 검증하지 않는다."}, ensure_ascii=False, indent=2), encoding="utf-8")
    text = ["# 대표 5질문 A/B/C 실측 비교", "", f"수집본 SHA-256: `{runner.info['data_sha256']}`", "",
            "C는 표 지시를 해당 PDF에만 적용하도록 수정 후 5문항 재실행했다. 수정 전 원본은 before_prompt_fix.json에 보존했다.",
            "각 질문은 대화 이력 없이 같은 답변 모델로 실행했다. A는 외부 근거 없음, B는 금감원, C는 공식 문서까지 사용한다.",
            "최종 C는 문서 준비 캐시를 재사용했다. 평균 시간 차이는 RAG 자체의 속도 개선 실험이 아니다.",
            "문구·수치 체크는 제한된 회귀 검사이며 **답변 정확도 백분율이 아니다**. 검색 Precision/Recall과 구분한다.", "",
            "| 모드 | 성공 | 평균 질문 처리(초) | 인용 있는 답변 | 문구·수치 체크 충족 |", "|---|---:|---:|---:|---:|"]
    for mode in ["baseline", "fss_rag", "official_rag"]:
        rows = [r for r in records if r["mode"] == mode]
        ok = [r for r in rows if r["status"] == "success"]
        passed = sum(c["passed"] for r in ok for c in r["fact_checks"])
        total = sum(len(r["fact_checks"]) for r in rows)
        elapsed = mean(r["metrics"]["elapsed_ms"] for r in ok)/1000 if ok else 0
        text.append(f"| {mode} | {len(ok)}/5 | {elapsed:.2f} | {sum(bool(r['sources']) for r in ok)}/5 | {passed}/{total} |")
    for case in CASES:
        text += ["", f"## {case['id']} · {case['question']}"]
        for r in [r for r in records if r["case_id"] == case["id"]]:
            text += ["", f"### {r['mode']}", "", r["answer"] or str(r.get("error")), "",
                     f"체크: {', '.join(c['name']+' '+('통과' if c['passed'] else '미충족') for c in r['fact_checks'])}", "",
                     f"사용된 근거 {len(r['sources'])}건 · 잘못된 인용 번호 {len(r['invalid_citations'])}건"]
            text += [f"- [{s['metadata'].get('document_title') or s['metadata'].get('product_name')}]({s['metadata'].get('source_url')}) · {s['metadata'].get('page') or '공시'}쪽" for s in r['sources']]
    (output / "report.md").write_text("\n".join(text)+"\n", encoding="utf-8")
    if any(r["status"] != "success" for r in records):
        raise SystemExit("일부 답변 실행 실패. 결과 파일을 확인하세요.")
    print("5질문 × 3모드 = 15개 실행 결과 저장", flush=True)


if __name__ == "__main__":
    main()
