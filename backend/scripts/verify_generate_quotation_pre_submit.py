"""
Authorized Generate Quotation verification — stops BEFORE Submit Quotation.

Usage (from backend/):
  .\\.venv\\Scripts\\python.exe scripts\\verify_generate_quotation_pre_submit.py [job_id]

Safety:
  - acknowledge_submit_quotation is hard-coded False
  - never prints, pays, or issues
  - overrides PLAYWRIGHT_KEEP_OPEN_* so the script can finish without hanging
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Must set before Settings cache — keep Chromium from blocking script exit.
os.environ["PLAYWRIGHT_KEEP_OPEN_UNTIL_CLOSED"] = "false"
os.environ["PLAYWRIGHT_KEEP_OPEN_MS"] = "3000"
os.environ.setdefault("PLAYWRIGHT_HEADLESS", "false")


def main() -> int:
    from app.automation.browser.windows_loop import run_playwright_coroutine
    from app.automation.fidelity.case_prep import prepare_basic_info_case_values
    from app.automation.fidelity.credentials import load_fidelity_portal_settings
    from app.automation.fidelity.quotation_workflow import run_generate_quotation
    from app.automation.fidelity.runtime import FidelityBrowserFoundation
    from app.config import get_settings
    from app.db import get_engine
    import app.db as dbmod
    from app.models import Job, ReviewStatus
    from app.review_schema import ReviewPayload

    get_settings.cache_clear()
    settings = get_settings()
    get_engine()
    db = dbmod.SessionLocal()

    job_id = (sys.argv[1] if len(sys.argv) > 1 else "").strip()
    if not job_id:
        candidates = db.query(Job).order_by(Job.updated_at.desc()).limit(30).all()
        job = next(
            (
                j
                for j in candidates
                if j.review is not None and j.review.status == ReviewStatus.confirmed
            ),
            None,
        )
    else:
        job = db.query(Job).filter(Job.id == job_id).first()

    if job is None:
        print("ERROR: no confirmed job found")
        return 2
    if job.review is None or job.review.status != ReviewStatus.confirmed:
        print(f"ERROR: job {job.id} review is not confirmed")
        return 2

    portal = load_fidelity_portal_settings()
    if not portal.live_enabled or not portal.credentials_present:
        print("ERROR: live portal disabled or credentials missing")
        return 2

    payload = ReviewPayload.model_validate_json(job.review.payload_json)
    values = prepare_basic_info_case_values(payload)
    if values.missing_required:
        print("ERROR: missing required fields:", ", ".join(values.missing_required))
        return 2

    pdf_dir = settings.data_dir / "quotations" / job.id
    pdf_dir.mkdir(parents=True, exist_ok=True)

    print(f"JOB={job.id}")
    print("MODE=generate_quotation stop_before_submit")
    print("acknowledge_submit_quotation=False")
    print(f"portal_live={portal.live_enabled}")

    async def _run():
        foundation = FidelityBrowserFoundation()
        async with foundation.create_session() as session:
            return await run_generate_quotation(
                session=session,
                portal=portal,
                values=values,
                job_id=job.id,
                pdf_dir=pdf_dir,
                plan_key=None,
                coverage_preference=payload.additional.coverage_preference,
                resume=False,
                acknowledge_submit_quotation=False,
                human_wait_ms=90_000,
            )

    result = run_playwright_coroutine(_run)
    db.close()

    out_dir = settings.browser_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"generate_quotation_pre_submit_{job.id[:8]}.json"
    payload_out = result.to_sanitized_dict()
    out_path.write_text(json.dumps(payload_out, indent=2), encoding="utf-8")

    print(f"RESULT_FILE={out_path}")
    print(f"success={result.success}")
    print(f"stopped_at={result.stopped_at}")
    print(f"stage={result.stage}")
    print(f"progress={result.progress}")
    print(f"session_reused={result.session_reused}")
    print(f"plan_selected={result.plan_selected}")
    print(f"additional_details_reached={result.additional_details_reached}")
    print(f"returned_to_plan_details={result.returned_to_plan_details}")
    print(f"net_to_pay={result.net_to_pay}")
    print(f"awaiting_submit_approval={result.awaiting_submit_approval}")
    print(f"submit_clicked={result.submit_clicked}")
    print(f"print_clicked={result.print_clicked}")
    print(f"payment_clicked={result.payment_clicked}")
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
        for w in result.warnings[:10]:
            print(f"  - {w}")

    if result.submit_clicked or result.print_clicked or result.payment_clicked:
        print("SAFETY_FAIL: submit/print/pay was clicked during pre-submit verification")
        return 3
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
