"""python -m app.rag.evaluate --output reports/a6-retrieval.json"""

import argparse
import hashlib
import json
from pathlib import Path

from app.rag.retrieval import RunbookRetriever


CASES_PATH = Path(__file__).parent / "evaluation_cases.json"


def evaluate(retriever: RunbookRetriever, cases: list[dict[str, object]]) -> dict[str, object]:
    rows = []
    positives, negatives = [], []
    for case in cases:
        expected = set(case["expected"])
        if any(retriever.resolve(source, case["service"]) is None for source in expected):
            raise ValueError("Invalid or cross-service evaluation label")
        hits = retriever.search(case["service"], case["query"], top_k=3)
        actual = [hit["source_id"] for hit in hits]
        matched = expected.intersection(actual)
        recall = len(matched) / len(expected) if expected else None
        row = {**case, "actual_top3": actual, "scores": [h["score"] for h in hits],
               "recall_at_3": recall, "hit": bool(matched) if expected else None,
               "empty_correct": not hits if not expected else None,
               "failure": "retrieval_miss" if expected and not matched else (
                   "unexpected_retrieval" if not expected and hits else None)}
        rows.append(row)
        (positives if expected else negatives).append(row)
    return {
        "protocol": "A6 BM25 k1=1.2 b=0.75; Chinese bigrams + ASCII words; Top-3",
        "corpus_sha256": retriever.corpus_sha256,
        "cases_sha256": hashlib.sha256(json.dumps(cases, ensure_ascii=False, sort_keys=True).encode()).hexdigest(),
        "chunk_count": len(retriever.chunks), "query_count": len(rows),
        "positive_count": len(positives), "negative_count": len(negatives),
        "positive_hits": sum(r["hit"] for r in positives),
        "positive_top1_hits": sum(bool(r["actual_top3"]) and r["actual_top3"][0] in r["expected"]
                                  for r in positives),
        "hit_rate_at_3": sum(r["hit"] for r in positives) / len(positives) if positives else None,
        "mean_recall_at_3": sum(r["recall_at_3"] for r in positives) / len(positives) if positives else None,
        "negative_empty_correct": sum(r["empty_correct"] for r in negatives),
        "rows": rows,
        "limitations": ["Small author-labeled synthetic runbook queries, not a general benchmark",
                        "No real-model answer or semantic claim-support accuracy measured",
                        "BM25 score is relevance ranking, not a calibrated confidence"],
    }


def render_markdown(report: dict[str, object]) -> str:
    lines = ["# A6 实际检索评估", "", f"语料摘要 `{report['corpus_sha256']}`。",
             f"共 {report['chunk_count']} 段，{report['positive_count']} 条有相关段落查询，"
             f"{report['negative_count']} 条空结果查询。",
             f"Top-3 命中 {report['positive_hits']}/{report['positive_count']}，"
             f"平均 Recall@3={report['mean_recall_at_3']:.4f}；"
             f"空结果正确 {report['negative_empty_correct']}/{report['negative_count']}。", "",
             f"Top-1 命中 {report['positive_top1_hits']}/{report['positive_count']}。", "",
             "| ID | 查询 | 预期段落 | 实际 Top-3 | 失败原因 |",
             "| --- | --- | --- | --- | --- |"]
    for row in report["rows"]:
        lines.append(f"| {row['id']} | {row['query']} | {', '.join(row['expected']) or '空'} | "
                     f"{', '.join(row['actual_top3']) or '空'} | {row['failure'] or '—'} |")
    lines.extend(["", "本报告使用自编模拟业务文档及人工标注查询，结果仅描述该小样本。",
                  "模型最终引用是否支持诊断结论仍需单独评估；本报告没有执行真实模型推理。", ""])
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    args = parser.parse_args()
    cases = json.loads(CASES_PATH.read_text(encoding="utf-8"))
    report = evaluate(RunbookRetriever.from_directory(), cases)
    encoded = json.dumps(report, ensure_ascii=False, indent=2)
    if args.output:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(encoded + "\n", encoding="utf-8")
        args.output.with_suffix(".md").write_text(render_markdown(report), encoding="utf-8")
    print(encoded)


if __name__ == "__main__":
    main()
