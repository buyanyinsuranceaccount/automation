"""
Run Fidelity Plan Details discovery against an authorized confirmed job.

Usage (from backend/):
  .\\.venv\\Scripts\\python.exe scripts\\run_plan_details_discovery.py [job_id]

Never selects a plan / submit / print / pay.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# Ensure backend package root is importable
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app.automation.browser.session import (
    BrowserSession,
    BrowserSessionConfig,
    browser_config_from_settings,
)
from app.automation.browser.windows_loop import run_playwright_coroutine
from app.automation.fidelity.case_prep import prepare_basic_info_case_values
from app.automation.fidelity.credentials import load_fidelity_portal_settings
from app.automation.fidelity.plan_details_discovery import run_plan_details_discovery
from app.config import get_settings
from app.db import SessionLocal, get_engine, reset_engine
from app.models import Job, ReviewStatus
from app.review_schema import ReviewPayload


DEFAULT_JOB = "89a9a044-20e4-4013-8dd6-b54080b5936f"


def main() -> int:
    job_id = (sys.argv[1] if len(sys.argv) > 1 else DEFAULT_JOB).strip()
    get_settings.cache_clear()
    reset_engine()
    get_engine()
    from app.db import SessionLocal as DBSession

    settings = get_settings()
    portal = load_fidelity_portal_settings(settings)

    if not portal.live_enabled:
        print("FIDELITY_PORTAL_LIVE_ENABLED is false — aborting")
        return 2
    if not portal.credentials_present:
        print("Fidelity credentials missing — aborting")
        return 2

    if DBSession is None:
        print("Database session not initialized")
        return 2
    db = DBSession()
    try:
        job = db.query(Job).filter(Job.id == job_id).one_or_none()
        if job is None or job.review is None:
            print(f"Job/review not found: {job_id}")
            return 2
        if job.review.status != ReviewStatus.confirmed:
            print(f"Review not confirmed: {job.review.status}")
            return 2
        payload = ReviewPayload.model_validate_json(job.review.payload_json)
        values = prepare_basic_info_case_values(payload)
        coverage = payload.additional.coverage_preference
    finally:
        db.close()

    print(
        f"Discovery job={job_id} coverage_preference={coverage!r} "
        f"missing_required={values.missing_required}"
    )
    if values.missing_required:
        print("Case incomplete — aborting without portal launch")
        return 3

    base = browser_config_from_settings(settings)
    # Respect settings; headed discovery keeps the window briefly after finish.
    cfg = BrowserSessionConfig(
        headless=base.headless,
        timeout_ms=base.timeout_ms,
        navigation_timeout_ms=base.navigation_timeout_ms,
        slow_mo_ms=base.slow_mo_ms,
        keep_open_ms=base.keep_open_ms if base.headless else max(base.keep_open_ms, 15_000),
        keep_open_until_closed=base.keep_open_until_closed,
        storage_state_path=base.storage_state_path,
        storage_state_save_path=base.storage_state_save_path,
    )

    async def _run():
        async with BrowserSession(cfg) as session:
            return await run_plan_details_discovery(
                session=session,
                portal=portal,
                values=values,
                coverage_preference=coverage,
            )

    result = run_playwright_coroutine(_run)
    out_dir = settings.browser_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / f"plan_details_discovery_{job_id[:8]}.json"
    payload_out = result.to_dict()
    out_path.write_text(json.dumps(payload_out, indent=2), encoding="utf-8")
    print(f"Wrote {out_path}")
    print(
        f"success={result.success} stopped_at={result.stopped_at} "
        f"next_clicked={result.next_clicked} "
        f"plan_details_reached={result.plan_details_reached}"
    )
    if result.errors:
        print("errors:", result.errors)
    if result.basic_info_blockers:
        print("blockers:", result.basic_info_blockers)
    if result.warnings:
        print("warnings:", result.warnings[:8])
    return 0 if result.success or result.plan_details_reached else 1


if __name__ == "__main__":
    raise SystemExit(main())
