"""Benchmark résumé match → save → receipt → dashboard with real PostgreSQL."""

import argparse
import asyncio
from collections import defaultdict
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path
from time import perf_counter
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

import httpx
from psycopg import DatabaseError, connect, sql
from psycopg.conninfo import conninfo_to_dict
from psycopg.types.json import Jsonb
from postgrest.exceptions import APIError
from cryptography.fernet import Fernet

from benchmark_zoin import JOB, RESUME, Settings, assess, percentile, require_user
from fastapi import Request
from services.mail_workflow import run_mail_workflow
from services.mail_receipts import explicit_receipts

PREFIX = "/api/v1"
SAVE = "save_application_with_recommendation"
RECEIPT = "apply_application_receipt"


class ApplicationQueries:
    """Translate only the Supabase calls used by this benchmark's routes."""

    def __init__(self, db, owner):
        self.db, self.owner = db, owner

    def select(self, columns):
        self.columns = columns
        return self

    def table(self, name):
        self.name, self.filters, self.ordering = name, {}, None
        return self

    def eq(self, field, value):
        self.filters[field] = value
        return self

    def order(self, field, desc=False):
        self.ordering = (field, desc)
        return self

    def run(self, query, parameters):
        try:
            with self.db.transaction():
                self.db.execute("SET LOCAL ROLE authenticated")
                self.db.execute("SELECT set_config('request.jwt.claim.sub', %s, true)", (self.owner,))
                return [row[0] for row in self.db.execute(query, parameters)]
        except DatabaseError as exc:
            raise APIError({"code": exc.sqlstate, "message": "Benchmark database rejected the operation"}) from exc

    def execute(self):
        columns = sql.SQL("*") if self.columns == "*" else sql.SQL(", ").join(
            sql.Identifier(column.strip()) for column in self.columns.split(",")
        )
        where = sql.SQL(" AND ").join(
            sql.SQL("{} = %s").format(sql.Identifier(field)) for field in self.filters
        )
        query = sql.SQL("SELECT to_jsonb(r) FROM (SELECT {} FROM public.{} WHERE {}").format(
            columns, sql.Identifier(self.name), where
        )
        if self.ordering:
            field, descending = self.ordering
            query += sql.SQL(" ORDER BY {} {}").format(
                sql.Identifier(field), sql.SQL("DESC" if descending else "ASC")
            )
        return SimpleNamespace(data=self.run(query + sql.SQL(") r"), tuple(self.filters.values())))

    def rpc(self, name, arguments):
        if name not in (SAVE, RECEIPT):
            raise AssertionError(f"Unexpected RPC: {name}")
        args = sql.SQL(", ").join(
            sql.SQL("{} => %s").format(sql.Identifier(key)) for key in arguments
        )
        query = sql.SQL("SELECT to_jsonb(public.{}({}))").format(sql.Identifier(name), args)
        params = tuple(Jsonb(value) if isinstance(value, (dict, list)) else value for value in arguments.values())
        return SimpleNamespace(execute=lambda: SimpleNamespace(data=self.run(query, params)[0]))


async def run(db, samples, warmup):
    owner, other, resume = map(str, (uuid4(), uuid4(), uuid4()))
    db.execute("INSERT INTO auth.users (id,email) VALUES (%s,%s),(%s,%s)",
               (owner, f"{owner}@example.invalid", other, f"{other}@example.invalid"))
    try:
        db.execute(
            "INSERT INTO public.resumes (id,user_id,file_name,file_path,mime_type,content_hash,resume_text) "
            "VALUES (%s,%s,'fixture.txt',%s,'text/plain',%s,%s)",
            (resume, owner, f"{owner}/fixture.txt", sha256(RESUME).hexdigest(), RESUME.decode()),
        )
        return await journey(db, owner, other, resume, samples, warmup)
    finally:
        db.execute("DELETE FROM auth.users WHERE id IN (%s,%s)", (owner, other))


