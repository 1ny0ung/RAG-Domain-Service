"""프롬프트1 검색어로 공식 후보 목록을 검색한다. 본문은 프롬프트2 이후에만 받는다.

기본은 검증한 후보 묶음 검색이다. NAVER_CLIENT_ID/SECRET이 모두 있으면
네이버 웹문서 검색을 추가한다. 공식 도메인은 개발자가 등록하며 모델이 만들지 않는다.
"""
import hashlib
import html
import json
import os
import re
import time
from copy import deepcopy
from pathlib import Path
from urllib.parse import urlsplit

import requests


def search_enabled():
    return bool(os.getenv("NAVER_CLIENT_ID", "").strip() and os.getenv("NAVER_CLIENT_SECRET", "").strip())


def clean(value):
    return " ".join(html.unescape(re.sub(r"<[^>]*>", "", str(value))).split())


def terms(text):
    words = re.findall(r"[a-z0-9가-힣]+", text.lower())
    return set(words) | {word[i:i+2] for word in words for i in range(len(word)-1)}


def official_url(url, domains):
    parts = urlsplit(url)
    host = parts.hostname or ""
    return (parts.scheme == "https" and not parts.username and not parts.password
            and parts.port in {None, 443} and any(host == d or host.endswith("."+d) for d in domains))


def web_candidates(queries, domains, *, session=None, sleep=time.sleep):
    session = session or requests.Session()
    headers = {"X-Naver-Client-Id": os.getenv("NAVER_CLIENT_ID", ""),
               "X-Naver-Client-Secret": os.getenv("NAVER_CLIENT_SECRET", ""),
               "User-Agent": "FinlensRAG-SSAFY-Learning/0.1"}
    rows = []
    for query in queries[:4]:
        for attempt in range(3):
            sleep(0.6 + attempt)
            try:
                response = session.get("https://openapi.naver.com/v1/search/webkr.json",
                    params={"query": query, "display": 10, "start": 1}, headers=headers,
                    timeout=15, allow_redirects=False)
                if response.status_code == 429 or response.status_code >= 500:
                    retry = response.headers.get("Retry-After", "")
                    if retry:
                        if not retry.isdigit() or int(retry) > 30:
                            raise ValueError("검색 출처가 대기 후 재시도를 요청했습니다.")
                        sleep(int(retry))
                    continue
                if response.status_code != 200:
                    raise ValueError("웹문서 검색 설정 또는 사용 한도를 확인하세요.")
                payload = response.json()
                for item in payload.get("items", []):
                    url = item.get("link", "")
                    if not official_url(url, domains):
                        continue
                    rows.append({"candidate_id": "N"+hashlib.sha256(url.encode()).hexdigest()[:16],
                        "url": url, "title": clean(item.get("title", "")),
                        "snippet": clean(item.get("description", ""))[:1200],
                        "version_note": "검색 결과만 확인. 본문·개정 시점은 수집 후 확인", "matched_query": query})
                break
            except (requests.RequestException, ValueError) as error:
                if isinstance(error, ValueError):
                    raise ValueError("웹문서 검색을 완료하지 못했습니다. 등록 후보로 계속합니다.") from None
        else:
            raise ValueError("웹문서 검색 재시도 한도를 초과했습니다.")
    return rows


def search_candidates(plan, packet, *, root, session=None):
    """모든 필수 상품 문서 + 검색어와 일치한 후보. 동일 URL은 한 번만 전달한다."""
    queries = [row["query"] if isinstance(row, dict) else row for row in plan.get("queries", [])]
    required = set(packet["required_product_document_ids"])
    query_terms = set().union(*(terms(q) for q in queries)) if queries else set()
    scored = []
    for row in packet["candidates"]:
        score = len(query_terms & terms(row["title"]+" "+row.get("snippet", "")))
        if row["candidate_id"] in required or score:
            scored.append((row["candidate_id"] not in required, -score, row))
    scored.sort(key=lambda row: (row[0], row[1], row[2]["candidate_id"]))
    candidates = [deepcopy(row[2]) for row in scored]
    report = {"provider": "registered_catalog", "queries": queries, "cache_hit": False,
              "live_search_performed": False, "warnings": []}
    if search_enabled():
        key = hashlib.sha256(json.dumps([queries, packet["official_domains"]], ensure_ascii=False).encode()).hexdigest()
        cache = Path(root) / "data/official_documents/search" / (key+".json")
        try:
            if cache.is_file():
                rows = json.loads(cache.read_text(encoding="utf-8"))
                report["cache_hit"] = True
            else:
                rows = web_candidates(queries, packet["official_domains"], session=session)
                cache.parent.mkdir(parents=True, exist_ok=True)
                cache.write_text(json.dumps(rows, ensure_ascii=False, indent=2), encoding="utf-8")
                report["live_search_performed"] = True
            candidates.extend(row for row in rows if official_url(row["url"], packet["official_domains"]))
            report["provider"] = "naver_and_registered_catalog"
        except (ValueError, OSError):
            report["warnings"].append("웹문서 검색에 실패하여 등록된 공식 후보 목록에서 검색했습니다.")
    seen = set()
    candidates = [row for row in candidates if not (row["url"] in seen or seen.add(row["url"]))][:20]
    # 필수 문서는 검색 점수/중복 URL/후보 상한에 의해 사라지면 안 된다.
    if not required <= {row["candidate_id"] for row in candidates}:
        raise ValueError("필수 문서 후보가 누락되거나 URL이 중복되었습니다.")
    report["candidate_count"] = len(candidates)
    return {**packet, "candidates": candidates, "searched_queries": queries, "search_report": report,
            "source_mode": report["provider"]}
