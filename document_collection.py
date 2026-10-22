"""공식 PDF 수집, 본문 캐시, 청킹과 product_docs 색인.

등록한 출처 목록을 검색하고 설정된 경우 네이버 검색 후보를 추가한다.
"""
import hashlib
import io
import json
import os
import re
import threading
import time
import tomllib
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests
from langchain_core.documents import Document
from pypdf import PdfReader
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from candidate_search import search_candidates, search_enabled
from document_queries import ROOT_DIR, QUERY_SYSTEM_PROMPT, build_query_plan
from select_documents import SELECTION_SYSTEM_PROMPT, select_documents

USER_AGENT = "FinlensRAG-SSAFY-Learning/0.1"
COLLECTION_LOCK = threading.RLock()


def digest(value):
    if not isinstance(value, bytes):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True).encode("utf-8")
    return hashlib.sha256(value).hexdigest()


def load_document_config(path=None):
    path = Path(path) if path else ROOT_DIR / "rag_config.toml"
    with path.open("rb") as handle:
        config = tomllib.load(handle)["documents"]
    if not 100 <= config["chunk_size"] <= 10000 or not 0 <= config["chunk_overlap"] < config["chunk_size"]:
        raise ValueError("문서 청크 크기와 중복 길이 설정을 확인하세요.")
    if not 1 <= config["top_k"] <= 30 or not 1 <= config["max_products"] <= 10:
        raise ValueError("문서 검색 수와 상품 수 설정을 확인하세요.")
    if not 1 <= config["request_timeout"] <= 60 or config["max_download_bytes"] < 1000 or config["request_interval_seconds"] < 0:
        raise ValueError("문서 수집의 시간·크기·호출 간격 설정을 확인하세요.")
    return config


def load_source_packets(root=ROOT_DIR):
    return {row["product_id"]: row for row in (
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((Path(root) / "examples/document_candidates").glob("*.json"))
    )}


