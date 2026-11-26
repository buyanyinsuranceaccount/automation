# AI Insurance Portal Automation (MVP)

Minimal full-stack MVP for uploading insurance documents ahead of OCR extraction and insurer portal automation (Fidelity United / Sukoon).

**Phase 0–2 (this release):** authentication, job creation, multi-document upload, private file storage, SQLite persistence, and OpenAI vision document extraction. Playwright automation is intentionally not included yet.

## Architecture

- **Frontend:** Next.js (TypeScript) + Tailwind CSS
- **Backend:** FastAPI (Python)
- **Database:** SQLite under a configurable `DATA_DIR` (mount as a volume in production)
- **Auth:** Basic username/password → JWT bearer token
- **Automation (later):** separate Playwright adapters per insurer; durable job execution to be introduced with automation

```
frontend/   → Vercel-ready UI
backend/    → FastAPI + SQLite + private uploads
```

## Prerequisites

- Node.js 20+
- Python 3.11+

## Setup

### 1. Backend

```bash
cd backend
python -m venv .venv

# Windows
.\.venv\Scripts\activate

# macOS / Linux
source .venv/bin/activate

pip install -r requirements.txt
copy .env.example .env   # Windows
# cp .env.example .env   # macOS / Linux
```

Edit `backend/.env` and set a strong `APP_PASSWORD`, `JWT_SECRET`, and `OPENAI_API_KEY`.
Optional: set `OPENAI_MODEL` (default `gpt-4o` for stronger document OCR).

### 2. Frontend

```bash
cd frontend
npm install
copy .env.example .env.local   # Windows
# cp .env.example .env.local   # macOS / Linux
```

## Run locally

Terminal 1 — API:

```bash
cd backend
.\.venv\Scripts\activate
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Terminal 2 — UI:

```bash
cd frontend
npm run dev
```

- UI: http://localhost:3000  
- API health: http://localhost:8000/health  
- Default login (from `.env`): `admin` / `change-me`

## Tests

```bash
cd backend
.\.venv\Scripts\activate
pytest -q
```

## Persistence for deployment

All durable state lives under `DATA_DIR` (default `backend/data`):

| Path | Contents |
|------|----------|
| `<DATA_DIR>/app.db` | SQLite database |
| `<DATA_DIR>/uploads/{job_id}/…` | Private files with randomized names |

On Railway (or similar), mount a persistent volume at `DATA_DIR` and set the env var accordingly. Do not rely on ephemeral container disk for production data.

## Security notes

- Never commit `.env` files or real credentials.
- Insurer portal credentials are not used in this phase and must never be exposed to the frontend.
- Application logs must not include passwords, cookies, raw page dumps, or customer PII.
- OTP / CAPTCHA handling (later) requires authorized human interaction.

## Insurance types

Choose one **before** uploading documents (stored on the job as `insurance_type`):

| Type | Documents | Fidelity plan |
|------|-----------|---------------|
| `renewal` — Renew My Own Vehicle Insurance | Emirates ID, driving licence, Mulkiya | Motor Third Party Liability |
| `buy_vcc` — Buy Insurance for a New or Used Car (VCC) | Emirates ID, driving licence, **VCC** (Mulkiya not needed) | Motor Comprehensive Non-High Value (automatic) |

Both share Upload → OCR → Review → Additional Information → Generate Quotation.
Heyaza, Used-specific and Name Change workflows are out of scope.

**Buy → VCC notes**

- Fidelity's *Custom Card Date* is the VCC **Declaration Date** (the date on the
  Declaration No. line), never the certificate header date. Card Number, Declaration
  Number and the dates are stored separately.
- *Emirates To Register* is a required operator-selected dropdown (never inferred).
  Dubai also needs the Driving Licence Traffic Code.
- A VCC quotation is expected to be a **referral**: the portal hides the premium and a
  referral is **never** submitted automatically. The run ends at Submit Quotation → Summary;
  payment and policy issuance are never performed.
- Live VCC portal runs are controlled by `FIDELITY_VCC_LIVE_VERIFIED` (backend/.env).
  The whole path was verified on the live portal: Buy → Individual → VCC, the VCC
  initial form, Basic Information, plan selection, **Submit Quotation on Plan Details**,
  and the Summary (quotation or referral). It is one-shot like Renewal: it clicks
  Submit Quotation on Plan Details and reads the Summary. It never clicks "Submit For Review/Referral", the referral
  dialog's Submit, payment or policy issuance.
- Collected in Additional Information for VCC: Emirates To Register, Date of First
  Registration, Valid insurance policy currently (Yes/No), Previous Policy Type, Years
  Without Claim, plus the Driving Licence issue date and place (from OCR). Vehicle
  Modified is applied only when you choose it. Brand New and Agency Type are set by
  the portal itself from the first registration date.

## Document categories

- `emirates_id`
- `driving_licence`
- `mulkiya_front`
- `mulkiya_back`
- `vcc` (Buy → VCC jobs only)
- `other`

Allowed file types: PDF, JPEG, PNG, WEBP, TIFF (max 10 MB each by default).

## API sketch (authenticated unless noted)

| Method | Path | Notes |
|--------|------|-------|
| `GET` | `/health` | Public |
| `POST` | `/api/auth/login` | Returns JWT |
| `POST` | `/api/jobs` | Create job |
| `GET` | `/api/jobs/{id}` | Job + documents metadata |
| `POST` | `/api/jobs/{id}/documents` | Multipart: `files`, `categories` |
| `POST` | `/api/jobs/{id}/extract` | OpenAI vision extraction → structured JSON |

## Out of scope (later phases)

- Editable review form for extracted fields
- Fidelity United / Sukoon Playwright automation
- Quotation capture and PDF return
- Azure Document Intelligence
