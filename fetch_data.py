#!/usr/bin/env python3
"""
Fetch weekly CFTC Traders in Financial Futures (TFF) positioning for
E-mini & Micro E-mini S&P 500 (ES, MES), Nasdaq-100 (NQ, MNQ), and VIX futures (VX),
and couple them with daily/weekly S&P 500, Nasdaq-100, VIX, and VXN data from FRED.

Outputs:
  data.json — structured weekly dataset + regime analytics + correlations
"""

from __future__ import annotations

import csv
import io
import json
import math
import statistics
import urllib.request
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

START_DATE = "2023-01-01"
OUT_DIR = Path(__file__).resolve().parent

CFTC_URL = "https://publicreporting.cftc.gov/resource/gpe5-46if.json"
FRED_URL = "https://fred.stlouisfed.org/graph/fredgraph.csv"

CONTRACTS = {
    "13874A": {"key": "es",  "name": "E-mini S&P 500",       "multiplier": 50,   "index": "spx"},
    "13874U": {"key": "mes", "name": "Micro E-mini S&P 500", "multiplier": 5,    "index": "spx"},
    "209742": {"key": "nq",  "name": "E-mini Nasdaq-100",    "multiplier": 20,   "index": "ndx"},
    "209747": {"key": "mnq", "name": "Micro E-mini Nasdaq",  "multiplier": 2,    "index": "ndx"},
    "1170E1": {"key": "vx",  "name": "CBOE VIX Futures",     "multiplier": 1000, "index": "vix"},
}


import subprocess


import time
from datetime import timezone


