#!/usr/bin/env python3
"""
Lightweight, zero-dependency HTTP server for the Retail Flow & Volatility Monitor.

Features:
  - Serves the interactive dashboard on / (index.html)
  - Live JSON API:
      GET  /api/data       -> compact columnar dataset (data_compact.json)
      GET  /api/data/full  -> full object dataset (data.json)
      GET  /api/status     -> freshness, last/next refresh timestamps, errors
      POST /api/refresh    -> trigger background data refresh (rate-limited)
      GET  /healthz        -> simple health check for hosts/containers
  - Automatic weekly scheduler thread: runs fetch_data.py every Friday at
    16:15 America/New_York (after CFTC's 15:30 ET COT release, DST-aware).
    Also refreshes on startup if data files are missing or >7 days stale.

Usage:
  python3 server.py [--host 0.0.0.0] [--port 8787]
  PORT=8080 python3 server.py
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import threading
import time
from datetime import datetime, timedelta, timezone
from http import HTTPStatus
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

BASE_DIR = Path(__file__).resolve().parent
INDEX_PATH = BASE_DIR / "index.html"
DATA_COMPACT_PATH = BASE_DIR / "data_compact.json"
DATA_FULL_PATH = BASE_DIR / "data.json"
FETCH_SCRIPT = BASE_DIR / "fetch_data.py"
STATUS_PATH = BASE_DIR / "status.json"

ET_TZ = ZoneInfo("America/New_York")
TPE_TZ = ZoneInfo("Asia/Taipei")

# Schedule: Every Friday at 16:15 America/New_York (45 min after 15:30 ET CFTC release)
SCHEDULE_WEEKDAY = 4  # Monday=0 ... Friday=4
SCHEDULE_HOUR = 16
SCHEDULE_MINUTE = 15
MIN_MANUAL_REFRESH_GAP_SEC = 60


def next_scheduled_run(now_utc: Optional[datetime] = None) -> datetime:
    """Return the next Friday 16:15 America/New_York timestamp in UTC."""
    now = (now_utc or datetime.now(timezone.utc)).astimezone(ET_TZ)
    days_ahead = (SCHEDULE_WEEKDAY - now.weekday()) % 7
    candidate = now.replace(hour=SCHEDULE_HOUR, minute=SCHEDULE_MINUTE, second=0, microsecond=0) + timedelta(days=days_ahead)
    if candidate <= now:
        candidate += timedelta(days=7)
    return candidate.astimezone(timezone.utc)


class RefreshState:
    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.in_progress = False
        self.last_refresh_utc: Optional[str] = None
        self.last_attempt_ts: float = 0.0
        self.last_ok: Optional[bool] = None
        self.last_error: Optional[str] = None
        self.last_trigger: Optional[str] = None
        self.last_duration_sec: Optional[float] = None
        self.next_run_utc: str = next_scheduled_run().strftime("%Y-%m-%dT%H:%M:%SZ")
        self._load_persisted()

    def _load_persisted(self) -> None:
        if STATUS_PATH.exists():
            try:
                saved = json.loads(STATUS_PATH.read_text(encoding="utf-8"))
                self.last_refresh_utc = saved.get("last_refresh_utc")
                self.last_ok = saved.get("last_ok")
                self.last_error = saved.get("last_error")
                self.last_trigger = saved.get("last_trigger")
                self.last_duration_sec = saved.get("last_duration_sec")
            except Exception:
                pass

    def _persist(self) -> None:
        try:
            tmp = STATUS_PATH.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {
                        "last_refresh_utc": self.last_refresh_utc,
                        "last_ok": self.last_ok,
                        "last_error": self.last_error,
                        "last_trigger": self.last_trigger,
                        "last_duration_sec": self.last_duration_sec,
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )
            os.replace(tmp, STATUS_PATH)
        except Exception:
            pass

    def snapshot(self) -> dict:
        meta = {}
        if DATA_COMPACT_PATH.exists():
            try:
                meta = json.loads(DATA_COMPACT_PATH.read_text(encoding="utf-8")).get("meta", {})
            except Exception:
                meta = {}
        nxt = next_scheduled_run()
        self.next_run_utc = nxt.strftime("%Y-%m-%dT%H:%M:%SZ")
        return {
            "status": "ok",
            "in_progress": self.in_progress,
            "latest_cot_date": meta.get("latest_cot_date"),
            "latest_market_date": meta.get("latest_market_date"),
            "weeks_count": meta.get("weeks_count"),
            "generated_at": meta.get("generated_at"),
            "last_refresh_utc": self.last_refresh_utc,
            "last_ok": self.last_ok,
            "last_error": self.last_error,
            "last_trigger": self.last_trigger,
            "last_duration_sec": self.last_duration_sec,
            "next_scheduled_utc": self.next_run_utc,
            "next_scheduled_et": nxt.astimezone(ET_TZ).strftime("%Y-%m-%d %H:%M %Z"),
            "next_scheduled_tpe": nxt.astimezone(TPE_TZ).strftime("%Y-%m-%d %H:%M %Z"),
            "schedule": "Weekly — Fridays 16:15 America/New_York (post-CFTC release)",
        }

    def run_refresh(self, trigger: str = "manual") -> bool:
        with self.lock:
            if self.in_progress:
                return False
            now_ts = time.time()
            if trigger == "manual" and (now_ts - self.last_attempt_ts) < MIN_MANUAL_REFRESH_GAP_SEC:
                return False
            self.in_progress = True
            self.last_attempt_ts = now_ts
            self.last_trigger = trigger

        t0 = time.time()
        print(f"[scheduler] Starting refresh (trigger={trigger}) at {datetime.now(timezone.utc).isoformat()}", flush=True)
        try:
            proc = subprocess.run(
                [sys.executable, str(FETCH_SCRIPT), "--embed-html"],
                cwd=str(BASE_DIR),
                capture_output=True,
                text=True,
                timeout=300,
            )
            dur = round(time.time() - t0, 1)
            with self.lock:
                self.last_duration_sec = dur
                self.last_refresh_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                if proc.returncode == 0:
                    self.last_ok = True
                    self.last_error = None
                    print(f"[scheduler] Refresh OK in {dur}s", flush=True)
                else:
                    self.last_ok = False
                    self.last_error = (proc.stderr or proc.stdout or f"exit {proc.returncode}").strip()[-400:]
                    print(f"[scheduler] Refresh FAILED ({dur}s): {self.last_error}", flush=True)
                self._persist()
                return proc.returncode == 0
        except Exception as exc:
            with self.lock:
                self.last_duration_sec = round(time.time() - t0, 1)
                self.last_refresh_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                self.last_ok = False
                self.last_error = str(exc)
                self._persist()
                print(f"[scheduler] Refresh exception: {exc}", flush=True)
            return False
        finally:
            with self.lock:
                self.in_progress = False


STATE = RefreshState()


def data_is_stale(max_age_days: int = 8) -> bool:
    if not DATA_COMPACT_PATH.exists():
        return True
    try:
        meta = json.loads(DATA_COMPACT_PATH.read_text(encoding="utf-8")).get("meta", {})
        cot_date = meta.get("latest_cot_date")
        if not cot_date:
            return True
        dt = datetime.strptime(cot_date, "%Y-%m-%d").replace(tzinfo=timezone.utc)
        return (datetime.now(timezone.utc) - dt) > timedelta(days=max_age_days)
    except Exception:
        return True


def scheduler_loop() -> None:
    if data_is_stale():
        print("[scheduler] Data missing or stale on startup; triggering refresh...", flush=True)
        STATE.run_refresh(trigger="startup")

    while True:
        target = next_scheduled_run()
        STATE.next_run_utc = target.strftime("%Y-%m-%dT%H:%M:%SZ")
        sleep_sec = max(5.0, (target - datetime.now(timezone.utc)).total_seconds())
        print(
            f"[scheduler] Next weekly update: {target.astimezone(ET_TZ).strftime('%Y-%m-%d %H:%M %Z')} "
            f"({target.astimezone(TPE_TZ).strftime('%Y-%m-%d %H:%M %Z')}) — in {sleep_sec/3600:.1f}h",
            flush=True,
        )
        # Sleep in 60s slices so container/system clock changes are handled gracefully
        end_ts = time.time() + sleep_sec
        while time.time() < end_ts:
            time.sleep(min(60.0, max(1.0, end_ts - time.time())))
        STATE.run_refresh(trigger="weekly-schedule")


class DashboardHandler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(BASE_DIR), **kwargs)

    def log_message(self, format: str, *args) -> None:
        print(f"[http] {self.address_string()} - {format % args}", flush=True)

    def _send_json(self, payload: bytes, status: int = 200, max_age: int = 0) -> None:
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", f"no-cache, max-age={max_age}" if max_age == 0 else f"public, max-age={max_age}")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(payload)

    def _send_file(self, path: Path, content_type: str, cache_control: str = "no-cache") -> None:
        if not path.exists():
            self.send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        body = path.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache_control)
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        route = parsed.path

        if route in ("/", "/index.html"):
            self._send_file(INDEX_PATH, "text/html; charset=utf-8", "no-cache")
        elif route == "/api/data":
            self._send_file(DATA_COMPACT_PATH, "application/json; charset=utf-8", "no-cache")
        elif route == "/api/data/full":
            self._send_file(DATA_FULL_PATH, "application/json; charset=utf-8", "no-cache")
        elif route == "/data_compact.json":
            self._send_file(DATA_COMPACT_PATH, "application/json; charset=utf-8", "no-cache")
        elif route == "/data.json":
            self._send_file(DATA_FULL_PATH, "application/json; charset=utf-8", "no-cache")
        elif route == "/api/status":
            self._send_json(json.dumps(STATE.snapshot()).encode("utf-8"))
        elif route == "/healthz":
            self._send_json(b'{"ok":true}')
        else:
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        if parsed.path != "/api/refresh":
            self.send_error(HTTPStatus.NOT_FOUND, "Not found")
            return

        with STATE.lock:
            if STATE.in_progress:
                snap = STATE.snapshot()
                snap["message"] = "Refresh already in progress"
                self._send_json(json.dumps(snap).encode("utf-8"), status=409)
                return
            wait_left = MIN_MANUAL_REFRESH_GAP_SEC - (time.time() - STATE.last_attempt_ts)
            if STATE.last_attempt_ts > 0 and wait_left > 0:
                snap = STATE.snapshot()
                snap["message"] = f"Rate-limited; retry in {int(wait_left)}s"
                self._send_json(json.dumps(snap).encode("utf-8"), status=429)
                return

        t = threading.Thread(target=STATE.run_refresh, kwargs={"trigger": "manual"}, daemon=True)
        t.start()
        snap = STATE.snapshot()
        snap["message"] = "Refresh started"
        snap["in_progress"] = True
        self._send_json(json.dumps(snap).encode("utf-8"), status=202)


def main() -> None:
    parser = argparse.ArgumentParser(description="HTTP server + weekly updater for Retail Flow & Volatility Monitor")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"), help="Bind host (default: 0.0.0.0)")
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8787")), help="Bind port (default: 8787)")
    parser.add_argument("--no-scheduler", action="store_true", help="Disable background weekly refresh thread")
    args = parser.parse_args()

    if not args.no_scheduler:
        threading.Thread(target=scheduler_loop, name="weekly-scheduler", daemon=True).start()

    server = ThreadingHTTPServer((args.host, args.port), DashboardHandler)
    print(f"[server] Listening on http://{args.host}:{args.port} (serving {BASE_DIR})", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[server] Shutting down...")
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
