"""Measure local Zoin workflows with synthetic data and isolated service boundaries."""

import argparse
import asyncio
from contextlib import ExitStack
from copy import deepcopy
from importlib.metadata import version
import json
import math
from pathlib import Path
import platform
import sys
from time import perf_counter
from unittest.mock import patch

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from core.auth import require_user
from core.config import Settings
from schemas.ai import ResumeAssessment
from services import recommendation_service
from services.mail_workflow import run_mail_workflow

JOB = "Required: build and validate Python models for forecasting."
RESUME = b"Projects\nBuilt Python forecasting models with held-out evaluation."
APPLICATION = {
    "company": "Example Robotics",
    "job_title": "Data Scientist",
    "job_id": "ZR-2026",
    "status": "found",
}


def percentile(values, fraction):
    return values[math.ceil(len(values) * fraction) - 1]


def measurements(latencies, elapsed, concurrency):
    values = sorted(latencies)
    return {
        "samples": len(values),
        "concurrency": concurrency,
        "samples_per_second": len(values) / elapsed,
        "latency_ms": {
            key: percentile(values, fraction)
            for key, fraction in (("p50", .5), ("p95", .95), ("p99", .99))
        },
    }


def assess(source_id):
    return ResumeAssessment.model_validate({
        "summary": "Fixture assessment",
        "criteria": [
            {
                "category": category,
                "coverage": "met" if category in {"ml_modeling", "validation"} else "not_required",
                "requirement_id": "J001" if category in {"ml_modeling", "validation"} else None,
                "resume_evidence_ids": [source_id] if category in {"ml_modeling", "validation"} else [],
                "explanation": "Fixture assessment",
            }
            for category in recommendation_service.WEIGHTS
        ],
        "strengths": [],
        "suggestions": [],
    })


