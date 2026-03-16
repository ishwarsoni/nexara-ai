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
4. Gemini planner (Vertex AI): multimodal planning/reasoning for next actions.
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

## Cloud Deployment

Backend deployed on Google Cloud Run.

Service URL:
https://agent-backend-356382675498.us-central1.run.app

Health Check:
https://agent-backend-356382675498.us-central1.run.app/health

UI Endpoint:
https://agent-backend-356382675498.us-central1.run.app/ui/

Deployment proof:

![Cloud Run Deployment](docs/cloud-run-deployment.png)

This screenshot shows the NEXARA backend running on Google Cloud Run.

## Tech Stack

1. Python
2. FastAPI
3. Playwright
4. Google Cloud Run
5. Vertex AI (Gemini)
6. JavaScript UI

## Repository Structure

- `nexara/backend/`: FastAPI app, agent loop, Gemini client, extraction and memory modules.
- `nexara/frontend/`: UI files (`index.html`, `app.js`).
- `nexara/infra/`: container and deployment manifests.
- `docs/`: deployment evidence screenshot(s).
- `requirements.txt`: Python dependencies.
- `cloudbuild.playwright.yaml`: Cloud Build pipeline.
- `start_demo.ps1`: local authenticated demo proxy helper.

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

Gemini authentication options:

1. Vertex AI mode (recommended on Google Cloud):
   - `USE_VERTEX_AI=true`
   - `GOOGLE_CLOUD_PROJECT=<your_project_id>` (or `VERTEX_AI_PROJECT`)
   - `VERTEX_AI_LOCATION=us-central1`
2. API key fallback mode:
   - `GEMINI_API_KEY=<your_api_key>`

## License

MIT
