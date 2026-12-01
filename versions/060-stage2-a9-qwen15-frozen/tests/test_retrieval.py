import hashlib
import json
import math
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app.main import create_app
from app.rag.evaluate import CASES_PATH, evaluate, render_markdown
from app.rag.retrieval import RUNBOOK_DIR, RunbookChunk, RunbookRetriever, tokenize
from app.inference.manager import ModelConfig
from app.tasks.service import TaskService
from app.worker import Worker


def chunk(source_id, text, service="orders"):
    return RunbookChunk(source_id, service, "1", "", text, "runbooks/test.md", 1, 1,
                        hashlib.sha256(text.encode()).hexdigest())


def test_chinese_bigrams_and_metric_tokens_are_deterministic():
    assert tokenize("数据库 DB_CONNECTIONS。超时") == ["数据", "据库", "db_connections", "超时"]
    assert tokenize("ＣＰＵ_percent") == ["cpu_percent"]
    assert tokenize("。？！") == []


def test_bm25_single_term_matches_hand_calculation():
    retriever = RunbookRetriever((chunk("a", "database database"), chunk("b", "timeout")))
    result = retriever.search("orders", "database")
    expected = math.log1p(1.5 / 1.5) * 2 * 2.2 / (2 + 1.2 * (0.25 + 0.75 * 2 / 1.5))
    assert result[0]["score"] == pytest.approx(expected)
    assert retriever.search("orders", "database database") == result


def test_corpus_sources_resolve_to_exact_file_lines():
    retriever = RunbookRetriever.from_directory()
    assert len(retriever.chunks) == 7
    for source in retriever.chunks:
        lines = (RUNBOOK_DIR / Path(source.source_file).name).read_text(encoding="utf-8").splitlines()
        assert "\n".join(lines[source.start_line - 1:source.end_line]) == source.text
        assert retriever.resolve(source.source_id, "orders") == source
        assert retriever.resolve(source.source_id, "payments") is None
    assert retriever.resolve("../../private", "orders") is None


def test_service_filter_empty_results_and_deterministic_ties():
    retriever = RunbookRetriever((chunk("b", "database"), chunk("a", "database"),
                                 chunk("private", "database", service="payments")))
    assert [r["source_id"] for r in retriever.search("orders", "database")] == ["a", "b"]
    assert len(retriever.search("orders", "database", 1)) == 1
    assert retriever.search("unknown", "database") == []
    assert retriever.search("orders", "火星许可证") == []
    with pytest.raises(ValueError):
        retriever.search("orders", "database", 0)
    with pytest.raises(ValueError):
        retriever.search("orders", " ")


def test_citation_checks_distinguish_retrieval_miss_and_wrong_quote():
    source, other = chunk("a", "检查数据库连接数"), chunk("b", "检查依赖调用链")
    retriever = RunbookRetriever((source, other))
    retrieved = retriever.search("orders", "数据库")
    assert [r["source_id"] for r in retrieved] == ["a"]
    probes = [
        {"source_id": "a", "quote": "数据库连接数"},
        {"source_id": "a", "quote": "立即重启生产数据库"},
        {"source_id": "b", "quote": "检查依赖调用链"},
        {"source_id": "invented", "quote": "原文"},
    ]
    checks = retriever.check_citations(probes, retrieved, "orders")
    assert [r["error_code"] for r in checks] == [
        None, "quote_not_in_source", "source_not_retrieved", "unknown_or_forbidden_source"
    ]
    changed = RunbookRetriever((replace(source, text="新版本", content_sha256="changed"), other))
    assert changed.check_citations(probes[:1], retrieved, "orders")[0]["error_code"] == "source_changed"
    revised = RunbookRetriever((replace(source, revision="2"), other))
    assert revised.check_citations(probes[:1], retrieved, "orders")[0]["error_code"] == "source_changed"
    assert not retriever.check_citations(probes[:1], retrieved, "payments")[0]["valid"]


@pytest.mark.parametrize("text", [
    "# missing metadata", '<!-- {"service":"orders","revision":"1"} -->\n## 无编号',
    '<!-- {"service":"orders","revision":"1"} -->\n## empty 空段落',
    '<!-- {"service":"orders","revision":"1"} -->\n## x 一\n正文\n## x 二\n正文',
])
def test_invalid_corpus_fails_explicitly(tmp_path, text):
    (tmp_path / "test.md").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError):
        RunbookRetriever.from_directory(tmp_path)


def test_query_report_is_reproducible_and_uses_separate_denominators():
    retriever = RunbookRetriever.from_directory()
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    report = evaluate(retriever, cases)
    assert report == evaluate(retriever, cases)
    assert report["positive_count"] == 10
    assert report["negative_count"] == 2
    assert report["positive_hits"] <= 10
    assert report["negative_empty_correct"] <= 2
    assert "q10" in render_markdown(report)
    assert all(row["recall_at_3"] is None for row in report["rows"] if not row["expected"])


def test_retrieval_miss_is_recorded_without_fabricating_success():
    report = evaluate(RunbookRetriever((chunk("a", "database"),)), [
        {"id": "miss", "service": "orders", "query": "火星", "expected": ["a"]}
    ])
    assert report["positive_hits"] == 0
    assert report["rows"][0]["failure"] == "retrieval_miss"


def test_retrieval_api_returns_resolvable_source(tmp_path):
    with TestClient(create_app(tmp_path / "api.sqlite3")) as client:
        response = client.post("/api/v1/services/orders/tools/search_runbooks", json={
            "parameters": {"service": "orders", "query": "数据库连接池", "top_k": 3}
        })
        assert response.status_code == 200
        item = response.json()["items"][0]
        resolved = client.get("/api/v1/services/orders/runbooks/" + item["source_id"].replace("#", "%23"))
        assert resolved.status_code == 200
        assert resolved.json()["text"] == item["text"]
        assert resolved.json()["content_sha256"] == item["content_sha256"]
        assert client.get("/api/v1/services/payments/runbooks/" + item["source_id"].replace("#", "%23")).status_code == 404


@pytest.mark.parametrize("wrong_quote", [False, True])
def test_worker_checks_real_retrieved_citations_before_saving_summary(tmp_path, wrong_quote):
    path = tmp_path / "worker.sqlite3"

    def reply(request):
        prompt = json.loads(request.content)["messages"][0]["content"]
        evidence = json.loads(prompt.split("Evidence: ", 1)[1])
        runbook = evidence["runbooks"]["items"][0]
        payload = {"observations": ["错误率升高"], "missing_evidence": ["缺少依赖分段耗时"],
                   "citations": [{"source_id": runbook["source_id"],
                                  "quote": "伪造引文" if wrong_quote else runbook["text"][:20]}]}
        return httpx.Response(200, json={"choices": [{"message": {"content": json.dumps(payload)}}]})

    with TestClient(create_app(path)) as client:
        for _ in range(2):
            client.get("/api/v1/metrics/simulated?scenario_id=orders_error_rate")
        task_id = client.post("/api/v1/detections/run").json()["items"][-1]["task_id"]
        worker = Worker(TaskService(path), model_config=ModelConfig(), lease_seconds=45,
                        model_transport=httpx.MockTransport(reply))
        assert worker.run_once()
        result = client.get("/api/v1/tasks/" + task_id).json()
        if wrong_quote:
            assert result["status"] == "failed"
            assert result["error_code"] == "invalid_citation"
        else:
            assert result["status"] == "succeeded"
            assert result["result"]["citation_checks"][0]["valid"]
            assert result["result"]["corpus_sha256"]
