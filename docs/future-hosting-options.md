# Future Hosting Options (Optional)

This project is currently configured for local execution.
Use this page later if you decide to deploy.

## Common Prerequisites

1. Ensure the app runs locally first.
2. Keep `GEMINI_API_KEY` as a platform secret, never hardcoded.
3. Expose the service on `0.0.0.0` and `PORT` provided by the platform.
4. Keep health endpoint as `/health`.

## Option 1: Render

1. Create a new Web Service from this repository.
2. Runtime: Docker (recommended) or Python.
3. Build command (Python mode):
   - `pip install -r requirements.txt`
   - `playwright install chromium`
4. Start command:
   - `uvicorn nexara.backend.main:app --host 0.0.0.0 --port $PORT`
5. Add secret env var:
   - `GEMINI_API_KEY`

Notes:
1. Docker mode is more stable for Playwright dependencies.
2. Free plans may sleep and cold-start slowly.

## Option 2: Railway

1. Create a new project from GitHub repository.
2. Use Docker deployment for reliable Playwright system libs.
3. Set service variables:
   - `GEMINI_API_KEY`
4. Ensure startup command listens on `PORT`.

Notes:
1. Verify memory limits for Chromium workloads.
2. Keep browser concurrency low for budget plans.

## Option 3: Fly.io

1. Initialize app with Fly CLI.
2. Build using Dockerfile from this repository.
3. Set secret:
   - `GEMINI_API_KEY`
4. Expose internal port used by app (default `8080` in Dockerfile).

Notes:
1. Choose a region close to your users.
2. Start with one small machine and scale later.

## Minimal Production Safety Checklist

1. Add request timeout and rate limits at edge/proxy layer.
2. Limit concurrent browser sessions.
3. Log errors without secrets.
4. Add basic uptime monitoring on `/health`.
5. Set monthly budget alerts in your hosting provider.

## Current Recommendation

Keep running local with:

- `start_local_free.ps1`

Only move to hosted deployment when you need stable public uptime.
