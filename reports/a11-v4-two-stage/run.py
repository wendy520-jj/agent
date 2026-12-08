"""Two gated tasks, one persisted allowance. Default command is offline preflight.

No approval is bundled. The A reviewer is trusted human/Codex after reading raw
output; model output can never grant the B gate. No semantic auto-judge here.
"""
import argparse
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
from decimal import Decimal
import hashlib
import importlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter

import httpx

from app.inference.manager import CompatibleProvider, InferenceManager, ModelConfig
from app.investigation.correcting_session import SharedBudget, REPORT_RESERVE
from app.investigation.inputs import InitialAlert
from app.investigation.report import Verdict
from app.rag.retrieval_v3 import AliasRunbookRetriever

ROOT = Path(__file__).resolve().parent
REPO = ROOT.parents[1]
PLAN_ID = "a11-v4-two-stage-001"
ENDPOINT = "https://api.deepseek.com/chat/completions"
v4 = importlib.import_module("reports.a11-v4-two-stage.query_contract")
notes = importlib.import_module("reports.a11-v4-minimal.notes")
session = importlib.import_module("reports.a11-v4-two-stage.session")
prior = importlib.import_module("reports.a11-v4-minimal.freeze")
harness = importlib.import_module("reports.a11-concentrated-fix.harness")
legacy = importlib.import_module("reports.final-five-call-acceptance.run")


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def save(path, value):
    # Atomic replacement of this NEW run's ledger only; originals never touched.
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    tmp.replace(path)


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fingerprint(data):
    return hashlib.sha256(data.replace(b"\r\n", b"\n")).hexdigest()


def verify_freeze():
    data = load(ROOT / "freeze.json")
    if prior.verify()["freeze_sha256"] != data["v4_parent_freeze_sha256"]:
        raise PermissionError("Parent freeze changed")
    for name, expected in data["files"].items():
        if fingerprint((REPO / name).read_bytes()) != expected:
            raise PermissionError("Two-stage freeze changed: " + name)
    for name, expected in load(ROOT / "provenance.json")["sources"].items():
        if sha(REPO / name) != expected:
            raise PermissionError("Original A provenance changed")
    return fingerprint((ROOT / "freeze.json").read_bytes())


def verify_approval(path):
    frozen = verify_freeze()
    approval = load(path)
    if not (approval.get("approved") is True and approval.get("plan_id") == PLAN_ID
            and approval.get("freeze_sha256") == frozen and approval.get("max_calls") == 7
            and approval.get("max_cny") == "1" and approval.get("network_retries") == 0):
        raise PermissionError("New response-bound7-call/1CNY approval required")
    return frozen


def load_config():
    price = load(ROOT / "price-check.json")["per_million_tokens"]
    if Decimal(price["peak_input_cache_miss"]) > 2 or Decimal(price["peak_output"]) > 8:
        raise PermissionError("Price exceeds frozen allowance")
    if legacy.setting("AIOPS_LLM_ENDPOINT") != ENDPOINT or legacy.setting("AIOPS_LLM_MODEL") != "deepseek-flash":
        raise PermissionError("Configured model/endpoint mismatch")
    config = ModelConfig(endpoint=ENDPOINT, model="deepseek-flash", api_key=legacy.setting("AIOPS_LLM_API_KEY"),
        thinking_mode="disabled", json_output=True, max_output_tokens_limit=2048,
        retries=0, concurrency=1, attempt_timeout=40, total_timeout=45)
    if not config.api_key.get_secret_value():
        raise PermissionError("Credential missing")
    return config


