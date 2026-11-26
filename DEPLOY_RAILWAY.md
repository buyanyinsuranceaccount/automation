# Deploying on Railway

Two services from this one repo: `backend` (FastAPI + Playwright) and `frontend` (Next.js).

## 1. Backend service

1. New Project -> Deploy from GitHub repo -> select this repo.
2. Service Settings -> **Root Directory**: `backend`.
3. Service Settings -> **Volumes** -> add a volume mounted at `/data`
   (keeps the SQLite database, uploads and Fidelity browser session).
4. Service Settings -> **Networking** -> Generate Domain (note the https URL).
5. Variables (use the **Variables** tab; never commit these):

| Variable | Value |
| --- | --- |
| `APP_ENV` | `production` |
| `APP_USERNAME` | login username for the app |
| `APP_PASSWORD` | strong password (do not leave `change-me`) |
| `JWT_SECRET` | long random string |
| `CORS_ORIGINS` | the frontend's https URL (set after step 2) |
| `OPENAI_API_KEY` | your OpenAI key |
| `OPENAI_MODEL` | `gpt-4o` |
| `FIDELITY_PORTAL_URL` | `https://insure.fidelityunited.ae/` |
| `FIDELITY_PORTAL_USERNAME` | portal username |
| `FIDELITY_PORTAL_PASSWORD` | portal password |
| `FIDELITY_PORTAL_LIVE_ENABLED` | `true` |
| `FIDELITY_VCC_LIVE_VERIFIED` | `false` (set to `true` only after the Buy/VCC steps are verified against the live portal in a supervised test) |
| `FIDELITY_PORTAL_REUSE_SESSION` | `true` |
| `LIVE_VIEW_ENABLED` | `true` to stream the server's Chromium into the app (headed on a virtual display); leave unset to keep headless |

`DATA_DIR=/data`, `PLAYWRIGHT_HEADLESS=true` and `CHROMIUM_NO_SANDBOX=1` are already set in the Dockerfile.

Check: open `https://<backend-domain>/health` -> `{"status":"ok", ...}`.

## 2. Frontend service

1. In the same project: New -> GitHub repo -> same repo.
2. Service Settings -> **Root Directory**: `frontend`.
3. Variables: `NEXT_PUBLIC_API_BASE_URL` = the backend's https URL (no trailing slash).
   This is read at build time, so redeploy the frontend if you change it.
4. Generate Domain, then put that URL into the backend's `CORS_ORIGINS`
   (comma-separate to allow several) and redeploy the backend.

## Notes

- By default the portal runs headless. With `LIVE_VIEW_ENABLED=true` Chromium runs on a virtual display and is shown live in the app (login required; single-use 30-second tickets, origin-checked, one viewer at a time). `CORS_ORIGINS` must contain the exact frontend URL. Uses more RAM/CPU.
- If the Fidelity portal blocks logins from the hosting provider's IP address,
  the live automation will fail there even though everything else works.
- Back up the volume before deleting the service.
