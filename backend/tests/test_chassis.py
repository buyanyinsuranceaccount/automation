from types import SimpleNamespace

from app.extraction_schema import OptionalText
from app.services.chassis import (
    ChassisReadOut,
    is_valid_vin_format,
    normalize_chassis,
    pick_chassis,
    refine_chassis_number,
)

FIRST_READ = "JTMDP4EVXFD162201"  # misread: P instead of F
CORRECT = "JTMDF4EVXFD162201"


def test_normalize_and_format():
    assert normalize_chassis(" jtmd f4 evx-fd162201 ") == CORRECT
    assert normalize_chassis(None) is None
    assert is_valid_vin_format(CORRECT)
    assert not is_valid_vin_format("JTMDI4EVXFD162201")  # contains I
    assert not is_valid_vin_format("JTMDF4EVXFD16220")  # 16 characters


def test_all_reads_agree_unchanged():
    assert pick_chassis([CORRECT, CORRECT, CORRECT]) == (CORRECT, False)


def test_majority_fixes_single_misread():
    assert pick_chassis([FIRST_READ, CORRECT, CORRECT]) == (CORRECT, False)


def test_no_agreement_keeps_first_and_flags():
    assert pick_chassis([FIRST_READ, CORRECT, "JTMDF4EVXFD162200"]) == (FIRST_READ, True)


def test_invalid_first_prefers_valid_read_and_flags():
    assert pick_chassis(["JTMDI4EVXFD162201", CORRECT]) == (CORRECT, True)


def test_no_first_read_returns_none():
    assert pick_chassis([None, CORRECT]) == (None, False)


class _FakeClient:
    def __init__(self, answers):
        self._answers = list(answers)
        self.beta = SimpleNamespace(chat=SimpleNamespace(completions=self))

    def parse(self, **_kwargs):
        answer = self._answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        msg = SimpleNamespace(parsed=ChassisReadOut(chassis=answer))
        return SimpleNamespace(choices=[SimpleNamespace(message=msg)])


def test_refine_uses_extra_reads_and_keeps_other_fields_untouched():
    first = OptionalText(value=FIRST_READ, uncertain=False)
    out = refine_chassis_number(_FakeClient([CORRECT, CORRECT]), "m", [], first)
    assert out.value == CORRECT and out.uncertain is False
    assert first.value == FIRST_READ  # input not mutated


def test_agreed_reads_clear_the_models_own_uncertain_flag():
    first = OptionalText(value=FIRST_READ, uncertain=True)
    out = refine_chassis_number(_FakeClient([CORRECT, CORRECT]), "m", [], first)
    assert out.value == CORRECT and out.uncertain is False


def test_refine_failure_keeps_first_reading():
    first = OptionalText(value=FIRST_READ, uncertain=False)
    out = refine_chassis_number(_FakeClient([RuntimeError("boom")]), "m", [], first)
    assert out.value == FIRST_READ
    assert out.uncertain is True


def test_refine_skips_when_no_first_chassis():
    empty = OptionalText(value=None, uncertain=False)
    client = _FakeClient([])
    assert refine_chassis_number(client, "m", [], empty) is empty
