"""Emirates ID verification: MRZ check digits, ID number checksum, repeat reads.

Only these fields are touched: emirates_id_number, date_of_birth, id_expiry,
name_en, name_ar.

Order of trust:
1. The MRZ on the back of the card (ICAO TD1). Its check digits prove the
   date of birth, expiry and (via the composite digit) the ID number.
2. The printed ID number, accepted only when it has the 784 format and a valid
   Luhn check digit. The 9-digit "Card Number" can never pass.
3. Repeat reads with a majority vote for names and an unverified date of birth.

Values not proven by the MRZ are marked uncertain=True. Merge uses that only as
a tie-break, so an MRZ-verified value from another page wins.
"""

import difflib
import logging
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from itertools import cycle
from typing import Any

from pydantic import BaseModel

from app.extraction_schema import DocumentVisionExtraction, OptionalText

logger = logging.getLogger(__name__)

MAX_IDENTITY_READS = 3

IDENTITY_SYSTEM_PROMPT = (
    "You read a UAE Emirates ID card image (front and/or back). Copy values "
    "exactly as printed, character by character. Do not guess or shorten.\n"
    "- name_en: the FULL English name after 'Name:' on the FRONT, every part, "
    "never shortened.\n"
    "- name_ar: the FULL Arabic name after الاسم on the FRONT, every word, exact "
    "spelling.\n"
    "- Never take a name from the machine-readable lines on the back (they are "
    "cut short). If the front is not visible, name_en and name_ar are null.\n"
    "- emirates_id_number: the number beside 'ID Number' / رقم الهوية on the "
    "front: 15 digits starting with 784, printed as 784-YYYY-NNNNNNN-N. NEVER "
    "the 9-digit 'Card Number' on the back.\n"
    "- date_of_birth: exactly as printed after 'Date of Birth' (DD/MM/YYYY).\n"
    "- nationality: the English country name printed after 'Nationality:' on the "
    "FRONT (e.g. India), never the 3-letter code from the machine-readable lines.\n"
    "- side: 'front' if the image shows the card front (photo, Name:, ID Number), "
    "'back' if it shows only the back, 'both' if both sides are visible.\n"
    "- mrz_line1, mrz_line2, mrz_line3: the three machine-readable lines at the "
    "bottom of the back side, 30 characters each, including every '<'.\n"
    "Return null for anything not visible on these images."
)


class IdentityReadOut(BaseModel):
    name_en: str | None = None
    name_ar: str | None = None
    emirates_id_number: str | None = None
    date_of_birth: str | None = None
    nationality: str | None = None
    side: str | None = None
    mrz_line1: str | None = None
    mrz_line2: str | None = None
    mrz_line3: str | None = None


# --------------------------------------------------------------------- MRZ


def _mrz_char_value(ch: str) -> int:
    if ch.isdigit():
        return int(ch)
    if "A" <= ch <= "Z":
        return ord(ch) - 55
    if ch == "<":
        return 0
    raise ValueError(ch)


def mrz_check_digit(text: str) -> int:
    return sum(_mrz_char_value(c) * w for c, w in zip(text, cycle((7, 3, 1)))) % 10


def _clean_mrz_line(line: str | None) -> str | None:
    if not line:
        return None
    cleaned = re.sub(r"\s+", "", line).upper().replace("«", "<")
    return cleaned if len(cleaned) == 30 else None


def _check_ok(field: str, digit: str) -> bool:
    try:
        return digit.isdigit() and mrz_check_digit(field) == int(digit)
    except ValueError:
        return False


def _mrz_date(yymmdd: str, *, birth: bool) -> str | None:
    if not yymmdd.isdigit():
        return None
    yy, mm, dd = int(yymmdd[:2]), int(yymmdd[2:4]), int(yymmdd[4:6])
    if birth:
        year = 1900 + yy if yy > date.today().year % 100 else 2000 + yy
    else:
        year = 2000 + yy
    try:
        return date(year, mm, dd).isoformat()
    except ValueError:
        return None