async def resume_trial(client, fixture, *, samples, warmup, concurrency, expected_status):
    async def request():
        started = perf_counter()
        response = await client.post(
            "/api/v1/analysis/resume-preview",
            data={"job_description": JOB},
            files={"file": ("synthetic.txt", RESUME, "text/plain")},
        )
        if response.status_code != expected_status:
            raise RuntimeError(f"Expected HTTP {expected_status}, got {response.status_code}")
        payload = response.json()
        if expected_status == 200:
            evidence = payload["criteria"][0]["resume_evidence"]
            if (payload["match_score"], payload["temporary"], evidence) != (
                100, True, ["Built Python forecasting models with held-out evaluation."]
            ):
                raise RuntimeError("Résumé evidence or score differs from the fixture")
        elif "unknown resume passage" not in payload.get("detail", ""):
            raise RuntimeError("Unknown résumé evidence was rejected for an unexpected reason")
        return (perf_counter() - started) * 1000

    async def worker(count):
        return [await request() for _ in range(count)]

    with patch.object(recommendation_service, "complete_json", side_effect=lambda *a, **kw: deepcopy(fixture)):
        for _ in range(warmup):
            await request()
        started = perf_counter()
        chunks = await asyncio.gather(*(
            worker(samples // concurrency + (index < samples % concurrency))
            for index in range(concurrency)
        ))
    return measurements([ms for chunk in chunks for ms in chunk], perf_counter() - started, concurrency)


def mailbox_fixture(size):
    labeled = [
        ("Thank you for applying for ZR-2026.", True),
        ("Example Robotics received your application for Data Scientist.", True),
        ("Your application for ZR-2026 was submitted successfully.", True),
        ("Thank you for taking the time to apply for ZR-2026.", True),
        ("Interview invitation for ZR-2026.", False),
        ("Your application for ZR-2026 was not received.", False),
        ("Another employer received your application for Project Manager.", False),
        ("Example Robotics invites Data Scientist candidates to a webinar.", False),
        ("Our weekly newsletter is ready.", False),
    ]
    rows = [
        {
            "uid": uid, "message_id": f"fixture-{uid}", "sender": "jobs@example.invalid",
            "subject": "Synthetic inbox", "body_text": body,
        }
        for uid, (body, _) in enumerate(labeled[:size], 1)
    ]
    # One duplicate and unrelated filler increase page size without changing the labels.
    messages = rows + ([rows[0]] if size > len(rows) else [])
    for uid in range(len(messages) + 1, size + 1):
        messages.append(rows[-1] | {"uid": uid, "message_id": f"fixture-{uid}"})
    return messages, {uid for uid, (_, positive) in enumerate(labeled[:size], 1) if positive}


def mail_trial(samples, warmup, size):
    messages, positives = mailbox_fixture(size)

    def fetcher(*_args, **_kwargs):
        return {"messages": messages, "has_more": False, "next_before_uid": None}

    def invoke():
        return run_mail_workflow(APPLICATION, "fixture@example.invalid", "", limit=size, fetcher=fetcher)

    # Calling the model is a regression for the Found-job confirmation path.
    with patch("services.mail_workflow.match_mail_for_job", side_effect=AssertionError("Unexpected AI call")):
        for _ in range(warmup):
            invoke()
        started = perf_counter()
        latencies = []
        predicted = None
        for _ in range(samples):
            tick = perf_counter()
            result = invoke()
            matches = result["matches"]
            found = {match["message_uid"] for match in matches}
            if (predicted is not None and found != predicted) or len(found) != len(matches):
                raise RuntimeError("Receipt decisions changed or duplicate results escaped")
            predicted = found
            latencies.append((perf_counter() - tick) * 1000)
    elapsed = perf_counter() - started
    tp, fp, fn = len(predicted & positives), len(predicted - positives), len(positives - predicted)
    return measurements(latencies, elapsed, 1) | {
        "messages_per_page": len(messages),
        "unique_messages_per_page": len({message["message_id"] for message in messages}),
        "true_positives": tp,
        "false_positives": fp,
        "false_negatives": fn,
        "precision": tp / (tp + fp) if tp + fp else None,
        "recall": tp / (tp + fn),
        "model_calls": 0,
    }


async def run(args):
    fixture_settings = Settings(
        _env_file=None, supabase_url="https://example.invalid", supabase_anon_key="fixture",
        groq_api_key="", mail_scheduler_enabled=False, groq_model="replay-fixture",
    )
    with ExitStack() as stack:
        stack.enter_context(patch("core.config.get_settings", return_value=fixture_settings))
        from main import create_app

        for target in ("main.get_settings", "services.recommendation_service.get_settings"):
            stack.enter_context(patch(target, return_value=fixture_settings))
        for target in ("routers.analysis.user_client", "services.groq_client.httpx.post"):
            stack.enter_context(patch(target, side_effect=AssertionError("Unexpected external call")))
        app = create_app()
        app.dependency_overrides[require_user] = lambda: "benchmark-user"
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://benchmark") as client:
            resume = [
                await resume_trial(client, assess("R002"), samples=args.samples, warmup=args.warmup,
                                   concurrency=concurrency, expected_status=200)
                for concurrency in (1, 20)
            ]
            rejection = await resume_trial(client, assess("R999"), samples=10, warmup=0,
                                           concurrency=1, expected_status=502)
    return {
        "runtime": {
            "python": platform.python_version(), "platform": platform.platform(),
            "fastapi": version("fastapi"), "langgraph": version("langgraph"),
        },
        "warmup": args.warmup,
        "resume_preview": resume,
        "unknown_evidence_rejections": rejection["samples"],
        "mail_receipts": [mail_trial(args.mail_samples, args.warmup, size) for size in (5, 10, 50)],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--samples", type=int, default=300)
    parser.add_argument("--mail-samples", type=int, default=100)
    parser.add_argument("--warmup", type=int, default=20)
    args = parser.parse_args()
    if args.samples < 20 or args.mail_samples < 1 or args.warmup < 0:
        parser.error("Require at least 20 preview samples, one mail sample, and nonnegative warmup")
    result = asyncio.run(run(args))
    print(json.dumps(result, indent=2))
    return int(any(row["false_positives"] or row["false_negatives"] for row in result["mail_receipts"]))


if __name__ == "__main__":
    raise SystemExit(main())