class Transport(httpx.AsyncBaseTransport):
    """Debit durable cumulative ledger BEFORE network; unknown usage stays reserved."""
    def __init__(self, output, budget, ledger, stage, inner, frozen):
        self.output, self.budget, self.ledger = output, budget, ledger
        self.stage, self.inner, self.frozen = stage, inner, frozen
        self.calls = []

    async def handle_async_request(self, request):
        body = json.loads(await request.aread())
        g = self.ledger
        phase = self.budget.records[-1]["phase"] if self.budget.records else None
        upper = len(json.dumps(body.get("messages", []), ensure_ascii=False).encode()) + 16384
        reserve = (Decimal(upper) * 2 + Decimal(body.get("max_tokens", 0)) * 8) / 1000000
        future = 0 if phase == "report" else 1
        if (verify_freeze() != self.frozen or g.get("stop_reason")
                or len(self.calls) >= (1 if self.stage == "A" else 6)
                or len(self.budget.records) != len(self.calls) + 1
                or g["calls"] + 1 + future > 7
                or Decimal(g["reserved_cny"]) + reserve + future * REPORT_RESERVE > 1
                or upper > 65536 or str(request.url) != ENDPOINT or request.method != "POST"
                or body.get("model") != "deepseek-flash" or body.get("thinking") != {"type": "disabled"}
                or body.get("response_format") != {"type": "json_object"} or body.get("stream") or body.get("tools")
                or phase not in {"planning", "correction", "report"}
                or self.stage == "A" and phase != "report"
                or body.get("max_tokens") != (2048 if phase == "report" else 512)):
            raise httpx.TransportError("Frozen cumulative boundary rejected")
        if self.stage == "A" and body["messages"] != [{"role": "user", "content": (ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")}]:
            raise httpx.TransportError("Frozen A request changed")
        row = {"index": g["calls"] + 1, "stage": self.stage, "phase": phase,
            "request": body, "request_at_utc": datetime.now(UTC).isoformat(),
            "input_token_upper_bound": upper, "reserved_cny": str(reserve), "raw_response": None}
        self.calls.append(row)
        g.update(calls=g["calls"] + 1, reserved_cny=str(Decimal(g["reserved_cny"]) + reserve))
        self.persist()
        started = perf_counter()
        try:
            response = await self.inner.handle_async_request(request)
            await response.aread()
            response.request = request
            row.update(response_status=response.status_code, raw_response=response.text)
            self.persist()  # Raw retained before status/schema checks.
            if response.status_code >= 300:
                g["stop_reason"] = "provider_http_error"
                return response
            data = response.json()
            usage = data["usage"]
            row.update(actual_model=data["model"], usage=usage)
            if (not data["model"] or any(type(usage.get(k)) is not int or usage[k] < 0 for k in ("prompt_tokens", "completion_tokens"))
                    or usage["prompt_tokens"] > upper or usage["completion_tokens"] > body["max_tokens"]
                    or data["choices"][0]["finish_reason"] != "stop"):
                raise httpx.TransportError("Invalid usage or truncated response")
            cost = (Decimal(usage["prompt_tokens"]) * 2 + Decimal(usage["completion_tokens"]) * 8) / 1000000
            row["estimated_peak_no_cache_cny"] = str(cost)
            g["known_usage_estimated_cny"] = str(Decimal(g["known_usage_estimated_cny"]) + cost)
            return response
        except BaseException as error:
            row["error_type"] = type(error).__name__
            g["stop_reason"] = "request_failed_or_usage_unknown"
            raise
        finally:
            row["latency_ms"] = (perf_counter() - started) * 1000
            self.persist()

    def persist(self):
        save(self.output.parent / "global-budget.json", self.ledger)
        save(self.output / "paid-calls.json", self.calls)
        save(self.output / "budget.json", asdict(self.budget))

    async def aclose(self):
        await self.inner.aclose()


def review_gate(report, review):
    if report.get("error_code") or report.get("finish_reason") != "stop" or not report.get("raw_output"):
        raise PermissionError("A did not generate an eligible real report")
    checked = v4.assess_v4(report["raw_output"], report["catalogue"], AliasRunbookRetriever.from_directory(), review)
    boundary = Verdict.model_validate(review.get("candidate_boundary", {}))
    if not (checked["axes"]["fully_qualified"] and boundary.supported
            and checked["axes"]["citation_applicability"] == "passed"
            and checked["per_conclusion_reviews"] is not None and checked["per_citation_reviews"] is not None):
        raise PermissionError("A structure/evidence/citations/candidates/handoff gate failed or pending")
    return checked


async def execute(stage, approval_path, *, review_path=None, output=None, config_loader=load_config, inner_factory=None):
    frozen = verify_approval(approval_path)  # Before secrets, directories or transport.
    output = output if output is not None else ROOT / "live"
    kind = "offline_mock_not_model_score" if inner_factory else "authorized_real"
    config = config_loader()
    if stage == "A":
        # Fixed plan-wide claim prevents repeat under another output/approval path.
        with (ROOT / "one-shot.claim").open("x", encoding="utf-8") as handle:
            json.dump({"freeze": frozen, "approval_sha256": sha(approval_path), "kind": kind}, handle)
        output.mkdir(exist_ok=False)
        ledger = {"plan_id": PLAN_ID, "freeze_sha256": frozen, "approval_sha256": sha(approval_path),
            "execution_kind": kind, "calls": 0, "reserved_cny": "0", "known_usage_estimated_cny": "0",
            "max_calls": 7, "max_cny": "1", "stop_reason": None, "invoice_obtained": False}
        save(output / "global-budget.json", ledger)
    elif stage == "B":
        ledger = load(output / "global-budget.json")
        if (ledger["execution_kind"] != kind or ledger["freeze_sha256"] != frozen
                or ledger["approval_sha256"] != sha(approval_path) or ledger.get("stop_reason")
                or ledger["calls"] != 1 or (output / "B").exists()):
            raise PermissionError("Same one-shot allowance and completed A required")
        try:
            if not review_path:
                raise PermissionError("Independent A review required")
            report_a = load(output / "A/report.json")
            paid_a = load(output / "A/paid-calls.json")
            if (len(paid_a) != 1 or paid_a[0]["stage"] != "A" or paid_a[0]["phase"] != "report"
                    or paid_a[0]["response_status"] != 200
                    or Decimal(ledger["reserved_cny"]) != Decimal(paid_a[0]["reserved_cny"])
                    or paid_a[0]["request"]["messages"] != [{"role": "user", "content": (ROOT / "stage-a-prompt.txt").read_text(encoding="utf-8")}]
                    or json.loads(paid_a[0]["raw_response"])["choices"][0]["message"]["content"] != report_a["raw_output"]):
                raise PermissionError("A report must match its original recorded response")
            gate = review_gate(report_a, load(review_path))
        except Exception:
            ledger["stop_reason"] = "stage_a_review_failed_or_pending"
            save(output / "global-budget.json", ledger)
            raise
        save(output / "stage-a-review.json", load(review_path))
        save(output / "stage-a-reviewed-result.json", gate)
    else:
        raise ValueError("Stage must be A or B")
    folder = output / stage
    folder.mkdir(exist_ok=False)
    save(folder / "config.json", config.model_dump(mode="json", exclude={"api_key"}))
    budget = SharedBudget(call_cap=1 if stage == "A" else 6)
    retriever = AliasRunbookRetriever.from_directory()
    transport = Transport(folder, budget, ledger, stage,
        inner_factory() if inner_factory else httpx.AsyncHTTPTransport(retries=0, trust_env=False), frozen)
    state, report, failure = None, None, None
    async def checkpoint(value):
        nonlocal state
        state = value
        save(folder / "state.json", state)
        save(folder / "trace.json", state["trace"])
        return True
    try:
        async with httpx.AsyncClient(transport=transport, trust_env=False) as client:
            manager = InferenceManager(CompatibleProvider(config, client))
            if stage == "A":
                bounded = notes.NotesBudgetedManager(manager, budget)
                bounded.reporting = True
                async with asyncio.timeout(45):
                    report = await v4.generate_report_v4(bounded, load(ROOT / "stage-a-state.json"), retriever, "neutral-report-v4")
            else:
                with TemporaryDirectory(prefix="a11-v4-independent-") as temp:
                    fixture = load(ROOT / "stage-b-fixture.json")
                    registry = harness.make_registry(fixture, Path(temp) / "case.db", retriever)
                    result = await session.run_v4(manager, registry, InitialAlert.model_validate(load(ROOT / "stage-b-alert.json")),
                        retriever, budget=budget, checkpoint=checkpoint, task_id="neutral-investigation-v4")
                    report = result.get("report")
                    failure = result.get("error_code")
                    if result.get("state") is not None:
                        await checkpoint(result["state"])
    except asyncio.CancelledError:
        failure = "cancelled"
        raise
    except Exception as error:
        failure = type(error).__name__  # Never emit secrets/config/exception strings.
    finally:
        if report is not None:
            save(folder / "report.json", report)
            if report.get("raw_output") is not None:
                (folder / "report-raw.txt").write_text(report["raw_output"], encoding="utf-8")
        failure = failure or (report or {}).get("error_code") or ("report_missing" if report is None else None)
        if failure:
            ledger["stop_reason"] = failure
        outcome = {"stage": stage, "execution_kind": kind, "failure": failure,
            "report_generated": bool(report and report.get("raw_output")), "semantic_status": "pending_independent_review",
            "model_score": "not_scored" if inner_factory else "awaiting_review", "network_requests": len(transport.calls)}
        save(folder / "outcome.json", outcome)
        save(folder / "budget.json", asdict(budget))
        save(output / "global-budget.json", ledger)
    return outcome


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--stage", choices=["A", "B"])
    parser.add_argument("--approval", type=Path)
    parser.add_argument("--review", type=Path)
    args = parser.parse_args()
    if args.stage:
        if not args.approval:
            parser.error("--approval required; no bundled authorization")
        print(json.dumps(asyncio.run(execute(args.stage, args.approval, review_path=args.review)), indent=2))
    else:
        print(json.dumps({"status": "frozen_waiting_new_authorization", "freeze_sha256": verify_freeze(),
            "max_calls": 7, "max_cny": "1", "new_paid_calls": 0}, indent=2))


if __name__ == "__main__":
    main()