@dataclass
class MrzData:
    emirates_id_number: str | None
    date_of_birth: str | None
    id_expiry: str | None
    nationality: str | None = None


# ICAO 3-letter codes for common UAE resident nationalities -> printed English name.
# Only used when no printed name was read; unknown codes are left as-is.
NATIONALITY_CODES: dict[str, str] = {
    "ARE": "United Arab Emirates", "IND": "India", "PAK": "Pakistan",
    "BGD": "Bangladesh", "PHL": "Philippines", "NPL": "Nepal", "LKA": "Sri Lanka",
    "EGY": "Egypt", "JOR": "Jordan", "SYR": "Syria", "LBN": "Lebanon",
    "SDN": "Sudan", "YEM": "Yemen", "IRN": "Iran", "IRQ": "Iraq",
    "SAU": "Saudi Arabia", "OMN": "Oman", "KWT": "Kuwait", "QAT": "Qatar",
    "BHR": "Bahrain", "PSE": "Palestine", "MAR": "Morocco", "TUN": "Tunisia",
    "DZA": "Algeria", "AFG": "Afghanistan", "CHN": "China", "IDN": "Indonesia",
    "GBR": "United Kingdom", "USA": "United States", "CAN": "Canada",
    "AUS": "Australia", "RUS": "Russia", "NGA": "Nigeria", "KEN": "Kenya",
    "ETH": "Ethiopia", "UGA": "Uganda", "ZAF": "South Africa", "TUR": "Turkey",
    "FRA": "France", "DEU": "Germany", "ITA": "Italy", "ESP": "Spain",
    "UKR": "Ukraine", "UZB": "Uzbekistan", "KAZ": "Kazakhstan",
}

_CODE_RE = re.compile(r"^[A-Z]{3}$")


def is_nationality_code(value: str | None) -> bool:
    return bool(value and _CODE_RE.match(value.strip()))


def nationality_name(value: str | None) -> str | None:
    """Printed name as-is; a known 3-letter code becomes its country name."""
    if not value or not value.strip():
        return None
    text = " ".join(value.split())
    if is_nationality_code(text):
        return NATIONALITY_CODES.get(text.upper(), text.upper())
    return text


def parse_td1_name(line3: str | None) -> str | None:
    """
    Name from the MRZ name line, e.g. GUPTA<<RAVISHANKAR<GUPTA<DURGA -> "GUPTA RAVISHANKAR GUPTA DURGA".
    The MRZ is cut to 30 characters, so this is never the full printed name.
    """
    line = _clean_mrz_line(line3)
    if not line or "<<" not in line:
        return None
    surname, _, given = line.partition("<<")
    parts = [surname.replace("<", " ").strip(), given.replace("<", " ").strip()]
    name = " ".join(p for p in parts if p)
    return name or None


def parse_td1_mrz(line1: str | None, line2: str | None) -> MrzData | None:
    """Parse ICAO TD1 lines 1 and 2. Each value is returned only if its check digit passes."""
    l1, l2 = _clean_mrz_line(line1), _clean_mrz_line(line2)
    if not l1 or not l2:
        return None
    dob = _mrz_date(l2[0:6], birth=True) if _check_ok(l2[0:6], l2[6]) else None
    expiry = _mrz_date(l2[8:14], birth=False) if _check_ok(l2[8:14], l2[14]) else None
    composite = l1[5:30] + l2[0:7] + l2[8:15] + l2[18:29]
    eid = None
    if _check_ok(l1[5:14], l1[14]) and _check_ok(composite, l2[29]):
        eid = normalize_emirates_id(l1[15:30])
    if not (dob or expiry or eid):
        return None
    code = l2[15:18]
    return MrzData(
        emirates_id_number=eid,
        date_of_birth=dob,
        id_expiry=expiry,
        nationality=code if _CODE_RE.match(code) else None,
    )


