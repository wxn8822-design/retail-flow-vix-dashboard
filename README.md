# Retail Flow & Volatility Monitor

Online-ready weekly dashboard tracking retail investor futures positioning (`ES`, `MES`, `NQ`, `MNQ` — CFTC TFF Nonreportable proxy) coupled with CBOE **VIX** / **VXN** volatility from FRED.

## Option 1: Simple HTTP Server + Built-in Weekly Auto-Updater

Zero Python dependencies — uses Python's standard library (`ThreadingHTTPServer` + background Friday scheduler):

```bash
python3 /home/antigravity/retail_flow_dashboard/server.py --port 8787
```

Endpoints:
- `GET /` — Interactive dashboard (auto-fetches `/api/data` and shows live update status + **Refresh** button)
- `GET /api/data` — Compact weekly JSON (`data_compact.json`)
- `GET /api/data/full` — Full weekly JSON (`data.json`)
- `GET /api/status` — Latest report date, last refresh status, and next scheduled Friday ET / Saturday Taiwan update
- `POST /api/refresh` — Trigger an immediate background refresh (rate-limited to once per 60s)
- `GET /healthz` — Container/uptime health check

Automatic schedule: **every Friday at 16:15 America/New_York** (DST-aware; Saturday 05:15 CST in winter / 04:15 CST in summer, after CFTC's 15:30 ET release). Also refreshes automatically on startup if data is missing or older than 8 days.

## Option 2: Docker (VPS / NAS / Railway / Fly.io / Render)

```bash
docker compose up -d --build
```

## Option 3: Free Permanent Public URL (GitHub Pages + GitHub Actions)

1. Push this folder to a GitHub repository.
2. Go to **Settings → Pages → Build and deployment → Source: GitHub Actions**.
3. Run the **Weekly CFTC & FRED Update** workflow (`.github/workflows/weekly-update.yml`). It runs automatically every Friday at `21:15 UTC`, updates `data.json`, `data_compact.json`, and `index.html`, commits the update, and publishes to your public `https://<user>.github.io/<repo>/` URL.

## Manual Refresh

```bash
python3 fetch_data.py --embed-html
```
