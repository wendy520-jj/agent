"""Opt-in lexical aliases; the v2 index, scores and historical results stay intact."""
import re
import unicodedata

from app.rag.retrieval import RunbookRetriever


ALIAS_VERSION = "metric-aliases-v1"
# Longest/specific phrases first. Never expand service names or generic
# troubleshooting into a match-all query. Dependency latency is NOT orders latency.
ALIASES = (
    (r"\bdependency\s+latency(?:\s+ms)?\b|依赖延迟", "dependency_latency_ms"),
    (r"\bdependency\s+timeout(?:\s+count)?\b|依赖超时次数", "dependency_timeout_count"),
    (r"\berror\s+rate\b|错误率", "error_rate"),
    (r"\bdb\s+connections\b|\bdatabase\s+connections\b|数据库连接数", "db_connections"),
    (r"\b(?:service\s+)?latency(?:\s+ms)?\b|订单总延迟|服务延迟|总延迟", "latency_ms"),
)


def explain_query(query):
    if not isinstance(query, str) or not query.strip() or len(query) > 200:
        raise ValueError("Query must contain 1 to 200 characters")
    normalized = unicodedata.normalize("NFKC", query).casefold()
    effective = normalized
    aliases = []
    for pattern, canonical in ALIASES:
        if re.search(pattern, effective):
            effective = re.sub(pattern, canonical, effective)
            aliases.append(canonical)
    # Preserve the original valid query instead of silently truncating it.
    bounded = len(effective) <= 200
    return {"version": ALIAS_VERSION, "original_query": query,
            "effective_query": effective if bounded else query,
            "canonical_aliases": aliases if bounded else [],
            "expansion_skipped_due_length": not bounded}


class AliasRunbookRetriever(RunbookRetriever):
    def search(self, service, query, top_k=3):
        return super().search(service, explain_query(query)["effective_query"], top_k)
