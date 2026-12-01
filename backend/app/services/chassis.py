"""Chassis (VIN) re-read and majority vote.

Only the chassis_number field is touched. When the first extraction finds a
chassis, two extra chassis-only reads run on the same image. A value needs at
least two agreeing reads to be accepted over the first reading. Otherwise the
first reading is kept and flagged uncertain.
"""

import logging
import re
from collections import Counter
from typing import Any

from pydantic import BaseModel

from app.extraction_schema import OptionalText

logger = logging.getLogger(__name__)

# 17 characters, no I, O or Q (standard VIN alphabet).
_VIN_RE = re.compile(r"^[A-HJ-NPR-Z0-9]{17}$")
# Extra reads run only until two valid readings agree, up to this cap.
MAX_EXTRA_CHASSIS_READS = 4

CHASSIS_SYSTEM_PROMPT = (
    "You read one value from a UAE vehicle document image: the chassis number "
    "(VIN), printed beside 'Chassis No.' or رقم القاعدة. Copy it exactly, "
    "character by character. Do not guess. Look-alike pairs to check carefully: "
    "F and P, 8 and B, 0 and O, 5 and S, 1 and I. Return null if it is not "
    "clearly readable."
)


class ChassisReadOut(BaseModel):
    chassis: str | None = None


def normalize_chassis(value: str | None) -> str | None:
    if not value:
        return None
    cleaned = re.sub(r"[\s\-]", "", str(value)).upper()
    return cleaned or None


def is_valid_vin_format(value: str | None) -> bool:
    return bool(value and _VIN_RE.match(value))


def pick_chassis(reads: list[str | None]) -> tuple[str | None, bool]:
    """
    reads[0] is the first extraction; the rest are extra chassis-only reads.
    Returns (value, uncertain).
    """
    cleaned = [normalize_chassis(r) for r in reads]
    if not cleaned[0]:
        return None, False
    valid = [r for r in cleaned if is_valid_vin_format(r)]
    if not valid:
        return cleaned[0], True
    top, count = Counter(valid).most_common(1)[0]
    if count >= 2:
        return top, False
    if is_valid_vin_format(cleaned[0]):
        return cleaned[0], True
    return valid[0], True


def _has_agreement(reads: list[str | None]) -> bool:
    valid = [r for r in (normalize_chassis(x) for x in reads) if is_valid_vin_format(r)]
    return bool(valid) and Counter(valid).most_common(1)[0][1] >= 2


def refine_chassis_number(
    client: Any,
    model: str,
    images: list,
    first: OptionalText,
) -> OptionalText:
    """
    Return the chassis OptionalText after extra reads. Only chassis_number is
    changed. The model's own uncertain flag on the first read is ignored once
    two valid readings agree, so an agreed value is not shown as uncertain.
    """
    main = normalize_chassis(first.value)
    if not main:
        return first

    reads: list[str | None] = [main]
    content: list[dict] = [{"type": "text", "text": "Read the chassis number only."}]
    for image in images:
        content.append(
            {"type": "image_url", "image_url": {"url": image.data_url, "detail": "high"}}
        )
    for _ in range(MAX_EXTRA_CHASSIS_READS):
        if _has_agreement(reads):
            break
        try:
            completion = client.beta.chat.completions.parse(
                model=model,
                messages=[
                    {"role": "system", "content": CHASSIS_SYSTEM_PROMPT},
                    {"role": "user", "content": content},
                ],
                response_format=ChassisReadOut,
            )
            parsed = completion.choices[0].message.parsed
            reads.append(parsed.chassis if parsed is not None else None)
        except Exception:  # noqa: BLE001
            logger.warning("Chassis re-read failed; keeping the first reading")
            break

    value, uncertain = pick_chassis(reads)
    return OptionalText(value=value, uncertain=uncertain)
