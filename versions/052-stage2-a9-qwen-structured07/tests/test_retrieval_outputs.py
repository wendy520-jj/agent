import asyncio
import hashlib
from copy import deepcopy

import pytest

from app.rag.retrieval import RunbookChunk, RunbookRetriever
from app.tools.investigation import READ_TOOLS, create_registry
from app.tools.registry import ToolContext


@pytest.mark.parametrize("mutation", [
    "unknown_source", "service", "text", "text_and_hash", "title", "revision",
    "source_file", "start_line", "end_line", "content_hash", "corpus_hash",
    "missing_field", "extra_field", "nan_score", "duplicate", "too_many", "not_a_list",
])
def test_untrusted_retrieval_results_are_rejected_before_use(tmp_path, mutation):
    retriever = RunbookRetriever.from_directory()
    original = retriever.search("orders", "数据库", top_k=1)
    returned = deepcopy(original)
    item = returned[0]
    replacements = {
        "unknown_source": ("source_id", "invented#source"),
        "service": ("service", "payments"),
        "text": ("text", "private-injected-text"),
        "title": ("title", "Injected title"),
        "revision": ("revision", "999"),
        "source_file": ("source_file", "../../private"),
        "start_line": ("start_line", item["start_line"] + 1),
        "end_line": ("end_line", item["end_line"] + 1),
        "content_hash": ("content_sha256", "0" * 64),
        "corpus_hash": ("corpus_sha256", "0" * 64),
        "nan_score": ("score", float("nan")),
    }
    if mutation in replacements:
        key, value = replacements[mutation]
        item[key] = value
    elif mutation == "text_and_hash":
        item["text"] = "private-injected-text"
        item["content_sha256"] = hashlib.sha256(item["text"].encode()).hexdigest()
    elif mutation == "missing_field":
        item.pop("text")
    elif mutation == "extra_field":
        item["unexpected"] = "extra"
    elif mutation == "duplicate":
        returned *= 2
    elif mutation == "too_many":
        returned *= 4
    elif mutation == "not_a_list":
        returned = {"items": returned}

    async def search(_):
        return returned

    async def run():
        registry = create_registry(tmp_path / "unused.sqlite3", search=search, retriever=retriever)
        result = await registry.execute("search_runbooks", {
            "service": "orders", "query": "数据库", "top_k": 3,
        }, ToolContext("orders", READ_TOOLS))
        assert result.status == "error"
        assert result.error_code == "invalid_tool_output"
        assert result.items == []
        assert "private-injected-text" not in result.model_dump_json()
    asyncio.run(run())


def test_custom_corpus_is_validated_against_explicit_snapshot(tmp_path):
    text = "测试环境专用手册"
    chunk = RunbookChunk("test#checks", "test-service", "1", "检查", text,
                         "runbooks/test.md", 3, 3, hashlib.sha256(text.encode()).hexdigest())
    retriever = RunbookRetriever((chunk,))

    async def run():
        registry = create_registry(tmp_path / "unused.sqlite3", retriever=retriever)
        result = await registry.execute("search_runbooks", {
            "service": "test-service", "query": "专用手册",
        }, ToolContext("test-service", READ_TOOLS))
        assert result.status == "success"
        assert result.items[0]["text"] == text
        assert result.items[0]["content_sha256"] == chunk.content_sha256
    asyncio.run(run())
