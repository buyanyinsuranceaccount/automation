"""
Authorized live Submit Quotation → Summary → Print PDF for one explicit job.

Safety:
  - Requires BOTH --job-id and --approve-submit for that exact job id
  - Refuses if submit_quotation_done.json already exists
  - Never pays / issues / referrals
  - Stops safely if Print Documents checkboxes are uncertain

Usage (from backend/):
  .\\.venv\\Scripts\\python.exe scripts\\run_authorized_submit_print.py \\
      --job-id a971cb8b-c332-453d-b959-c142c6528584 --approve-submit
"""

from __future__ import annotations

import argparse
import json
import os
import sys
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

os.environ["PLAYWRIGHT_KEEP_OPEN_UNTIL_CLOSED"] = "false"
os.environ["PLAYWRIGHT_KEEP_OPEN_MS"] = "3000"
os.environ.setdefault("PLAYWRIGHT_HEADLESS", "false")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--job-id", required=True, help="Exact job UUID to submit")
    parser.add_argument(
        "--approve-submit",
        action="store_true",
        help="Explicit operator approval to click Submit Quotation for this job only",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="Resume from Plan Details / saved session when possible",
    )
    args = parser.parse_args()

    if not args.approve_submit:
        print("REFUSED: pass --approve-submit for this exact job to authorize Submit Quotation")
        return 2

    from app.automation.browser.session import BrowserSession, browser_config_from_settings
    from app.automation.browser.windows_loop import run_playwright_coroutine
    from app.automation.fidelity.case_prep import prepare_basic_info_case_values
    from app.automation.fidelity.credentials import load_fidelity_portal_settings
    from app.automation.fidelity.quotation_workflow import run_generate_quotation
    from app.config import get_settings
    from app.db import get_engine
    import app.db as dbmod
    from app.models import Job, ReviewStatus
    from app.review_schema import ReviewPayload

    get_settings.cache_clear()
    settings = get_settings()
    get_engine()
    db = dbmod.SessionLocal()

    job = db.query(Job).filter(Job.id == args.job_id).first()
    if job is None:
        print(f"ERROR: job not found: {args.job_id}")
        return 2
    if job.review is None or job.review.status != ReviewStatus.confirmed:
        print("ERROR: review must be confirmed")
        return 2

    portal = load_fidelity_portal_settings(settings)
    if not portal.live_enabled or not portal.credentials_present:
        print("ERROR: live portal disabled or credentials missing")
        return 2

    pdf_dir = settings.data_dir / "quotations" / job.id
    pdf_dir.mkdir(parents=True, exist_ok=True)
    marker = pdf_dir / "submit_quotation_done.json"
    if marker.is_file():
        print(f"REFUSED: submit already recorded for this job ({marker})")
        print(marker.read_text(encoding="utf-8")[:500])
        return 3

    payload = ReviewPayload.model_validate_json(job.review.payload_json)
    values = prepare_basic_info_case_values(payload)
    if values.missing_required and not args.resume:
        print("ERROR: missing required fields:", ", ".join(values.missing_required))
        return 2

    print(f"JOB={job.id}")
    print("MODE=authorized_submit_summary_print")
    print("acknowledge_submit_quotation=True")
    print(f"resume={bool(args.resume)}")
    print("APPROVAL=explicit --approve-submit for this job only")

    async def _run():
        cfg = replace(
            browser_config_from_settings(settings),
            keep_open_until_closed=False,
            keep_open_ms=3000,
            headless=False,
        )
        async with BrowserSession(cfg) as session:
            return await run_generate_quotation(
                session=session,
                portal=portal,
                values=values,
                job_id=job.id,
                pdf_dir=pdf_dir,
                plan_key="tpl",
                coverage_preference=payload.additional.coverage_preference,
                resume=bool(args.resume),
                acknowledge_submit_quotation=True,
                human_wait_ms=120_000,
            )

    result = run_playwright_coroutine(_run)
    db.close()

    out_path = settings.browser_dir / f"authorized_submit_print_{job.id[:8]}.json"
    out_path.write_text(
        json.dumps(result.to_sanitized_dict(), indent=2), encoding="utf-8"
    )

    print(f"RESULT_FILE={out_path}")
    print(f"success={result.success}")
    print(f"stopped_at={result.stopped_at}")
    print(f"stage={result.stage}")
    print(f"progress={result.progress}")
    print(f"submit_clicked={result.submit_clicked}")
    print(f"print_clicked={result.print_clicked}")
    print(f"payment_clicked={result.payment_clicked}")
    print(f"quotation_reference={result.quotation_reference}")
    print(f"quotation_status={result.quotation_status}")
    print(f"net_to_pay={result.net_to_pay}")
    print(f"summary_captured={result.summary_captured}")
    print(f"pdf_relative_path={result.pdf_relative_path}")
    print(f"print_doc_labels_found={result.print_doc_labels_found}")
    print(f"print_doc_labels_selected={result.print_doc_labels_selected}")
    print(f"human_action_required={result.human_action_required}")
    if result.blockers:
        print("blockers=")
        for b in result.blockers:
            print(f"  - {b}")
    if result.errors:
        print("errors=")
        for e in result.errors:
            print(f"  - {e}")
    if result.warnings:
        print("warnings=")
        for w in result.warnings[:12]:
            print(f"  - {w}")

    if result.payment_clicked:
        print("SAFETY_FAIL: payment was clicked")
        return 4
    return 0 if result.submit_clicked else 1


if __name__ == "__main__":
    raise SystemExit(main())
