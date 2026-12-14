"""Синтетичні дампи GA4 MCP (run_report) — щоб прогнати пайплайн, поки GA4 не підключений.

    python scripts/synthetic_ga4_dump.py --property <id> --since 2026-10-15 --until 2026-12-13 \
        [--meta-account act_<id>] [--scenario utm_break] [--seed 7]

Пише raw/ga4/<property>_ads.json і raw/ga4/<property>_utm.json у форматі відповіді run_report
(snake_case, дати YYYYMMDD) з позначкою "_synthetic": true — src/ingest/ga4.py її бачить,
і звіт отримує помітне попередження. raw/ у .gitignore.

- _ads: три вигадані кампанії Google Ads (Search Brand, Search Generic, PMax) з вартістю,
  показами, кліками, покупками й доходом; тижнева сезонність і шум.
- _utm: покупки за UTM. Google — назви кампаній з _ads. Meta — якщо є raw/meta-дамп
  (--meta-account), то utm_campaign = ID кампаній Meta, покупки ≈ 70–85 % пікселя
  (GA4 зазвичай бачить менше, ніж піксель). Плюс органіка й direct (у звіт не потрапляють як платні).
- --scenario utm_break: в останні 2 дні 35 % покупок Meta втрачають utm_campaign —
  щоб побачити, як спрацьовує корекція атрибуції та правило tracking_gap.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import sys
from pathlib import Path

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

GOOGLE_CAMPAIGNS = [  # id, назва, $/день, CPC, CR кліку в покупку, середній чек
    ("21000000001", "Search · Brand", 120.0, 0.15, 0.100, 38.0),
    ("21000000002", "Search · Generic Events", 260.0, 0.25, 0.070, 34.0),
    ("21000000003", "PMax · Concerts", 340.0, 0.20, 0.060, 41.0),
]
WEEKDAY = [0.92, 0.95, 1.0, 1.05, 1.15, 1.08, 0.85]  # пн..нд


def _report(dims: list[str], metrics: list[str], rows: list[tuple]) -> dict:
    return {
        "_synthetic": True,
        "dimension_headers": [{"name": d} for d in dims],
        "metric_headers": [{"name": m, "type_": "TYPE_FLOAT"} for m in metrics],
        "rows": [{"dimension_values": [{"value": str(v)} for v in r[:len(dims)]],
                  "metric_values": [{"value": f"{v:.2f}" if isinstance(v, float) else str(v)}
                                    for v in r[len(dims):]]} for r in rows],
        "row_count": len(rows),
    }


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--property", required=True)
    ap.add_argument("--since", required=True, type=dt.date.fromisoformat)
    ap.add_argument("--until", required=True, type=dt.date.fromisoformat)
    ap.add_argument("--meta-account", help="act_<id>: узяти кампанії й піксельні покупки з raw/meta-дампу")
    ap.add_argument("--scenario", choices=["normal", "utm_break"], default="normal")
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(ROOT / "raw" / "ga4"))
    a = ap.parse_args(argv)

    rng = np.random.default_rng(a.seed)
    days = [a.since + dt.timedelta(d) for d in range((a.until - a.since).days + 1)]
    ymd = lambda d: d.strftime("%Y%m%d")  # noqa: E731
    break_from = a.until - dt.timedelta(days=1)

    ads_rows, utm_rows = [], []
    for d in days:
        season = WEEKDAY[d.weekday()]
        for cid, name, budget, cpc, cr, aov in GOOGLE_CAMPAIGNS:
            cost = budget * season * rng.normal(1, 0.08)
            clicks = int(cost / (cpc * rng.normal(1, 0.06)))
            impr = int(clicks / max(rng.normal(0.045 if "Search" in name else 0.012, 0.004), 0.003))
            buys = int(rng.poisson(clicks * cr))
            rev = buys * aov * rng.normal(1, 0.1)
            keyev = buys + int(rng.poisson(buys * 0.4))
            ads_rows.append((ymd(d), cid, name, round(cost, 2), impr, clicks, keyev, buys, round(rev, 2)))
            utm_rows.append((ymd(d), "google", "cpc", name, "Paid Search" if "Search" in name else "Cross-network",
                             keyev, buys, round(rev, 2)))
        org = int(rng.poisson(140 * season))
        utm_rows.append((ymd(d), "google", "organic", "(organic)", "Organic Search",
                         org + int(org * 0.3), org, round(org * 37.0 * rng.normal(1, 0.08), 2)))
        dr = int(rng.poisson(90 * season))
        utm_rows.append((ymd(d), "(direct)", "(none)", "(direct)", "Direct",
                         dr + int(dr * 0.2), dr, round(dr * 39.0 * rng.normal(1, 0.08), 2)))

    if a.meta_account:
        from src.ingest.meta import load_mcp_dump
        meta = load_mcp_dump(a.meta_account, "orders")
        meta = meta[(meta["date"] >= str(a.since)) & (meta["date"] <= str(a.until))]
        lost = {}
        for r in meta.itertuples():
            if r.platform_conv <= 0:
                continue
            buys = int(rng.binomial(int(r.platform_conv), rng.uniform(0.70, 0.85)))
            aov = r.platform_value / r.platform_conv if r.platform_conv else 40.0
            d = dt.date.fromisoformat(r.date)
            if a.scenario == "utm_break" and d >= break_from:
                miss = int(round(buys * 0.35))
                buys -= miss
                lost[r.date] = lost.get(r.date, 0) + miss
            if buys:
                utm_rows.append((ymd(d), "facebook", "paid", r.campaign_id, "Paid Social",
                                 buys + int(rng.poisson(buys * 0.3)), buys, round(buys * aov * rng.normal(1, 0.05), 2)))
        for date, miss in lost.items():
            utm_rows.append((date.replace("-", ""), "facebook", "paid", "(not set)", "Paid Social",
                             miss, miss, round(miss * 40.0, 2)))

    out = Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    prop = a.property.replace("properties/", "")
    ads = _report(["date", "sessionGoogleAdsCampaignId", "sessionGoogleAdsCampaignName"],
                  ["advertiserAdCost", "advertiserAdImpressions", "advertiserAdClicks",
                   "keyEvents", "ecommercePurchases", "purchaseRevenue"], ads_rows)
    utm = _report(["date", "sessionSource", "sessionMedium", "sessionCampaignName", "sessionDefaultChannelGroup"],
                  ["keyEvents", "ecommercePurchases", "purchaseRevenue"], utm_rows)
    (out / f"{prop}_ads.json").write_text(json.dumps(ads, ensure_ascii=False), encoding="utf-8")
    (out / f"{prop}_utm.json").write_text(json.dumps(utm, ensure_ascii=False), encoding="utf-8")
    print(f"СИНТЕТИКА → {out}/{prop}_ads.json ({len(ads_rows)} рядків), {prop}_utm.json ({len(utm_rows)} рядків)")


if __name__ == "__main__":
    main()
