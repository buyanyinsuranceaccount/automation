from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from app.models import DocumentCategory as DC
from app.models import InsuranceType
from app.services.automation import require_uploaded_documents


def _job(insurance_type, *categories):
    return SimpleNamespace(
        insurance_type=insurance_type,
        documents=[SimpleNamespace(category=c) for c in categories],
    )


def test_renewal_needs_emirates_id_licence_and_mulkiya():
    job = _job(InsuranceType.renewal, DC.emirates_id)
    with pytest.raises(HTTPException) as exc:
        require_uploaded_documents(job)
    assert exc.value.status_code == 400
    assert "driving licence" in exc.value.detail
    assert "mulkiya" in exc.value.detail
    assert "emirates id" not in exc.value.detail


def test_renewal_passes_with_all_three_documents():
    require_uploaded_documents(
        _job(InsuranceType.renewal, DC.emirates_id, DC.driving_licence, DC.mulkiya)
    )


def test_mulkiya_front_or_back_satisfies_mulkiya_requirement():
    require_uploaded_documents(
        _job(InsuranceType.renewal, DC.emirates_id, DC.driving_licence, DC.mulkiya_back)
    )


def test_buy_vcc_needs_vcc_not_mulkiya():
    with pytest.raises(HTTPException) as exc:
        require_uploaded_documents(
            _job(InsuranceType.buy_vcc, DC.emirates_id, DC.driving_licence)
        )
    assert "vcc" in exc.value.detail
    require_uploaded_documents(
        _job(InsuranceType.buy_vcc, DC.emirates_id, DC.driving_licence, DC.vcc)
    )