def split_page(text, size, overlap):
    """한 쪽 안에서 나눈다. 청크의 쪽수가 모호해지지 않도록 쪽을 넘기지 않는다."""
    if not 0 <= overlap < size:
        raise ValueError("청크 중복 길이는 청크 크기보다 작아야 합니다.")
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            boundary = text.rfind("\n", start + size // 2, end)
            if boundary > start + overlap:
                end = boundary
        content = text[start:end].strip()
        if content:
            yield start, content
        if end == len(text):
            break
        start = end - overlap


def make_chunks(body, product, config):
    base = product["base_info"]
    config_id = digest([config["chunk_size"], config["chunk_overlap"]])[:12]
    doc_id = digest(body["source_url"])[:16]
    documents = []
    for page in body["pages"]:
        for index, (_, content) in enumerate(split_page(page["text"], config["chunk_size"], config["chunk_overlap"])):
            chunk_id = f"{product['product_id']}:{doc_id}:{body['content_sha256'][:12]}:{config_id}:{page['page']}:{index}"
            documents.append(Document(page_content=content, metadata={
                "product_id": product["product_id"], "product_type": product["product_type"],
                "bank_name": base["kor_co_nm"], "product_name": " ".join(base["fin_prdt_nm"].split()),
                "dcls_month": base["dcls_month"], "source_type": "official_pdf",
                "source_name": base["kor_co_nm"] + " 공식 문서", "source_url": body["source_url"],
                "document_title": body["title"], "document_date": body.get("document_date", "미확인"),
                "collected_at": body["collected_at"], "page": page["page"], "doc_id": doc_id,
                "chunk_id": chunk_id, "content_sha256": body["content_sha256"], "config_id": config_id,
            }))
    return documents


class DocumentCollector:
    def __init__(self, store, config, *, root=ROOT_DIR, embedding_model=""):
        self.store, self.config = store, config
        self.root = Path(root) / "data" / "official_documents"
        self.embedding_model = embedding_model
        self.robots = {}
        self.session = requests.Session()
        self.session.headers["User-Agent"] = USER_AGENT
        retry = Retry(total=2, backoff_factor=1, status_forcelist=[429, 500, 502, 503, 504], respect_retry_after_header=True)
        self.session.mount("https://", HTTPAdapter(max_retries=retry))

    def _read(self, path):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None

    def _write(self, path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def _allowed(self, url, domains):
        parts = urlsplit(url)
        host = parts.hostname or ""
        if parts.scheme != "https" or not any(host == domain or host.endswith("." + domain) for domain in domains):
            raise ValueError("등록한 공식 문서 출처 밖으로 이동했습니다.")
        origin = f"https://{host}"
        if origin not in self.robots:
            response = self.session.get(origin + "/robots.txt", timeout=self.config["request_timeout"], allow_redirects=False)
            if response.status_code == 404:
                self.robots[origin] = None
            elif response.status_code == 200:
                parser = RobotFileParser()
                parser.parse(response.text.splitlines())
                self.robots[origin] = parser
            else:
                raise ValueError("출처의 자동 수집 허용 여부를 확인할 수 없습니다.")
        parser = self.robots[origin]
        if parser is not None and not parser.can_fetch(USER_AGENT, url):
            raise ValueError("출처가 자동 수집을 제한하는 문서입니다.")

    def fetch_pdf(self, candidate, packet):
        path = self.root / "bodies" / (digest(candidate["url"]) + ".json")
        cached = self._read(path)
        if cached and cached.get("pages") and cached.get("content_sha256"):
            return cached, True
        url = candidate["url"]
        for _ in range(5):
            self._allowed(url, packet["official_domains"])
            time.sleep(self.config["request_interval_seconds"])
            response = self.session.get(url, timeout=self.config["request_timeout"], allow_redirects=False, stream=True)
            if response.is_redirect:
                from urllib.parse import urljoin
                url = urljoin(url, response.headers["Location"])
                response.close()
                continue
            response.raise_for_status()
            data = bytearray()
            for block in response.iter_content(65536):
                data.extend(block)
                if len(data) > self.config["max_download_bytes"]:
                    response.close()
                    raise ValueError("문서 다운로드 크기 설정을 초과했습니다.")
            response.close()
            break
        else:
            raise ValueError("문서 주소의 이동이 반복됩니다.")
        if not bytes(data).lstrip().startswith(b"%PDF"):
            raise ValueError("PDF 원문 대신 다른 페이지를 받았습니다.")
        reader = PdfReader(io.BytesIO(data))
        pages = []
        for number, page in enumerate(reader.pages, 1):
            text = page.extract_text() or ""
            text = "\n".join(re.sub(r"[ \t]+", " ", line).strip() for line in text.splitlines()).strip()
            if text:
                pages.append({"page": number, "text": text})
        if not pages:
            raise ValueError("문서에서 읽을 수 있는 본문을 찾지 못했습니다.")
        body = {"title": candidate["title"], "source_url": candidate["url"], "final_url": url,
                "document_date": candidate.get("document_date", "미확인"),
                "collected_at": datetime.now().astimezone().isoformat(timespec="seconds"),
                "content_sha256": hashlib.sha256(data).hexdigest(), "pages": pages,
                "usage_note": packet.get("usage_note", "원출처 이용 조건 확인 필요"),
                "robots_checked": True, "content_type": "application/pdf"}
        path.parent.mkdir(parents=True, exist_ok=True)
        path.with_suffix(".pdf").write_bytes(data)
        self._write(path, body)
        return body, False

    def prepare(self, product, question, packet, on_progress=None):
        key = digest([product["product_id"], " ".join(question.split()), packet, self.config, self.embedding_model,
                      os.getenv("CHAT_MODEL", "gpt-5.4-nano"), QUERY_SYSTEM_PROMPT, SELECTION_SYSTEM_PROMPT, "official-docs-v2", search_enabled()])
        manifest = self.root / "queries" / (key + ".json")
        with COLLECTION_LOCK:
            cached = self._read(manifest)
            if cached and cached.get("chunk_ids"):
                existing = self.store.get(ids=cached["chunk_ids"], include=["metadatas"])["ids"]
                if set(existing) == set(cached["chunk_ids"]):
                    return {**cached, "cache_hit": True, "live_search_performed": False}
            report = {"product_id": product["product_id"], "query_plan": None, "selection": None,
                      "chunk_ids": [], "documents": [], "warnings": [], "cache_hit": False,
                      "source_mode": packet.get("source_mode"), "live_search_performed": False}
            if on_progress:
                on_progress("공식 자료를 찾고 관련 문서를 확인합니다")
            report["query_plan"] = build_query_plan(product, question)
            searched_packet = search_candidates(report["query_plan"], packet, root=self.root.parent.parent)
            report["candidate_search"] = searched_packet["search_report"]
            report["live_search_performed"] = searched_packet["search_report"]["live_search_performed"]
            report["source_mode"] = searched_packet["source_mode"]
            report["warnings"].extend(searched_packet["search_report"]["warnings"])
            report["selection"] = select_documents(product, question, searched_packet)
            for candidate in report["selection"]["selected_documents"]:
                try:
                    if on_progress:
                        on_progress("선택한 공식 문서의 본문을 확인합니다")
                    body, body_cached = self.fetch_pdf(candidate, packet)
                    chunks = make_chunks(body, product, self.config)
                    ids = [doc.metadata["chunk_id"] for doc in chunks]
                    if not ids:
                        raise ValueError("색인할 문서 본문이 없습니다.")
                    existing = self.store.get(ids=ids, include=["metadatas"])["ids"]
                    missing = [doc for doc in chunks if doc.metadata["chunk_id"] not in set(existing)]
                    if missing:
                        if on_progress:
                            on_progress("공식 문서의 검색 근거를 준비합니다")
                        self.store.add_documents(missing, ids=[doc.metadata["chunk_id"] for doc in missing])
                    old = self.store.get(where={"$and": [{"product_id": product["product_id"]},
                                                          {"doc_id": chunks[0].metadata["doc_id"]}]}, include=["metadatas"])["ids"]
                    obsolete = sorted(set(old) - set(ids))
                    if obsolete:
                        self.store.delete(ids=obsolete)
                    report["chunk_ids"].extend(ids)
                    report["documents"].append({"title": body["title"], "source_url": body["source_url"],
                        "page_count": len(body["pages"]), "chunk_count": len(ids), "body_cache_hit": body_cached,
                        "document_date": body["document_date"], "collected_at": body["collected_at"]})
                except Exception:
                    report["warnings"].append(f"공식 문서 '{candidate['title']}'의 본문 수집 또는 색인을 완료하지 못했습니다. 이 문서는 답변 근거에서 제외했습니다.")
            required_count = len(packet["required_product_document_ids"])
            required_urls = {c["url"] for c in report["selection"]["selected_documents"] if c["required_product_document"]}
            indexed_urls = {doc["source_url"] for doc in report["documents"]}
            report["required_documents_completed"] = len(required_urls) == required_count and required_urls <= indexed_urls
            report["body_collection_completed"] = len(report["documents"]) == report["selection"]["selected_count"]
            report["indexing_completed"] = report["body_collection_completed"]
            if report["chunk_ids"] and report["required_documents_completed"] and not report["warnings"]:
                self._write(manifest, report)
            return report
