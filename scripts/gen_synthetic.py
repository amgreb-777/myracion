"""Генератор синтетичних даних: 3 клієнти, 60 днів, 5 навмисно вшитих аномалій.

    python scripts/gen_synthetic.py            # пише data/synthetic/*.csv

Аномалії (Частина 2.6 ТЗ), усі у client_a, звітна дата 2026-12-13 (день 59):
  1. Ріст CPA у prospecting   дні 58–59  CR → замовлення ×0.5         CPA vs ціль, критично
  2. Конкурент на бренді      день 59    CPC Google Brand ×1.7        стрибок витрат, увага
  3. Злам UTM                 день 59    35% замовлень без utm_campaign розрив трекінгу, увага
  4. Вигорання креативу       дні 50–59  frequency → 4.6, CTR −37%    вигорання, інфо
  5. Нульова доставка         день 59    активна кампанія, spend = 0  нульова доставка, критично
"""
from __future__ import annotations

import argparse
import datetime as dt
import pathlib

import numpy as np
import pandas as pd

START = dt.date(2026, 10, 15)
DAYS = 60
OUT = pathlib.Path(__file__).resolve().parents[1] / "data" / "synthetic"

# (platform, id, name, spend/day, cpm, ctr, cpa, aov, freq_7d)
CLIENTS = {
    "client_a": {
        "basis": "orders", "lead_to_order": None, "organic_share": 0.25,
        "campaigns": [
            ("meta", "120001", "Prospecting Broad", 1000, 9, 0.012, 21, 105, 2.1),
            ("meta", "120002", "Prospecting Lookalike", 500, 10, 0.013, 19, 105, 2.3),
            ("meta", "120003", "Retargeting Catalog", 250, 14, 0.020, 9, 95, 3.1),
            ("meta", "120004", "Retargeting Video", 200, 12, 0.016, 7.5, 95, 2.8),
            ("meta", "120005", "Advantage+ Shopping", 700, 8, 0.014, 18, 110, 2.0),
            ("google", "880001", "Search Brand", 150, 60, 0.15, 6, 120, None),
            ("google", "880002", "Search Generic", 500, 40, 0.05, 20, 100, None),
            ("google", "880003", "Performance Max", 600, 7, 0.011, 19, 105, None),
            ("google", "880004", "Shopping", 300, 6, 0.012, 12, 100, None),
        ],
    },
    "client_b": {
        "basis": "leads", "lead_to_order": 0.35, "organic_share": 0.30,
        "campaigns": [
            ("meta", "220001", "Lead Form — Імплантація", 8000, 120, 0.010, 220, 3500, 1.9),
            ("meta", "220002", "Lead Form — Чек-ап", 6000, 110, 0.011, 190, 3500, 2.0),
            ("meta", "220003", "Retargeting Сайт", 4000, 160, 0.015, 130, 3500, 2.9),
            ("meta", "220004", "Reels → Lead", 5000, 80, 0.008, 210, 3500, 1.7),
            ("google", "990001", "Search Імплантація", 7000, 900, 0.06, 200, 3500, None),
            ("google", "990002", "Search Brand Клініка", 1500, 500, 0.20, 60, 3500, None),
            ("google", "990003", "PMax Клініка", 5500, 90, 0.009, 210, 3500, None),
        ],
    },
    "client_c": {
        "basis": "leads", "lead_to_order": 0.08, "organic_share": 0.20,
        "campaigns": [
            ("meta", "320001", "Webinar Leads", 500, 9, 0.011, 5, 250, 2.0),
            ("meta", "320002", "Retargeting Курс", 250, 13, 0.018, 4, 250, 3.0),
            ("meta", "320003", "Lookalike Students", 400, 10, 0.010, 6, 250, 1.9),
            ("meta", "320004", "Advantage+ Leads", 350, 8, 0.012, 5.5, 250, 1.8),
            ("google", "420001", "Search Курси", 300, 35, 0.05, 6, 250, None),
            ("google", "420002", "YouTube Video", 200, 6, 0.006, 7, 250, None),
            ("google", "420003", "PMax School", 300, 7, 0.010, 6.5, 250, None),
        ],
    },
}

UTM = {"meta": ("facebook", "paid"), "google": ("google", "cpc")}