def fetch_text(url: str, timeout: int = 25) -> str:
    last_err: Optional[Exception] = None
    for attempt in range(4):
        try:
            proc = subprocess.run(
                [
                    "curl", "-fsSL", "--max-time", str(timeout),
                    url,
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            return proc.stdout
        except Exception as exc:
            last_err = exc
            time.sleep(0.5 * (attempt + 1))
    raise RuntimeError(f"Failed to fetch {url}: {last_err}")


def fetch_cftc_tff(start_date: str = START_DATE) -> List[dict]:
    codes = ",".join(f"'{c}'" for c in CONTRACTS)
    all_rows: List[dict] = []
    offset = 0
    limit = 2000
    while True:
        query = (
            f"{CFTC_URL}"
            f"?$where=cftc_contract_market_code%20in%20({codes})"
            f"%20AND%20report_date_as_yyyy_mm_dd%20%3E=%20'{start_date}T00:00:00.000'"
            f"&$order=report_date_as_yyyy_mm_dd%20ASC"
            f"&$limit={limit}&$offset={offset}"
        )
        batch = json.loads(fetch_text(query, timeout=30))
        if not batch:
            break
        all_rows.extend(batch)
        if len(batch) < limit:
            break
        offset += limit
    return all_rows


def fetch_fred_series(series_id: str, start_date: str = START_DATE) -> Dict[str, float]:
    start_year = int(start_date[:4])
    end_year = datetime.now(timezone.utc).year
    data: Dict[str, float] = {}
    for yr in range(start_year, end_year + 1):
        s = f"{yr}-01-01" if yr > start_year else start_date
        e = f"{yr}-12-31"
        url = f"{FRED_URL}?id={series_id}&cosd={s}&coed={e}"
        text = fetch_text(url, timeout=25)
        reader = csv.reader(io.StringIO(text))
        next(reader, None)
        for row in reader:
            if len(row) < 2:
                continue
            date_str, val_str = row[0].strip(), row[1].strip()
            if not val_str or val_str == ".":
                continue
            try:
                data[date_str] = float(val_str)
            except ValueError:
                continue
        time.sleep(0.15)
    return data


def num(row: dict, key: str) -> float:
    val = row.get(key)
    if val is None or val == "":
        return 0.0
    try:
        return float(val)
    except ValueError:
        return 0.0


def nearest_prior(series: Dict[str, float], target_date: str, sorted_dates: List[str]) -> Tuple[Optional[str], Optional[float]]:
    if target_date in series:
        return target_date, series[target_date]
    prior = [d for d in sorted_dates if d <= target_date]
    if not prior:
        return None, None
    d = prior[-1]
    return d, series[d]


def window_stats(dates: List[str], series: Dict[str, float], start_excl: str, end_incl: str) -> Dict[str, Optional[float]]:
    vals = [series[d] for d in dates if start_excl < d <= end_incl]
    if not vals:
        return {"high": None, "low": None, "avg": None}
    return {
        "high": round(max(vals), 2),
        "low": round(min(vals), 2),
        "avg": round(sum(vals) / len(vals), 2),
    }


def third_friday(year: int, month: int) -> datetime:
    first = datetime(year, month, 1)
    # weekday(): Monday=0 ... Friday=4
    days_to_first_fri = (4 - first.weekday()) % 7
    return first + timedelta(days=days_to_first_fri + 14)


def is_roll_week(date_str: str) -> bool:
    dt = datetime.strptime(date_str, "%Y-%m-%d")
    if dt.month not in (3, 6, 9, 12):
        return False
    tf = third_friday(dt.year, dt.month)
    # Flag reports from 6 days before through 5 days after quarterly expiry
    return -6 <= (dt - tf).days <= 5


def vix_regime(vix: Optional[float]) -> str:
    if vix is None:
        return "Unknown"
    if vix < 15:
        return "Complacent (<15)"
    if vix < 20:
        return "Normal (15–20)"
    if vix < 25:
        return "Elevated (20–25)"
    if vix < 30:
        return "Stress (25–30)"
    return "Panic (30+)"


def vix_bucket_short(vix: Optional[float]) -> Optional[str]:
    if vix is None:
        return None
    if vix < 15:
        return "<15"
    if vix < 20:
        return "15–20"
    if vix < 25:
        return "20–25"
    return "25+"


def pearson(xs: List[float], ys: List[float]) -> Optional[float]:
    if len(xs) < 4 or len(xs) != len(ys):
        return None
    mx = sum(xs) / len(xs)
    my = sum(ys) / len(ys)
    num_v = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    dx = math.sqrt(sum((x - mx) ** 2 for x in xs))
    dy = math.sqrt(sum((y - my) ** 2 for y in ys))
    if dx == 0 or dy == 0:
        return None
    return num_v / (dx * dy)


def extract_contract(row: dict) -> dict:
    oi = num(row, "open_interest_all")
    nr_l = num(row, "nonrept_positions_long_all")
    nr_s = num(row, "nonrept_positions_short_all")
    am_l = num(row, "asset_mgr_positions_long")
    am_s = num(row, "asset_mgr_positions_short")
    lm_l = num(row, "lev_money_positions_long")
    lm_s = num(row, "lev_money_positions_short")
    dl_l = num(row, "dealer_positions_long_all")
    dl_s = num(row, "dealer_positions_short_all")
    ot_l = num(row, "other_rept_positions_long")
    ot_s = num(row, "other_rept_positions_short")
    return {
        "oi": round(oi),
        "nr_l": round(nr_l), "nr_s": round(nr_s), "nr_net": round(nr_l - nr_s),
        "am_l": round(am_l), "am_s": round(am_s), "am_net": round(am_l - am_s),
        "lm_l": round(lm_l), "lm_s": round(lm_s), "lm_net": round(lm_l - lm_s),
        "dl_l": round(dl_l), "dl_s": round(dl_s), "dl_net": round(dl_l - dl_s),
        "ot_l": round(ot_l), "ot_s": round(ot_s), "ot_net": round(ot_l - ot_s),
    }


def main() -> None:
    print("Fetching CFTC TFF data (2023–present)...")
    cftc_rows = fetch_cftc_tff(START_DATE)
    print(f"  Received {len(cftc_rows)} CFTC rows")

    print("Fetching FRED series (SP500, NASDAQ100, VIXCLS, VXNCLS)...")
    fred_spx = fetch_fred_series("SP500", START_DATE)
    fred_ndx = fetch_fred_series("NASDAQ100", START_DATE)
    fred_vix = fetch_fred_series("VIXCLS", START_DATE)
    fred_vxn = fetch_fred_series("VXNCLS", START_DATE)
    print(f"  SP500: {len(fred_spx)}, NASDAQ100: {len(fred_ndx)}, VIXCLS: {len(fred_vix)}, VXNCLS: {len(fred_vxn)}")

    spx_dates = sorted(fred_spx.keys())
    ndx_dates = sorted(fred_ndx.keys())
    vix_dates = sorted(fred_vix.keys())
    vxn_dates = sorted(fred_vxn.keys())

    # Group CFTC rows by report date
    by_date: Dict[str, Dict[str, dict]] = defaultdict(dict)
    for row in cftc_rows:
        code = row.get("cftc_contract_market_code", "")
        if code not in CONTRACTS:
            continue
        d = row.get("report_date_as_yyyy_mm_dd", "")[:10]
        key = CONTRACTS[code]["key"]
        by_date[d][key] = extract_contract(row)

    report_dates = sorted(by_date.keys())
    # Keep only dates where ES and NQ are both present
    report_dates = [d for d in report_dates if "es" in by_date[d] and "nq" in by_date[d]]
    print(f"  Aligned {len(report_dates)} weekly report dates: {report_dates[0]} -> {report_dates[-1]}")

    weeks: List[dict] = []
    prev_date = "2022-12-27"
    for d in report_dates:
        c = by_date[d]
        _, spx = nearest_prior(fred_spx, d, spx_dates)
        _, ndx = nearest_prior(fred_ndx, d, ndx_dates)
        _, vix = nearest_prior(fred_vix, d, vix_dates)
        _, vxn = nearest_prior(fred_vxn, d, vxn_dates)
        if spx is None or ndx is None or vix is None:
            continue

        vw = window_stats(vix_dates, fred_vix, prev_date, d)

        def group_notional(contracts_info: List[Tuple[str, float, float]], field: str) -> float:
            total = 0.0
            for k, mult, price in contracts_info:
                if k in c:
                    total += c[k][field] * mult * price / 1e9
            return round(total, 3)

        def group_oi_notional(contracts_info: List[Tuple[str, float, float]]) -> float:
            total = 0.0
            for k, mult, price in contracts_info:
                if k in c:
                    total += c[k]["oi"] * mult * price / 1e9
            return round(total, 3)

        def group_pct_oi(contracts_info: List[Tuple[str, float, float]], field: str) -> Optional[float]:
            oi_n = group_oi_notional(contracts_info)
            if oi_n <= 0:
                return None
            return round(group_notional(contracts_info, field) / oi_n * 100, 2)

        def single_pct(k: str, field: str) -> Optional[float]:
            if k not in c or c[k]["oi"] <= 0:
                return None
            return round(c[k][field] / c[k]["oi"] * 100, 2)

        spx_pair = [("es", 50.0, spx), ("mes", 5.0, spx)]
        ndx_pair = [("nq", 20.0, ndx), ("mnq", 2.0, ndx)]

        es_oi_n = group_oi_notional([("es", 50.0, spx)])
        mes_oi_n = group_oi_notional([("mes", 5.0, spx)])
        nq_oi_n = group_oi_notional([("nq", 20.0, ndx)])
        mnq_oi_n = group_oi_notional([("mnq", 2.0, ndx)])

        spx_nr_b = group_notional(spx_pair, "nr_net")
        spx_am_b = group_notional(spx_pair, "am_net")
        spx_lm_b = group_notional(spx_pair, "lm_net")
        spx_dl_b = group_notional(spx_pair, "dl_net")
        spx_oi_b = round(es_oi_n + mes_oi_n, 3)

        ndx_nr_b = group_notional(ndx_pair, "nr_net")
        ndx_am_b = group_notional(ndx_pair, "am_net")
        ndx_lm_b = group_notional(ndx_pair, "lm_net")
        ndx_dl_b = group_notional(ndx_pair, "dl_net")
        ndx_oi_b = round(nq_oi_n + mnq_oi_n, 3)

        # Retail share of gross notional positioning (long + short)
        spx_nr_gross_b = (
            (c["es"]["nr_l"] + c["es"]["nr_s"]) * 50.0 * spx
            + (c.get("mes", {}).get("nr_l", 0) + c.get("mes", {}).get("nr_s", 0)) * 5.0 * spx
        ) / 1e9
        ndx_nr_gross_b = (
            (c["nq"]["nr_l"] + c["nq"]["nr_s"]) * 20.0 * ndx
            + (c.get("mnq", {}).get("nr_l", 0) + c.get("mnq", {}).get("nr_s", 0)) * 2.0 * ndx
        ) / 1e9

        spx_nr_pct = group_pct_oi(spx_pair, "nr_net")
        spx_lm_pct = group_pct_oi(spx_pair, "lm_net")
        spx_am_pct = group_pct_oi(spx_pair, "am_net")
        ndx_nr_pct = group_pct_oi(ndx_pair, "nr_net")
        ndx_lm_pct = group_pct_oi(ndx_pair, "lm_net")
        ndx_am_pct = group_pct_oi(ndx_pair, "am_net")

        vx_nr_net = c["vx"]["nr_net"] if "vx" in c else None
        vx_lm_net = c["vx"]["lm_net"] if "vx" in c else None
        vx_oi = c["vx"]["oi"] if "vx" in c else None
        vx_nr_pct = single_pct("vx", "nr_net")
        vx_lm_pct = single_pct("vx", "lm_net")

        row_obj = {
            "d": d,
            "roll": is_roll_week(d),
            "spx": round(spx, 2),
            "ndx": round(ndx, 2),
            "vix": round(vix, 2),
            "vxn": round(vxn, 2) if vxn is not None else None,
            "vix_hi": vw["high"],
            "vix_lo": vw["low"],
            "vix_avg": vw["avg"],
            "vix_regime": vix_regime(vix),

            # Combined S&P 500 (ES + MES) in $B
            "spx_nr_b": spx_nr_b,
            "spx_am_b": spx_am_b,
            "spx_lm_b": spx_lm_b,
            "spx_dl_b": spx_dl_b,
            "spx_oi_b": spx_oi_b,
            "spx_nr_gross_b": round(spx_nr_gross_b, 3),
            "spx_nr_pct": spx_nr_pct,
            "spx_am_pct": spx_am_pct,
            "spx_lm_pct": spx_lm_pct,
            "spx_micro_share_pct": round(mes_oi_n / spx_oi_b * 100, 2) if spx_oi_b > 0 else 0,

            # Individual ES & MES
            "es_nr_c": c["es"]["nr_net"],
            "es_nr_l": c["es"]["nr_l"],
            "es_nr_s": c["es"]["nr_s"],
            "es_oi": c["es"]["oi"],
            "es_nr_b": group_notional([("es", 50.0, spx)], "nr_net"),
            "es_nr_pct": single_pct("es", "nr_net"),
            "mes_nr_c": c["mes"]["nr_net"] if "mes" in c else 0,
            "mes_nr_l": c["mes"]["nr_l"] if "mes" in c else 0,
            "mes_nr_s": c["mes"]["nr_s"] if "mes" in c else 0,
            "mes_oi": c["mes"]["oi"] if "mes" in c else 0,
            "mes_nr_b": group_notional([("mes", 5.0, spx)], "nr_net"),
            "mes_nr_pct": single_pct("mes", "nr_net"),

            # Combined Nasdaq-100 (NQ + MNQ) in $B
            "ndx_nr_b": ndx_nr_b,
            "ndx_am_b": ndx_am_b,
            "ndx_lm_b": ndx_lm_b,
            "ndx_dl_b": ndx_dl_b,
            "ndx_oi_b": ndx_oi_b,
            "ndx_nr_gross_b": round(ndx_nr_gross_b, 3),
            "ndx_nr_pct": ndx_nr_pct,
            "ndx_am_pct": ndx_am_pct,
            "ndx_lm_pct": ndx_lm_pct,
            "ndx_micro_share_pct": round(mnq_oi_n / ndx_oi_b * 100, 2) if ndx_oi_b > 0 else 0,

            # Individual NQ & MNQ
            "nq_nr_c": c["nq"]["nr_net"],
            "nq_nr_l": c["nq"]["nr_l"],
            "nq_nr_s": c["nq"]["nr_s"],
            "nq_oi": c["nq"]["oi"],
            "nq_nr_b": group_notional([("nq", 20.0, ndx)], "nr_net"),
            "nq_nr_pct": single_pct("nq", "nr_net"),
            "mnq_nr_c": c["mnq"]["nr_net"] if "mnq" in c else 0,
            "mnq_nr_l": c["mnq"]["nr_l"] if "mnq" in c else 0,
            "mnq_nr_s": c["mnq"]["nr_s"] if "mnq" in c else 0,
            "mnq_oi": c["mnq"]["oi"] if "mnq" in c else 0,
            "mnq_nr_b": group_notional([("mnq", 2.0, ndx)], "nr_net"),
            "mnq_nr_pct": single_pct("mnq", "nr_net"),

            # Combined US Equity Retail (SPX + NDX)
            "tot_nr_b": round(spx_nr_b + ndx_nr_b, 3),
            "tot_am_b": round(spx_am_b + ndx_am_b, 3),
            "tot_lm_b": round(spx_lm_b + ndx_lm_b, 3),
            "nq_vs_spx_ratio": round(ndx_nr_b / abs(spx_nr_b), 3) if abs(spx_nr_b) > 0.1 else None,

            # VIX futures COT
            "vx_nr_c": vx_nr_net,
            "vx_lm_c": vx_lm_net,
            "vx_oi": vx_oi,
            "vx_nr_pct": vx_nr_pct,
            "vx_lm_pct": vx_lm_pct,
        }
        weeks.append(row_obj)
        prev_date = d

    # Derived series: WoW changes, 4w rolling flows, 52w COT Index, 52w Z-scores, forward returns, correlations
    for i, w in enumerate(weeks):
        if i == 0:
            w["spx_wow_b"] = 0.0
            w["ndx_wow_b"] = 0.0
            w["tot_wow_b"] = 0.0
            w["es_wow_c"] = 0
            w["mes_wow_c"] = 0
            w["nq_wow_c"] = 0
            w["mnq_wow_c"] = 0
            w["spx_ret_pct"] = 0.0
            w["ndx_ret_pct"] = 0.0
            w["vix_chg"] = 0.0
            w["spx_nr_pct_chg"] = 0.0
            w["ndx_nr_pct_chg"] = 0.0
        else:
            p = weeks[i - 1]
            w["spx_wow_b"] = round(w["spx_nr_b"] - p["spx_nr_b"], 3)
            w["ndx_wow_b"] = round(w["ndx_nr_b"] - p["ndx_nr_b"], 3)
            w["tot_wow_b"] = round(w["tot_nr_b"] - p["tot_nr_b"], 3)
            w["es_wow_c"] = w["es_nr_c"] - p["es_nr_c"]
            w["mes_wow_c"] = w["mes_nr_c"] - p["mes_nr_c"]
            w["nq_wow_c"] = w["nq_nr_c"] - p["nq_nr_c"]
            w["mnq_wow_c"] = w["mnq_nr_c"] - p["mnq_nr_c"]
            w["spx_ret_pct"] = round((w["spx"] / p["spx"] - 1) * 100, 2)
            w["ndx_ret_pct"] = round((w["ndx"] / p["ndx"] - 1) * 100, 2)
            w["vix_chg"] = round(w["vix"] - p["vix"], 2)
            w["spx_nr_pct_chg"] = round((w["spx_nr_pct"] or 0) - (p["spx_nr_pct"] or 0), 2)
            w["ndx_nr_pct_chg"] = round((w["ndx_nr_pct"] or 0) - (p["ndx_nr_pct"] or 0), 2)

        # 4-week rolling sum of WoW flows (skip index 0)
        lo4 = max(1, i - 3)
        w["spx_flow_4w_b"] = round(sum(x["spx_wow_b"] for x in weeks[lo4:i + 1]), 3) if i >= 1 else 0.0
        w["ndx_flow_4w_b"] = round(sum(x["ndx_wow_b"] for x in weeks[lo4:i + 1]), 3) if i >= 1 else 0.0
        w["tot_flow_4w_b"] = round(sum(x["tot_wow_b"] for x in weeks[lo4:i + 1]), 3) if i >= 1 else 0.0

        # 52-week COT Index (0-100) and Z-score for % of OI (and notional)
        lo52 = max(0, i - 51)
        win = weeks[lo52:i + 1]
        for metric, out_idx, out_z in [
            ("spx_nr_pct", "spx_cot_idx", "spx_z"),
            ("ndx_nr_pct", "ndx_cot_idx", "ndx_z"),
            ("vix", "vix_cot_idx", "vix_z"),
            ("spx_nr_b", "spx_b_idx", None),
            ("ndx_nr_b", "ndx_b_idx", None),
        ]:
            vals = [x[metric] for x in win if x[metric] is not None]
            cur = w[metric]
            if len(vals) >= 8 and cur is not None:
                mn, mx = min(vals), max(vals)
                w[out_idx] = round((cur - mn) / (mx - mn) * 100, 1) if mx > mn else 50.0
                if out_z:
                    sd = statistics.stdev(vals)
                    w[out_z] = round((cur - statistics.mean(vals)) / sd, 2) if sd > 0 else 0.0
            else:
                w[out_idx] = None
                if out_z:
                    w[out_z] = None

        # Retail vs Hedge Fund spread (% OI)
        w["spx_div_pct"] = round((w["spx_nr_pct"] or 0) - (w["spx_lm_pct"] or 0), 2)
        w["ndx_div_pct"] = round((w["ndx_nr_pct"] or 0) - (w["ndx_lm_pct"] or 0), 2)

        # Forward 4w returns for backtest/regime panel
        if i + 4 < len(weeks):
            w["spx_fwd4w_pct"] = round((weeks[i + 4]["spx"] / w["spx"] - 1) * 100, 2)
            w["ndx_fwd4w_pct"] = round((weeks[i + 4]["ndx"] / w["ndx"] - 1) * 100, 2)
        else:
            w["spx_fwd4w_pct"] = None
            w["ndx_fwd4w_pct"] = None

        # Rolling 13-week correlation of retail flow (%OI chg) vs VIX change
        if i >= 13:
            sub = weeks[i - 12:i + 1]
            c_spx_vix = pearson([x["spx_nr_pct_chg"] for x in sub], [x["vix_chg"] for x in sub])
            c_ndx_vix = pearson([x["ndx_nr_pct_chg"] for x in sub], [x["vix_chg"] for x in sub])
            w["corr13_spx_vix"] = round(c_spx_vix, 3) if c_spx_vix is not None else None
            w["corr13_ndx_vix"] = round(c_ndx_vix, 3) if c_ndx_vix is not None else None
        else:
            w["corr13_spx_vix"] = None
            w["corr13_ndx_vix"] = None

    # VIX regime summary statistics
    regimes = ["<15", "15–20", "20–25", "25+"]
    regime_summary = []
    for reg in regimes:
        sub = [w for w in weeks[1:] if vix_bucket_short(w["vix"]) == reg]
        if not sub:
            continue
        fwd_spx = [w["spx_fwd4w_pct"] for w in sub if w["spx_fwd4w_pct"] is not None]
        fwd_ndx = [w["ndx_fwd4w_pct"] for w in sub if w["ndx_fwd4w_pct"] is not None]
        regime_summary.append({
            "regime": reg,
            "weeks": len(sub),
            "avg_spx_nr_b": round(statistics.mean(w["spx_nr_b"] for w in sub), 2),
            "avg_ndx_nr_b": round(statistics.mean(w["ndx_nr_b"] for w in sub), 2),
            "avg_spx_nr_pct": round(statistics.mean(w["spx_nr_pct"] for w in sub if w["spx_nr_pct"] is not None), 2),
            "avg_ndx_nr_pct": round(statistics.mean(w["ndx_nr_pct"] for w in sub if w["ndx_nr_pct"] is not None), 2),
            "avg_spx_wow_b": round(statistics.mean(w["spx_wow_b"] for w in sub), 2),
            "avg_ndx_wow_b": round(statistics.mean(w["ndx_wow_b"] for w in sub), 2),
            "avg_spx_fwd4w": round(statistics.mean(fwd_spx), 2) if fwd_spx else None,
            "avg_ndx_fwd4w": round(statistics.mean(fwd_ndx), 2) if fwd_ndx else None,
            "pct_spx_pos_4w": round(sum(1 for x in fwd_spx if x > 0) / len(fwd_spx) * 100, 1) if fwd_spx else None,
        })

    # Overall correlations (non-roll weeks + all weeks)
    def corr_bundle(subset: List[dict]) -> dict:
        return {
            "n": len(subset),
            "spx_nr_pct_vs_vix": round(pearson([x["spx_nr_pct"] for x in subset], [x["vix"] for x in subset]) or 0, 3),
            "ndx_nr_pct_vs_vix": round(pearson([x["ndx_nr_pct"] for x in subset], [x["vix"] for x in subset]) or 0, 3),
            "spx_flow_vs_vix_chg": round(pearson([x["spx_nr_pct_chg"] for x in subset], [x["vix_chg"] for x in subset]) or 0, 3),
            "ndx_flow_vs_vix_chg": round(pearson([x["ndx_nr_pct_chg"] for x in subset], [x["vix_chg"] for x in subset]) or 0, 3),
            "spx_vs_ndx_flow": round(pearson([x["spx_nr_pct_chg"] for x in subset], [x["ndx_nr_pct_chg"] for x in subset]) or 0, 3),
            "spx_nr_b_vs_vix": round(pearson([x["spx_nr_b"] for x in subset], [x["vix"] for x in subset]) or 0, 3),
            "ndx_nr_b_vs_vix": round(pearson([x["ndx_nr_b"] for x in subset], [x["vix"] for x in subset]) or 0, 3),
        }

    non_roll = [w for w in weeks[1:] if not w["roll"]]

    # Latest FRED daily tail (last 60 trading days for sparkline / latest close readout)
    tail_dates = sorted(set(vix_dates) & set(spx_dates))[-60:]
    daily_tail = [
        {
            "d": td,
            "spx": round(fred_spx[td], 2),
            "ndx": round(fred_ndx.get(td, fred_ndx[nearest_prior(fred_ndx, td, ndx_dates)[0]]), 2),
            "vix": round(fred_vix[td], 2),
            "vxn": round(fred_vxn[td], 2) if td in fred_vxn else None,
        }
        for td in tail_dates
    ]

    payload = {
        "meta": {
            "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "start_date": weeks[0]["d"],
            "latest_cot_date": weeks[-1]["d"],
            "latest_market_date": daily_tail[-1]["d"] if daily_tail else weeks[-1]["d"],
            "weeks_count": len(weeks),
            "sources": {
                "cftc": "CFTC Traders in Financial Futures (TFF) — ES (13874A), MES (13874U), NQ (209742), MNQ (209747), VX (1170E1)",
                "fred": "FRED (St. Louis Fed) — SP500, NASDAQ100, VIXCLS, VXNCLS",
            },
            "latest_market": daily_tail[-1] if daily_tail else None,
            "aaii_snapshot": {
                "source": "AAII Investor Sentiment Survey (verified weekly summary, Dec 2026)",
                "hist_avg": {"bull": 37.5, "neutral": 31.0, "bear": 31.5, "spread": 6.5},
                "weeks": [
                    {"d": "2026-12-02", "bull": 42.7, "neutral": 22.6, "bear": 34.7, "spread": 8.0},
                    {"d": "2026-12-09", "bull": 41.5, "neutral": 22.6, "bear": 35.8, "spread": 5.7},
                    {"d": "2026-12-16", "bull": 39.2, "neutral": 20.6, "bear": 40.2, "spread": -1.0},
                    {"d": "2026-12-23", "bull": 41.5, "neutral": 25.4, "bear": 33.2, "spread": 8.3},
                ],
            },
        },
        "correlations": {
            "all_weeks": corr_bundle(weeks[1:]),
            "ex_roll_weeks": corr_bundle(non_roll),
            "last_52w": corr_bundle(weeks[-52:]),
        },
        "regime_summary": regime_summary,
        "daily_tail": daily_tail,
        "weeks": weeks,
    }

    import os
    import sys

    def atomic_write(path: Path, content: str) -> None:
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(content, encoding="utf-8")
        os.replace(tmp, path)

    out_path = OUT_DIR / "data.json"
    atomic_write(out_path, json.dumps(payload, separators=(",", ":")))
    print(f"\nSaved {out_path} ({out_path.stat().st_size / 1024:.1f} KB)")

    # Write columnar compact JSON for fast HTTP API & static Pages hosting
    cols = list(weeks[0].keys())
    compact = {
        "meta": payload["meta"],
        "correlations": payload["correlations"],
        "regime_summary": payload["regime_summary"],
        "daily_tail": [[x["d"], x["spx"], x["ndx"], x["vix"], x["vxn"]] for x in daily_tail],
        "cols": cols,
        "rows": [[w[c] for c in cols] for w in weeks],
    }
    compact_text = json.dumps(compact, separators=(",", ":"))
    compact_path = OUT_DIR / "data_compact.json"
    atomic_write(compact_path, compact_text)
    print(f"Saved {compact_path} ({compact_path.stat().st_size / 1024:.1f} KB)")

    # Optionally update embedded JSON inside index.html (useful for GitHub Pages / offline fallback)
    if "--embed-html" in sys.argv:
        import re
        html_path = OUT_DIR / "index.html"
        if html_path.exists():
            html = html_path.read_text(encoding="utf-8")
            safe_json = compact_text.replace("</script>", "<\\/script>")
            new_html, n = re.subn(
                r'(<script id="embedded-data" type="application/json">)(.*?)(</script>)',
                lambda m: m.group(1) + safe_json + m.group(3),
                html,
                count=1,
                flags=re.S,
            )
            if n == 1:
                atomic_write(html_path, new_html)
                print(f"Updated embedded fallback in {html_path}")

    # Print sanity check
    last = weeks[-1]
    prev = weeks[-2]
    print("\n=== LATEST COT SNAPSHOT ===")
    print(f"Report Date: {last['d']} (roll={last['roll']})")
    print(f"SPX: {last['spx']:,.2f} | NDX: {last['ndx']:,.2f} | VIX: {last['vix']:.2f} ({last['vix_regime']}) | VXN: {last['vxn']}")
    print(f"S&P 500 Retail Proxy (ES+MES): ${last['spx_nr_b']:+.2f}B (WoW {last['spx_wow_b']:+.2f}B) | {last['spx_nr_pct']:+.2f}% OI | 52w COT Idx: {last['spx_cot_idx']} | Z: {last['spx_z']}")
    print(f"  ES NR: {last['es_nr_c']:+,} (${last['es_nr_b']:+.2f}B) | MES NR: {last['mes_nr_c']:+,} (${last['mes_nr_b']:+.2f}B)")
    print(f"Nasdaq-100 Retail Proxy (NQ+MNQ): ${last['ndx_nr_b']:+.2f}B (WoW {last['ndx_wow_b']:+.2f}B) | {last['ndx_nr_pct']:+.2f}% OI | 52w COT Idx: {last['ndx_cot_idx']} | Z: {last['ndx_z']}")
    print(f"  NQ NR: {last['nq_nr_c']:+,} (${last['nq_nr_b']:+.2f}B) | MNQ NR: {last['mnq_nr_c']:+,} (${last['mnq_nr_b']:+.2f}B)")
    print(f"Combined Retail (SPX+NDX): ${last['tot_nr_b']:+.2f}B (prev ${prev['tot_nr_b']:+.2f}B, WoW {last['tot_wow_b']:+.2f}B)")
    print(f"VIX Futures Nonreportable: {last['vx_nr_c']:+,} ({last['vx_nr_pct']:+.2f}% OI) | Lev Money: {last['vx_lm_c']:+,} ({last['vx_lm_pct']:+.2f}% OI)")
    print(f"Latest daily close ({daily_tail[-1]['d']}): SPX {daily_tail[-1]['spx']}, NDX {daily_tail[-1]['ndx']}, VIX {daily_tail[-1]['vix']}, VXN {daily_tail[-1]['vxn']}")
    print("\nCorrelations (all weeks):", payload["correlations"]["all_weeks"])
    print("Correlations (ex-roll):  ", payload["correlations"]["ex_roll_weeks"])
    print("\nRegime summary:")
    for r in regime_summary:
        print(" ", r)


if __name__ == "__main__":
    main()
