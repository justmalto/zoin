"""Replay local mail sync and count human status changes against a labeled oracle."""

from dataclasses import dataclass
import json
from pathlib import Path
import sys
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "app"))

from services import mail_sync
from services.mail_workflow import run_mail_workflow


@dataclass(frozen=True)
class Case:
    name: str
    initial: str
    expected: str
    messages: tuple[str, ...]


CASES = (
    Case("explicit-receipt", "found", "applied", ("We received your application for {job_id}.",)),
    Case("thank-you-receipt", "found", "applied", ("Thank you for applying for {job_id}.",)),
    Case("submission-receipt", "found", "applied", ("Your application for {job_id} was submitted successfully.",)),
    Case("duplicate-receipt", "found", "applied", ("Thank you for taking the time to apply for {job_id}.",) * 2),
    Case("company-and-role-receipt", "found", "applied",
         ("{company} received your application for Data Engineer.",)),
    Case("invite-to-apply", "found", "found", ("{company} invites you to apply for Data Engineer.",)),
    Case("denied-receipt", "found", "found", ("Your application for {job_id} was not received.",)),
    Case("newsletter", "found", "found", ("{company} monthly newsletter for applicants.",)),
    Case("interview", "applied", "interview", ("Interview invitation for {job_id}.",)),
    Case("assessment", "applied", "assessment", ("Complete the assessment for {job_id}.",)),
    Case("rejection", "applied", "rejected", ("We will not proceed with your application for {job_id}.",)),
    Case("offer", "applied", "offer", ("We are extending an offer for {job_id}.",)),
)


def replay(workload):
    jobs = []
    mail = {}
    for index, case in enumerate(workload, 1):
        job = {
            "id": str(index), "status": case.initial, "company": f"Fixture Company {index}",
            "job_title": "Data Engineer", "job_id": f"ZOIN-FIXTURE-{index:03}",
        }
        if case.initial == "applied":
            job["receipt_confirmed_at"] = "2026-01-01T00:00:00Z"
        jobs.append(job)
        mail[job["id"]] = [
            {
                "uid": uid, "message_id": f"{index}-{template}", "sender": "jobs@example.invalid",
                "subject": "Synthetic inbox", "body_text": template.format(**job),
            }
            for uid, template in enumerate(case.messages, 1)
        ]

    records = {}

    def worker(action, **payload):
        if action == "jobs":
            return jobs
        if action == "record":
            records[payload["application_id"]] = payload
            return {}
        if action == "finish":
            return {}
        raise AssertionError(f"Unexpected worker operation: {action}")

    def fetcher(_email, _password, job, **_kwargs):
        return {"messages": mail[job["id"]], "has_more": False, "next_before_uid": None}

    def workflow(job, email, password, **kwargs):
        return run_mail_workflow(job, email, password, fetcher=fetcher, **kwargs)

    def replay_classifier(_job, messages):
        # Only Found-job receipt automation is evaluated. Lifecycle decisions
        # remain manual in both arms, regardless of any model suggestions.
        return []

    claim = {"state": "claimed", "run_id": "fixture", "email_address": "fixture@example.invalid", "ciphertext": ""}
    with (
        patch.object(mail_sync, "worker", side_effect=worker),
        patch.object(mail_sync, "decrypt_password", return_value=""),
        patch.object(mail_sync, "run_mail_workflow", side_effect=workflow),
        patch("services.mail_workflow.match_mail_for_job", side_effect=replay_classifier) as classifier,
    ):
        result = mail_sync.sync_account("fixture", claim=claim)

    if result["status"] != "success" or len(records) != len(jobs):
        raise RuntimeError("Local mail sync did not complete every fixture job")

    decisions = []
    for case, job in zip(workload, jobs, strict=True):
        matches = records[job["id"]]["matches"]
        valid_receipt = any(match["receipt_valid"] and match["suggested_status"] == "applied" for match in matches)
        # Reconstruct the receipt status transition from the worker payload.
        # The Supabase RPC is replaced by a local recorder in this benchmark.
        assisted = "applied" if case.initial == "found" and valid_receipt else case.initial
        decisions.append({
            "case": case.name, "initial_status": case.initial, "target_status": case.expected,
            "status_after_automation": assisted,
            "manual_baseline_edits": int(case.initial != case.expected),
            "assisted_manual_edits": int(assisted != case.expected),
            "incorrect_automatic_updates": int(assisted != case.initial and assisted != case.expected),
        })

    manual = sum(row["manual_baseline_edits"] for row in decisions)
    assisted = sum(row["assisted_manual_edits"] for row in decisions)
    return {
        "jobs": len(jobs), "manual_baseline_status_edits": manual, "assisted_manual_status_edits": assisted,
        "status_edits_avoided": manual - assisted,
        "status_edit_reduction_percent": round(100 * (manual - assisted) / manual, 1),
        "incorrect_automatic_updates": sum(row["incorrect_automatic_updates"] for row in decisions),
        "live_model_calls": 0, "replayed_classifier_calls": classifier.call_count,
        "decisions": decisions,
    }


def main():
    results = {
        "scope": "Synthetic replay of Zoin mail sync with the database and external providers substituted",
        "metric": "Human status edits required to reach labeled final tracker states",
        "scenarios": {
            "confirmation_only": replay(CASES[:8]),
            "mixed_lifecycle": replay(CASES),
        },
    }
    print(json.dumps(results, indent=2))
    return int(any(case["incorrect_automatic_updates"] for case in results["scenarios"].values()))


if __name__ == "__main__":
    raise SystemExit(main())