def generate(seed: int = 7) -> dict[str, pd.DataFrame]:
    rng = np.random.default_rng(seed)
    meta_rows, google_rows, orders, leads = [], [], [], []
    oid = lid = 100000

    for client, spec in CLIENTS.items():
        for d in range(DAYS):
            date = START + dt.timedelta(days=d)
            paid_orders_today = []
            for platform, cid, name, spend0, cpm0, ctr0, cpa0, aov, f7 in spec["campaigns"]:
                spend = spend0 * rng.uniform(0.85, 1.15)
                cpm = cpm0 * rng.normal(1, 0.03)
                ctr = ctr0 * rng.normal(1, 0.04)
                conv_mult = rng.normal(1, 0.05)
                freq7 = f7 * rng.normal(1, 0.03) if f7 else None
                status, budget = "ACTIVE", round(spend0 * 1.1, 2)

                # --- вшиті аномалії (client_a) ---
                if client == "client_a":
                    if cid == "120004" and d >= 50:          # 4. вигорання креативу
                        k = (d - 49) / 10
                        freq7 = 2.8 + (4.6 - 2.8) * k
                        ctr *= 1 - 0.37 * k
                    if cid == "880001" and d == 59:          # 2. конкурент на бренді
                        cpm *= 1.7
                        spend *= 1.62
                    if cid == "120003" and d == 59:          # 5. нульова доставка
                        spend = 0.0

                impressions = int(spend / cpm * 1000) if spend > 0 else 0
                clicks = int(rng.binomial(impressions, min(ctr, 0.99))) if impressions else 0
                base_clicks = spend0 / cpm0 * 1000 * ctr0
                cr = (spend0 / cpa0) / base_clicks * conv_mult          # клік → конверсія
                true_conv = rng.poisson(clicks * cr) if clicks else 0

                n_orders = true_conv if spec["basis"] == "orders" else 0
                n_leads = true_conv if spec["basis"] == "leads" else 0
                if spec["basis"] == "leads":
                    n_orders = rng.binomial(n_leads, spec["lead_to_order"])
                if client == "client_a" and cid == "120001" and d >= 58:  # 1. CR → замовлення ×0.5
                    n_orders = rng.binomial(n_orders, 0.5)

                src, med = UTM[platform]
                values = []
                for _ in range(n_orders):
                    oid += 1
                    total = round(float(rng.lognormal(np.log(aov), 0.25)), 2)
                    values.append(total)
                    paid_orders_today.append({
                        "id": oid, "created_at": f"{date} {rng.integers(0, 24):02d}:{rng.integers(0, 60):02d}",
                        "status": "completed", "total": total, "client": client,
                        "source": "website", "utm_source": src, "utm_medium": med,
                        "utm_campaign": cid, "utm_content": f"ad_{cid}_{rng.integers(1, 6)}", "manager_id": 1,
                    })
                for _ in range(n_leads):
                    lid += 1
                    leads.append({
                        "id": lid, "created_at": f"{date} {rng.integers(0, 24):02d}:00", "client": client,
                        "status": "new", "source": "form", "utm_source": src, "utm_medium": med,
                        "utm_campaign": cid, "utm_content": f"ad_{cid}_{rng.integers(1, 6)}", "manager_id": 2,
                    })

                # конверсії платформи: Meta трохи завищує (вікно атрибуції), Google ≈ CRM
                platform_base = true_conv  # піксель бачить оформлення як раніше; у CRM частина не доходить
                over = 1.10 if platform == "meta" else 1.0
                pconv = rng.poisson(platform_base * over) if platform_base else 0
                pvalue = round(pconv * aov * (rng.normal(1, 0.05) if pconv else 0), 2) if spec["basis"] == "orders" else \
                    round(pconv * (spec["lead_to_order"] or 0) * aov, 2)

                row = {"date": date.isoformat(), "client": client, "campaign_id": cid, "campaign_name": name,
                       "status": status, "daily_budget": budget, "spend": round(spend, 2),
                       "impressions": impressions, "clicks": clicks}
                if platform == "meta":
                    reach = int(impressions / max(1.05, (freq7 or 2) / 2.2)) if impressions else 0
                    meta_rows.append({**row, "reach": reach,
                                      "frequency": round(impressions / reach, 3) if reach else 0,
                                      "frequency_7d": round(freq7, 2) if freq7 else None,
                                      "platform_conv": pconv, "platform_value": pvalue})
                else:
                    google_rows.append({**row, "advertising_channel_type": "SEARCH" if "Search" in name else "PERFORMANCE_MAX",
                                        "platform_conv": float(pconv), "platform_value": pvalue})

            # 3. злам UTM: 35% платних замовлень client_a без utm_campaign у день 59
            base_loss = 0.04
            for o in paid_orders_today:
                loss = 0.35 if (client == "client_a" and d == 59) else base_loss
                if rng.random() < loss:
                    o["utm_campaign"] = ""
                    o["utm_content"] = ""
            orders.extend(paid_orders_today)
            # органічні замовлення без UTM
            n_org = rng.poisson(len(paid_orders_today) * spec["organic_share"] / (1 - spec["organic_share"]))
            aov_org = spec["campaigns"][0][7]
            for _ in range(n_org):
                oid += 1
                orders.append({"id": oid, "created_at": f"{date} 12:00", "status": "completed",
                               "total": round(float(rng.lognormal(np.log(aov_org), 0.25)), 2), "client": client,
                               "source": "website", "utm_source": "", "utm_medium": "", "utm_campaign": "",
                               "utm_content": "", "manager_id": 1})
    return {
        "meta": pd.DataFrame(meta_rows), "google": pd.DataFrame(google_rows),
        "crm_orders": pd.DataFrame(orders), "crm_leads": pd.DataFrame(leads),
    }


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out", default=str(OUT))
    a = ap.parse_args()
    out = pathlib.Path(a.out)
    out.mkdir(parents=True, exist_ok=True)
    for name, df in generate(a.seed).items():
        df.to_csv(out / f"{name}.csv", index=False)
        print(f"{name}.csv: {len(df)} рядків")


if __name__ == "__main__":
    main()
