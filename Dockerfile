FROM python:3.12-slim AS base

# Install system deps required by Playwright Chromium
RUN apt-get update && apt-get install -y --no-install-recommends \
    wget gnupg ca-certificates fonts-liberation libnss3 libatk-bridge2.0-0 \
    libdrm2 libxcomposite1 libxdamage1 libxrandr2 libgbm1 libasound2 \
    libpangocairo-1.0-0 libgtk-3-0 libxshmfence1 \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
RUN playwright install chromium && chmod -R 755 /ms-playwright

COPY nexara/ ./nexara/

ENV PORT=8080
EXPOSE 8080

RUN useradd -m appuser
USER appuser

CMD ["uvicorn", "nexara.backend.main:app", "--host", "0.0.0.0", "--port", "8080"]