async def journey(db, owner, other, resume, samples, warmup):
    settings = Settings(
        _env_file=None, supabase_url="https://example.invalid", supabase_anon_key="fixture",
        groq_api_key="", groq_model="replay-fixture", mail_scheduler_enabled=False,
        mail_encryption_key=Fernet.generate_key().decode(),
    )
    fixture_assessment = assess("R002")
    latencies = defaultdict(list)
    model_calls = 0

    def model(*_args, **_kwargs):
        nonlocal model_calls
        model_calls += 1
        return deepcopy(fixture_assessment)

    def auth(request: Request):
        principal = request.headers["X-Benchmark-Owner"]
        if principal not in (owner, other):
            raise AssertionError("Unknown benchmark principal")
        request.state.access_token = principal
        return principal

    def database(principal):
        return ApplicationQueries(db, principal)

    mail_uid = 0

    def mail(job, email, password, **kwargs):
        nonlocal mail_uid
        mail_uid += 1
        message = {
            "uid": mail_uid, "message_id": f"fixture-{job['id']}", "sender": "jobs@example.invalid",
            "subject": "Application received", "body_text": f"We received your application for {job['job_id']}.",
        }
        return run_mail_workflow(job, email, password, fetcher=lambda *a, **k: {
            "messages": [message], "has_more": False, "next_before_uid": None,
        }, **kwargs)

    with patch("core.config.get_settings", return_value=settings):
        from main import create_app
        with (
            patch("main.get_settings", return_value=settings),
            patch("services.recommendation_service.get_settings", return_value=settings),
            patch("services.match_preview.get_settings", return_value=settings),
            patch("services.recommendation_service.complete_json", side_effect=model),
            patch("services.mail_workflow.match_mail_for_job", side_effect=explicit_receipts),
            patch("routers.analysis.user_client", side_effect=database),
            patch("routers.applications.user_client", side_effect=database),
            patch("routers.applications.configured", return_value=False),
            patch("routers.analysis.run_mail_workflow", side_effect=mail),
        ):
            app = create_app()
            app.dependency_overrides[require_user] = auth
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://benchmark") as client:
                for index in range(samples + warmup):
                    measured = index >= warmup
                    started = perf_counter()

                    async def request(stage, method, path, code=200, principal=owner, **kwargs):
                        tick = perf_counter()
                        response = await client.request(method, PREFIX + path, headers={"X-Benchmark-Owner": principal}, **kwargs)
                        if response.status_code != code:
                            raise RuntimeError(f"{stage}: expected {code}, received {response.status_code} ({response.text})")
                        if measured:
                            latencies[stage].append((perf_counter() - tick) * 1000)
                        return response.json()

                    match = await request("resume_preview", "POST", "/analysis/resume-match",
                                          json={"resume_id": resume, "job_description": JOB})
                    data = {
                        "company": "Benchmark Robotics", "job_title": "Data Engineer", "job_description": JOB,
                        "job_id": f"JOURNEY-{index:05}", "selected_resume_id": resume,
                        "preview_token": match["preview_token"],
                    }
                    if match["match_score"] != 100:
                        raise RuntimeError("Unexpected match score")
                    job = await request("save_application_and_match", "POST", "/applications", 201, json=data)
                    job_path = f"/applications/{job['id']}"
                    mailbox = {"email_address": "fixture@example.com", "app_password": "fixture-only-123"}
                    receipt = await request("apply_receipt", "POST", job_path + "/mail-search", json=mailbox)
                    if receipt["status_updates_applied"] != 1:
                        raise RuntimeError("Receipt failed to update the application exactly once")
                    dashboard = await request("dashboard_read", "GET", "/applications")
                    row = next((row for row in dashboard if row["id"] == job["id"]), None)
                    if not row or (row["status"], row["match_score"]) != ("applied", 100):
                        raise RuntimeError("Dashboard did not show the persisted status and match")
                    if measured:
                        latencies["complete_journey"].append((perf_counter() - started) * 1000)
                    # Run correctness probes outside the journey latency.
                    replay = await request("receipt_replay", "POST", job_path + "/mail-search", json=mailbox)
                    if replay["status_updates_applied"] != 0:
                        raise RuntimeError("Duplicate receipt changed status again")
                    await request("foreign_owner_read", "GET", job_path, 404, principal=other)
                    await request("stale_preview_save", "PATCH", job_path, 409,
                                  json={"job_description": JOB + " Updated.", "preview_token": match["preview_token"]})
                    timeline = await request("timeline_read", "GET", job_path + "/timeline")
                    if sum(event.get("to_status") == "applied" for event in timeline) != 1:
                        raise RuntimeError("Receipt did not produce exactly one applied timeline event")
    if model_calls != samples + warmup:
        raise RuntimeError(f"Expected one résumé model call per journey, got {model_calls}")
    return {
        "samples": samples, "warmup": warmup, "concurrency": 1,
        "postgres_version": db.execute("SHOW server_version").fetchone()[0],
        "fixture_model_calls_per_journey": 1,
        "correctness_checks_per_scenario": {
            name: len(latencies[name])
            for name in ("receipt_replay", "foreign_owner_read", "stale_preview_save", "timeline_read")
        },
        "latency_ms": {
            stage: {"p50": percentile(sorted(values), .5), "p95": percentile(sorted(values), .95)}
            for stage, values in latencies.items()
        },
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dsn", required=True, help="Loopback PostgreSQL DSN for zoin_benchmark")
    parser.add_argument("--samples", type=int, default=50)
    parser.add_argument("--warmup", type=int, default=5)
    args = parser.parse_args()
    conninfo = conninfo_to_dict(args.dsn)
    if (conninfo.get("host") not in ("127.0.0.1", "localhost", "::1")
            or conninfo.get("hostaddr") not in (None, "127.0.0.1", "::1")
            or conninfo.get("dbname") != "zoin_benchmark"
            or "service" in conninfo):
        parser.error("Use a loopback connection to the disposable zoin_benchmark database")
    if args.samples < 1 or args.warmup < 0:
        parser.error("Specify positive samples and nonnegative warmup")
    with connect(args.dsn, autocommit=True) as db:
        print(json.dumps(asyncio.run(run(db, args.samples, args.warmup)), indent=2))


if __name__ == "__main__":
    main()
