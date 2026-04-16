# RIGA Auto Options Web App - Render Fix

This package is flattened for Render so the service starts from the project root.

## Deploy on Render
- Root directory: leave blank
- Build command: `pip install -r requirements.txt`
- Start command: `gunicorn app:app`

## Health check
Open `/health` after deploy. It should return JSON.

## Notes
- `/` should load the UI.
- `/api/analyze?symbol=NIFTY` fetches NSE option-chain data on the backend.
- If `/` works but analyze fails, the app is running and the remaining issue is NSE blocking or temporary fetch failure.
