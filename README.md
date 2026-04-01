# NEXARA

Autonomous Web Intelligence Agent powered by Gemini and Playwright.

Repository: https://github.com/ishwarsoni/nexara-ai
Maintainer: ishwarsoni

## Problem

Traditional web scraping is brittle because fixed selectors break whenever websites change layout, rendering, or interaction flow. Static scrapers also struggle with dynamic content, pagination, and multi-step UI workflows.

## Solution

NEXARA uses an AI web agent that interprets the page context and chooses actions step-by-step. Instead of relying only on hardcoded selectors, it observes the page, plans with Gemini, executes actions in a real browser via Playwright, and extracts structured results.

## How It Works

Agent loop:
Observe → Plan → Reflect → Act → Verify.

1. Observe: capture screenshot + cleaned DOM.
2. Plan: Gemini proposes the next best action.
3. Reflect: safety/goal-alignment checks validate the plan.
4. Act: execute with Playwright (`CLICK`, `TYPE`, `SCROLL`, `EXTRACT`).
5. Verify: confirm the page changed or extraction succeeded.

## Architecture

NEXARA consists of the following components:

1. User UI: browser-based interface at `/ui` to set target URL and goal, run the agent, and download outputs.
2. FastAPI backend: task lifecycle, API routes, and orchestration.
3. Agent controller: core decision loop and safety guards.
4. Gemini planner (API key): multimodal planning/reasoning for next actions.
5. Playwright browser automation: real browser interaction and observation.
6. Extraction engine: converts extracted rows to JSON/CSV/PDF.

## Demo

Use this quick demo scenario:

Target URL:
https://quotes.toscrape.com

Goal:
Extract the first 5 quotes and authors

How to run demo:

1. Open `/ui`.
2. Enter target URL and goal above.
3. Click `RUN AGENT`.
4. Confirm extracted rows in the table.
5. Download PDF/CSV via `/results` options.

Example prompts:

1. Extract the first 5 quotes and authors.
2. Extract product title, price, and availability from this page.
3. Extract top 10 news links with title and URL.

## Deployment

This repository is now configured for local/self-hosted usage.

## Tech Stack

1. Python
2. FastAPI
3. Playwright
4. Gemini API
5. JavaScript UI

## Repository Structure

- `nexara/backend/`: FastAPI app, agent loop, Gemini client, extraction and memory modules.
- `nexara/frontend/`: UI files (`index.html`, `app.js`).
- `nexara/infra/`: local/container manifests.
- `docs/`: architecture and project docs.
- `requirements.txt`: Python dependencies.
- `start_local_free.ps1`: local launcher script.

## Setup Instructions

0. Clone the repository.
1. Create and activate virtual environment.
2. Install dependencies.
3. Install Playwright Chromium.
4. Configure Gemini auth.
5. Start server.

Commands:

```bash
git clone https://github.com/ishwarsoni/nexara-ai.git
cd nexara-ai
pip install -r requirements.txt
playwright install chromium
uvicorn nexara.backend.main:app --reload --port 8000
```

Gemini authentication:

1. API key mode:
   - `GEMINI_API_KEY=<your_api_key>`

## Zero-Cost Local Run (No Cloud)

Run everything on your own machine to avoid cloud billing.

PowerShell:

```powershell
.\start_local_free.ps1 -InstallDeps -InstallBrowser -GeminiApiKey "YOUR_KEY"
```

Then open:

1. http://localhost:8000/ui/
2. http://localhost:8000/health

Notes:

1. `start_local_free.ps1` runs the backend locally.

## Localhost Testing

The backend was smoke-tested on localhost with these checks:

1. `GET /health` returned `200` with `{"status":"ok"}`.
2. `GET /ui/` returned `200` and loaded the UI.
3. `POST /start_task` returned `200` and created a valid `task_id`.

Quick PowerShell API check:

```powershell
$body = @{ url = 'https://quotes.toscrape.com'; goal = 'Extract first 2 quotes and authors' } | ConvertTo-Json
Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/start_task" -ContentType "application/json" -Body $body
```

Note:

1. Full end-to-end extraction (`/run_all`) requires a valid `GEMINI_API_KEY`.

## Optional Future Hosting

If you deploy later, see:

1. `docs/future-hosting-options.md`

## License

MIT
