"""산출물 검증: 실제 청킹·색인 및 Top-k 설정 변경 결과를 기록한다.

기존 PDF 본문 캐시를 사용한다. 변형 청크 25건과 질문 1회의 임베딩을
요청할 수 있다. 같은 질의의 준비 기록이 없으면 계획·선별 모델을 먼저 호출한다.
서비스 색인은 유지하고 실험 DB를 별도로 만든다.
"""
import json
import os
import sys
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import document_collection as collection
from index_products import get_vector_store, index_snapshot, DATA_PATH, DB_PATH
from official_rag import build_official_graph, search_document_chunks


def main():
    output = ROOT / "docs/validation/document_settings"
    output.mkdir(parents=True, exist_ok=True)
    active = get_vector_store("product_docs")
    products = json.loads(DATA_PATH.read_text(encoding="utf-8"))["products"]
    pid = "deposit:0015130:10-01-20-388-0002"
    product = next(p for p in products if p["product_id"] == pid)
    bodies = [json.loads(p.read_text(encoding="utf-8")) for p in (ROOT / "data/official_documents/bodies").glob("*.json")]
    assert len(bodies) == 2, "검증한 공식 PDF 2개를 먼저 준비하세요."
    base_config = collection.load_document_config()
    before = active.get(include=["documents", "metadatas", "embeddings"])
    assert len(before["ids"]) == 12
    existing = {cid: i for i, cid in enumerate(before["ids"])}
    temporary_db = ROOT / "storage/document_validation" / datetime.now().strftime("%Y%m%d_%H%M%S")
    experiment = []
    for size, overlap in [(600, 100), (1000, 200), (1600, 200)]:
        # 설정 파일을 실제로 바꿔 읽고 그 설정대로 별도 DB에 색인한다.
        settings_file = output / f"chunks_{size}_{overlap}.toml"
        original = (ROOT / "rag_config.toml").read_text(encoding="utf-8")
        original = original.replace("chunk_size = 1000", f"chunk_size = {size}").replace("chunk_overlap = 200", f"chunk_overlap = {overlap}")
        settings_file.write_text(original, encoding="utf-8")
        config = collection.load_document_config(settings_file)
        chunks = [c for body in bodies for c in collection.make_chunks(body, product, config)]
        store = get_vector_store(f"docs_{size}_{overlap}", db_path=temporary_db)
        copied = [d for d in chunks if d.metadata["chunk_id"] in existing]
        if copied:
            store._collection.upsert(ids=[d.metadata["chunk_id"] for d in copied],
                documents=[d.page_content for d in copied], metadatas=[d.metadata for d in copied],
                embeddings=[before["embeddings"][existing[d.metadata["chunk_id"]]].tolist() for d in copied])
        missing = [d for d in chunks if d.metadata["chunk_id"] not in existing]
        if missing:
            store.add_documents(missing, ids=[d.metadata["chunk_id"] for d in missing])
        saved = store.get(include=["documents"])
        assert len(saved["ids"]) == len(chunks)
        experiment.append({"chunk_size": size, "chunk_overlap": overlap,
            "configured_chunks": len(chunks), "indexed_chunks": len(saved["ids"]),
            "newly_embedded_chunks": len(missing), "copied_identical_embeddings": len(copied)})
        print("청킹·색인 검증:", size, overlap, len(saved["ids"]), flush=True)
    question = "카카오뱅크 정기예금의 긴급출금은 몇 회까지 가능하고 출금 후 잔액은 얼마 이상이어야 해?"
    vector = active._embedding_function.embed_query(question)

    class SameQueryStore:
        def similarity_search(self, question, k, filter):
            return active.similarity_search_by_vector(vector, k=k, filter=filter)

        def get(self, **kwargs):
            return active.get(**kwargs)

    rankings = []
    for k in [2, 6]:
        settings_file = output / f"top_k_{k}.toml"
        settings_file.write_text((ROOT / "rag_config.toml").read_text(encoding="utf-8").replace("top_k = 6", f"top_k = {k}"), encoding="utf-8")
        config = collection.load_document_config(settings_file)
        docs = search_document_chunks(SameQueryStore(), question, before["ids"], config["top_k"])
        rankings.append({"configured_top_k": k, "returned_count": len(docs),
            "documents": [{"chunk_id": d.metadata["chunk_id"], "title": d.metadata["document_title"],
                           "page": d.metadata["page"], "source_url": d.metadata["source_url"]} for d in docs]})
    packet = collection.load_source_packets()[pid]
    collector = collection.DocumentCollector(active, base_config, embedding_model=os.getenv("EMBEDDING_MODEL", ""))
    cached_question = "카카오뱅크 정기예금을 중도해지하면 금리쿠폰의 우대금리도 받을 수 있어?"
    collector.prepare(product, cached_question, packet)  # 최초 준비 뒤 동일 질의 재실행을 검사
    with patch.object(collection, "build_query_plan", wraps=collection.build_query_plan) as planner, \
         patch.object(collection, "select_documents", wraps=collection.select_documents) as selector, \
         patch.object(collector, "fetch_pdf", wraps=collector.fetch_pdf) as fetch, \
         patch.object(active, "add_documents", wraps=active.add_documents) as embed:
        report = collector.prepare(product, cached_question, packet)
        cache = {"cache_hit": report["cache_hit"], "query_planner_calls": planner.call_count,
                 "selector_calls": selector.call_count, "body_fetch_calls": fetch.call_count,
                 "embedding_write_calls": embed.call_count}
    assert cache["cache_hit"] and all(value == 0 for key, value in cache.items() if key != "cache_hit")
    index = index_snapshot()
    graph = build_official_graph().get_graph()
    mermaid = graph.draw_mermaid()
    (output / "langgraph.mmd").write_text(mermaid, encoding="utf-8")
    unchanged = active.get(include=["documents"])
    assert dict(zip(before["ids"], before["documents"])) == dict(zip(unchanged["ids"], unchanged["documents"]))
    result = {"executed_at": datetime.now().astimezone().isoformat(), "chunk_index_experiment": experiment,
              "top_k_question": question, "top_k_comparison": rankings, "repeat_question_cache": cache,
              "repeat_metadata_index": index, "service_document_count_before": 12,
              "service_document_count_after": len(unchanged["ids"]), "graph_nodes": sorted(graph.nodes)}
    (output / "results.json").write_text(json.dumps(result, ensure_ascii=False, indent=2)+"\n", encoding="utf-8")
    print("검증 결과 저장:", output)


if __name__ == "__main__":
    main()