# -------------------------------------------------------- ID number checks


def _luhn_ok(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def normalize_emirates_id(value: str | None) -> str | None:
    """Return 784-YYYY-NNNNNNN-N when the value is a valid Emirates ID number, else None."""
    if not value:
        return None
    digits = re.sub(r"\D", "", value)
    if len(digits) != 15 or not digits.startswith("784") or not _luhn_ok(digits):
        return None
    return f"{digits[:3]}-{digits[3:7]}-{digits[7:14]}-{digits[14]}"


# ------------------------------------------------------------- vote helpers


def _norm_date(value: str | None) -> str | None:
    if not value:
        return None
    text = value.strip()
    m = re.fullmatch(r"(\d{4})-(\d{1,2})-(\d{1,2})", text)
    if m:
        y, mo, d = int(m[1]), int(m[2]), int(m[3])
    else:
        m = re.fullmatch(r"(\d{1,2})[/\-.](\d{1,2})[/\-.](\d{4})", text)
        if not m:
            return None
        d, mo, y = int(m[1]), int(m[2]), int(m[3])
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        return None


def _id_birth_year(eid: str | None) -> int | None:
    """Birth year encoded in a valid Emirates ID number (784-YYYY-...)."""
    normalized = normalize_emirates_id(eid)
    return int(normalized[4:8]) if normalized else None


# Arabic letter forms that OCR uses interchangeably for the same name.
_ARABIC_FOLD = str.maketrans({"ى": "ي", "ة": "ه", "أ": "ا", "إ": "ا", "آ": "ا", "ـ": None})
_ARABIC_MARKS = re.compile(r"[ً-ْٰ]")  # short vowels / diacritics


def _name_key(value: str | None) -> str | None:
    """Comparison key: ignores spaces, case, Arabic diacritics and letter-form variants."""
    if not value:
        return None
    key = _ARABIC_MARKS.sub("", value).translate(_ARABIC_FOLD)
    key = re.sub(r"\s+", "", key).casefold()
    return key or None


def drop_truncated_names(values: list[str | None]) -> list[str]:
    """Remove readings that are a cut-off start of a longer reading (e.g. MRZ names)."""
    keyed = [(_name_key(v), v) for v in values if v and _name_key(v)]
    keys = [k for k, _ in keyed]
    return [v for k, v in keyed if not any(o != k and o.startswith(k) for o in keys)]


def _pick_name(values: list[str | None]) -> tuple[str | None, bool]:
    """values[0] is the first extraction. Returns (name, agreed)."""
    complete = drop_truncated_names(values)
    if not complete:
        return None, False
    agreed = _vote(complete, _name_key)
    if agreed:
        return agreed, True
    if values[0] and values[0] in complete:
        return values[0], False
    return max(complete, key=lambda v: len(_name_key(v) or "")), False


def consensus_text(values: list[str | None]) -> tuple[str | None, bool]:
    """
    Character-level consensus across repeated reads of one printed text.

    1. Take the reading closest to all the others (the medoid).
    2. For every place where the other readings differ from it, apply the edit
       only if at least a majority of readings propose the same edit.

    Returns (text, resolved). resolved is False only when no majority supports
    any version, i.e. the reads genuinely cannot agree.
    """
    texts = [" ".join(v.split()) for v in values if v and v.strip()]
    if not texts:
        return None, False
    if len(set(texts)) == 1:
        return texts[0], True
    majority = len(texts) // 2 + 1

    def similarity(a: str, b: str) -> float:
        return difflib.SequenceMatcher(None, a, b).ratio()

    medoid = max(texts, key=lambda t: sum(similarity(t, o) for o in texts))
    votes: Counter = Counter()
    for other in texts:
        if other == medoid:
            continue
        matcher = difflib.SequenceMatcher(None, medoid, other, autojunk=False)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag != "equal":
                votes[(i1, i2, other[j1:j2])] += 1

    # An edit is accepted when a majority of all readings (medoid included) agree on it.
    # The medoid already supports its own text, so the other readings must supply the votes.
    accepted = [edit for edit, n in votes.items() if n >= majority]
    if not accepted:
        same = sum(1 for t in texts if t == medoid)
        return medoid, same >= majority

    # Apply accepted edits right-to-left so earlier offsets stay valid.
    text = medoid
    used_ranges: list[tuple[int, int]] = []
    for i1, i2, replacement in sorted(accepted, key=lambda e: e[0], reverse=True):
        if any(not (i2 <= a or i1 >= b) for a, b in used_ranges):
            continue
        text = text[:i1] + replacement + text[i2:]
        used_ranges.append((i1, i2))
    return text, True


def _vote(values: list[str | None], key) -> str | None:
    """Value whose key at least two readings share (display = most common spelling)."""
    keyed = [(key(v), v) for v in values if v and key(v)]
    if not keyed:
        return None
    top_key, count = Counter(k for k, _ in keyed).most_common(1)[0]
    if count < 2:
        return None
    spellings = Counter(" ".join(v.split()) for k, v in keyed if k == top_key)
    return spellings.most_common(1)[0][0]


# ------------------------------------------------------------------ refine


def _read_identity(client: Any, model: str, images: list) -> IdentityReadOut | None:
    content: list[dict] = [{"type": "text", "text": "Read the Emirates ID values."}]
    for image in images:
        content.append(
            {"type": "image_url", "image_url": {"url": image.data_url, "detail": "high"}}
        )
    completion = client.beta.chat.completions.parse(
        model=model,
        messages=[
            {"role": "system", "content": IDENTITY_SYSTEM_PROMPT},
            {"role": "user", "content": content},
        ],
        response_format=IdentityReadOut,
    )
    return completion.choices[0].message.parsed


def _names_settled(first: DocumentVisionExtraction, reads: list[IdentityReadOut]) -> bool:
    for field in ("name_en", "name_ar"):
        values = [getattr(first, field).value] + [getattr(r, field) for r in reads]
        if any(values) and _vote(drop_truncated_names(values), _name_key) is None:
            return False
    return True


def apply_identity_reads(
    parsed: DocumentVisionExtraction, reads: list[IdentityReadOut]
) -> DocumentVisionExtraction:
    """Pure step: combine the first extraction with extra reads. Testable without a client."""
    parsed = parsed.model_copy(deep=True)
    mrz: MrzData | None = None
    for r in reads:
        mrz = parse_td1_mrz(r.mrz_line1, r.mrz_line2)
        if mrz:
            break

    # Emirates ID number: MRZ, else a printed value that passes format + Luhn.
    if mrz and mrz.emirates_id_number:
        parsed.emirates_id_number = OptionalText(value=mrz.emirates_id_number, uncertain=False)
    else:
        printed = [normalize_emirates_id(parsed.emirates_id_number.value)] + [
            normalize_emirates_id(r.emirates_id_number) for r in reads
        ]
        valid = [v for v in printed if v]
        chosen = Counter(valid).most_common(1)[0][0] if valid else None
        parsed.emirates_id_number = OptionalText(value=chosen, uncertain=True)

    # Date of birth: MRZ, else majority of readings, else the first reading.
    if mrz and mrz.date_of_birth:
        parsed.date_of_birth = OptionalText(value=mrz.date_of_birth, uncertain=False)
    else:
        # The ID number carries the birth year (digits 4-7), so a date of birth
        # from another year is rejected rather than guessed.
        id_year = _id_birth_year(parsed.emirates_id_number.value)
        dobs = [parsed.date_of_birth.value] + [r.date_of_birth for r in reads]
        if id_year is not None:
            dobs = [v for v in dobs if (_norm_date(v) or "")[:4] == str(id_year)]
        agreed = _vote(dobs, _norm_date)
        if agreed:
            parsed.date_of_birth = OptionalText(value=_norm_date(agreed), uncertain=True)
        elif id_year is None and parsed.date_of_birth.value:
            parsed.date_of_birth = OptionalText(
                value=parsed.date_of_birth.value, uncertain=True
            )
        elif dobs and _norm_date(dobs[0]):
            parsed.date_of_birth = OptionalText(value=_norm_date(dobs[0]), uncertain=True)
        else:
            logger.warning("Date of birth matches no reading consistent with the Emirates ID")
            parsed.date_of_birth = OptionalText(value=None, uncertain=False)

    if mrz and mrz.id_expiry:
        parsed.id_expiry = OptionalText(value=mrz.id_expiry, uncertain=False)

    # Nationality: the printed name from the front wins over any 3-letter code.
    readings = [parsed.nationality.value] + [r.nationality for r in reads]
    printed = [v for v in readings if v and v.strip() and not is_nationality_code(v)]
    if printed:
        agreed = _vote(printed, _name_key)
        chosen = agreed or printed[0]
        parsed.nationality = OptionalText(value=" ".join(chosen.split()), uncertain=not agreed)
    else:
        code = next((v for v in readings if is_nationality_code(v)), None) or (
            mrz.nationality if mrz else None
        )
        if code:
            parsed.nationality = OptionalText(value=nationality_name(code), uncertain=True)

    # Names (front-side printed text is the only verified source):
    # 1. Front readings exist: use the printed name they agree on. Upload order
    #    and MRZ text never influence it. Disagreement stays uncertain.
    # 2. No front reading (back only): prefill the MRZ name, flagged uncertain
    #    so the operator must confirm or correct it. Nothing is expanded.
    front_reads = [r for r in reads if (r.side or "").lower() in ("front", "both")]
    if front_reads:
        for field in ("name_en", "name_ar"):
            values = [getattr(r, field) for r in front_reads]
            text, resolved = consensus_text(values)
            if not resolved:
                # Same name in different letter forms (e.g. ى / ي) counts as agreement.
                agreed = _vote(values, _name_key)
                if agreed:
                    text, resolved = agreed, True
            if text:
                setattr(parsed, field, OptionalText(value=text, uncertain=not resolved))
            else:
                # Front read gave no name: whatever came before is unverified.
                current = getattr(parsed, field)
                setattr(parsed, field, OptionalText(value=current.value, uncertain=True))
    else:
        mrz_name = next((n for n in (parse_td1_name(r.mrz_line3) for r in reads) if n), None)
        name_en_value = mrz_name or parsed.name_en.value
        parsed.name_en = OptionalText(value=name_en_value, uncertain=True)
        if any((r.side or "").lower() == "back" for r in reads):
            # The back of the card has no Arabic name: anything read here is noise.
            parsed.name_ar = OptionalText()
        else:
            # Side unknown: keep only as an unverified value.
            parsed.name_ar = OptionalText(value=parsed.name_ar.value, uncertain=True)
    return parsed


def refine_emirates_id(
    client: Any,
    model: str,
    images: list,
    parsed: DocumentVisionExtraction,
) -> DocumentVisionExtraction:
    """Run up to MAX_IDENTITY_READS extra reads, then verify. Never raises."""
    reads: list[IdentityReadOut] = []
    for i in range(MAX_IDENTITY_READS):
        if i >= 2 and _names_settled(parsed, reads):
            break
        try:
            r = _read_identity(client, model, images)
        except Exception:  # noqa: BLE001
            logger.warning("Emirates ID re-read failed; using readings so far")
            break
        if r is not None:
            reads.append(r)
    try:
        return apply_identity_reads(parsed, reads)
    except Exception:  # noqa: BLE001
        logger.warning("Emirates ID verification failed; keeping first extraction")
        return parsed
