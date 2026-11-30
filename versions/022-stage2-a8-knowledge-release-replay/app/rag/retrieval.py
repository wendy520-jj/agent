import hashlib
import json
import math
import re
import unicodedata
from collections import Counter
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.tools.investigation import RunbookQuery


RUNBOOK_DIR = Path(__file__).parent / "runbooks"


def tokenize(text: str) -> list[str]:
    """Deterministic Chinese adjacent bigrams plus lowercase ASCII word tokens.

    No dictionary or embedding download. Punctuation separates Chinese runs;
    metric names with underscores remain single tokens. Single Han characters
    are tokens only when their run contains one character.
    """
    tokens = []
    for match in re.finditer(r"[\u4e00-\u9fff]+|[a-z0-9_]+", unicodedata.normalize("NFKC", text).casefold()):
        word = match.group()
        if "\u4e00" <= word[0] <= "\u9fff" and len(word) > 1:
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
        else:
            tokens.append(word)
    return tokens


@dataclass(frozen=True)
class RunbookChunk:
    source_id: str
    service: str
    revision: str
    title: str
    text: str
    source_file: str
    start_line: int
    end_line: int
    content_sha256: str


def load_chunks(directory: Path) -> tuple[RunbookChunk, ...]:
    chunks = []
    for path in sorted(directory.glob("*.md")):
        lines = path.read_text(encoding="utf-8").splitlines()
        if not lines or not lines[0].startswith("<!-- ") or not lines[0].endswith(" -->"):
            raise ValueError(f"Missing runbook metadata: {path.name}")
        metadata = json.loads(lines[0][5:-4])
        if not isinstance(metadata, dict):
            raise ValueError("Runbook metadata must be an object")
        if not isinstance(metadata.get("service"), str) or not metadata["service"].strip():
            raise ValueError("Runbook service is required")
        if not isinstance(metadata.get("revision"), str) or not metadata["revision"]:
            raise ValueError("Runbook revision is required")
        headings = []
        for index, line in enumerate(lines):
            match = re.fullmatch(r"## ([a-z0-9-]+) (.+)", line)
            if match:
                headings.append((index, match.group(1), match.group(2)))
            elif line.startswith("## "):
                raise ValueError("Each chunk heading needs a stable ASCII identifier and title")
        if not headings:
            raise ValueError("Runbook must have at least one chunk")
        for position, (index, section, title) in enumerate(headings):
            end = headings[position + 1][0] if position + 1 < len(headings) else len(lines)
            body = lines[index + 1:end]
            while body and not body[-1].strip():
                body.pop()
            text = "\n".join(body)
            if not text.strip():
                raise ValueError("Runbook chunk must contain text")
            chunks.append(RunbookChunk(
                source_id=f"{path.stem}#{section}", service=metadata["service"], revision=metadata["revision"],
                title=title, text=text, source_file="runbooks/" + path.name,
                start_line=index + 2, end_line=index + 1 + len(body),
                content_sha256=hashlib.sha256(text.encode("utf-8")).hexdigest(),
            ))
    return tuple(chunks)


class RunbookRetriever:
    def __init__(self, chunks: tuple[RunbookChunk, ...]):
        self.chunks = chunks
        self._by_id = {chunk.source_id: chunk for chunk in chunks}
        if len(self._by_id) != len(chunks):
            raise ValueError("Duplicate runbook source_id")
        self.corpus_sha256 = hashlib.sha256(json.dumps(
            [asdict(c) for c in sorted(chunks, key=lambda c: c.source_id)],
            ensure_ascii=False, sort_keys=True,
        ).encode("utf-8")).hexdigest()
        self._terms = {c.source_id: Counter(tokenize(c.title + " " + c.text)) for c in chunks}

    @classmethod
    def from_directory(cls, directory: Path = RUNBOOK_DIR):
        if not directory.is_dir():
            raise ValueError("Runbook directory does not exist")
        return cls(load_chunks(directory))

    def search(self, service: str, query: str, top_k: int = 3) -> list[dict[str, object]]:
        if type(top_k) is not int or not 1 <= top_k <= 5:
            raise ValueError("top_k must be an integer between 1 and 5")
        if not query.strip() or len(query) > 200:
            raise ValueError("Query must contain 1 to 200 characters")
        candidates = [c for c in self.chunks if c.service == service]
        query_terms = set(tokenize(query))
        if not candidates or not query_terms:
            return []
        lengths = {c.source_id: sum(self._terms[c.source_id].values()) for c in candidates}
        average_length = sum(lengths.values()) / len(candidates)
        if average_length == 0:
            return []
        frequency = Counter(term for c in candidates for term in self._terms[c.source_id])
        scored = []
        for chunk in candidates:
            terms = self._terms[chunk.source_id]
            score = 0.0
            for term in sorted(query_terms):
                tf = terms[term]
                if tf:
                    df = frequency[term]
                    idf = math.log1p((len(candidates) - df + 0.5) / (df + 0.5))
                    normalization = 1.2 * (1 - 0.75 + 0.75 * lengths[chunk.source_id] / average_length)
                    score += idf * tf * (1.2 + 1) / (tf + normalization)
            if score > 0:
                scored.append({**asdict(chunk), "score": score, "corpus_sha256": self.corpus_sha256})
        return sorted(scored, key=lambda row: (-row["score"], row["source_id"]))[:top_k]

    async def search_tool(self, query: "RunbookQuery") -> list[dict[str, object]]:
        return self.search(query.service, query.query, query.top_k)

    def resolve(self, source_id: str, service: str) -> RunbookChunk | None:
        chunk = self._by_id.get(source_id)
        return chunk if chunk is not None and chunk.service == service else None

    def check_citations(
        self, citations: list[dict[str, str]], retrieved: list[dict[str, object]], service: str,
    ) -> list[dict[str, object]]:
        checks = []
        available = {item["source_id"]: item for item in retrieved}
        for citation in citations:
            source_id, quote = citation["source_id"], citation["quote"]
            source = self.resolve(source_id, service)
            reason = None
            if source is None:
                reason = "unknown_or_forbidden_source"
            elif source_id not in available:
                reason = "source_not_retrieved"
            elif (available[source_id].get("content_sha256") != source.content_sha256
                  or available[source_id].get("revision") != source.revision):
                reason = "source_changed"
            elif not quote.strip() or quote not in source.text:
                reason = "quote_not_in_source"
            checks.append({"source_id": source_id, "valid": reason is None, "error_code": reason,
                           "content_sha256": source.content_sha256 if source else None})
        return checks
