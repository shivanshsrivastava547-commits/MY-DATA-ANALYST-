"""Step 3: support_tickets.csv, marketing_spend.csv, fx_rates.csv."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta

import numpy as np
import pandas as pd

from common import (
    DATA, END, ROOT, START, daterange_months, fmt_datetime, load_state, rng,
    save_state, weighted_choice,
)

products = {p["product_id"]: p for p in load_state("products")}
orders = load_state("orders_internal")
invalid_dates = set(load_state("invalid_order_dates"))
cat_of = {pid: p["category"] for pid, p in products.items()}

ISSUE_VARIANTS = {
    "Delivery delay": ["Delivery delay", "delivery delay", "Delivery Delay", "Late delivery", "delayed shipping"],
    "Damaged item": ["Damaged item", "damaged item", "Damaged on arrival", "Item damaged", "Broken in transit"],
    "Return/refund": ["Return/refund", "Refund request", "Return request", "refund", "return"],
    "Product quality": ["Product quality", "Quality issue", "poor quality", "Defective product"],
    "Wrong item": ["Wrong item", "wrong item", "Incorrect item", "Wrong color"],
    "Account/login": ["Account/login", "Login issue", "Account access", "account/login"],
    "Other": ["Other", "other", "General enquiry"],
}
BASE_ISSUES = ["Delivery delay", "Damaged item", "Return/refund", "Product quality",
               "Wrong item", "Account/login", "Other"]
BASE_W = [0.26, 0.17, 0.15, 0.12, 0.07, 0.07, 0.16]
LIGHT_W = [0.14, 0.27, 0.12, 0.24, 0.06, 0.04, 0.13]


def ticket_created(dt: datetime) -> str:
    style = rng.choice(["dmy", "slash", "iso"], p=[0.25, 0.20, 0.55])
    return dt.strftime("%Y-%m-%d %H:%M:%S") if style == "iso" else (
        dt.strftime("%d %b %Y %H:%M") if style == "dmy" else dt.strftime("%Y/%m/%d %H:%M"))


tickets = []
tseq = 500001
for oi, o in enumerate(orders):
    if oi in invalid_dates:
        continue
    d = o["order_date_ref"]
    has_light = any(products[pid]["category"] == "Lighting" for pid in
                    [it[0] for it in o["_items"]] if pid in products)
    p = 0.10 + (0.11 if has_light else 0.0) + (0.03 if d >= date(2025, 7, 1) else 0.0)
    p += 0.02 if d.month in (11, 12) else 0.0
    if rng.random() >= p:
        continue
    issue = weighted_choice(BASE_ISSUES, LIGHT_W if has_light else BASE_W)
    issue_str = weighted_choice(ISSUE_VARIANTS[issue], [1.0] * len(ISSUE_VARIANTS[issue]))
    priority = weighted_choice(["Low", "Medium", "High", "Urgent"],
                               [0.30, 0.44, 0.18, 0.08] if not has_light else [0.24, 0.42, 0.24, 0.10])
    priority_str = weighted_choice([priority, priority.lower(), priority.upper()], [0.8, 0.1, 0.1])
    created = datetime.combine(d + timedelta(days=int(rng.integers(0, 9))),
                               datetime.min.time()) + timedelta(minutes=int(rng.integers(0, 1440)) - 300)
    fr = float(round(np.clip(rng.lognormal(np.log(10), 0.8), 0.2, 400), 1))
    is_open = rng.random() < 0.07
    res = float(round(np.clip(rng.lognormal(np.log(30), 0.9), 1, 600), 1))
    if is_open:
        res_str = ""
        status = "Open"
    else:
        res_str = f"{res:.1f}"
        status = weighted_choice(["Closed", "Pending"], [0.94, 0.06])
    status_str = weighted_choice([status, status.lower()], [0.9, 0.1])
    if rng.random() < 0.55:
        csat = str(weighted_choice([1, 2, 3, 4, 5], [0.06, 0.06, 0.12, 0.31, 0.45]))
        if has_light and rng.random() < 0.4:
            csat = str(weighted_choice([1, 2, 3, 4, 5], [0.14, 0.14, 0.22, 0.28, 0.22]))
    else:
        csat = ""
    created_str = ticket_created(created)
    if rng.random() < 0.0015:
        created_str = str(weighted_choice(["N/A", "2025-02-30 10:00"], [0.5, 0.5]))
    tickets.append({
        "ticket_id": f"TKT-{tseq}", "customer_id": o["customer_id"],
        "order_id": o["order_id"], "created_at": created_str, "issue_type": issue_str,
        "priority": priority_str, "first_response_hours": f"{fr:.1f}",
        "resolution_hours": res_str, "status": status_str, "csat": csat,
    })
    tseq += 1

pd.DataFrame(tickets).to_csv(DATA / "support_tickets.csv", index=False)

# ------------------------------------------------------------ marketing spend
CH_BASE = {
    2023: {"Google Ads": 12000, "Meta": 10000, "TikTok": 4000, "Email": 800, "Affiliate": 2500, "Influencer": 1500},
    2024: {"Google Ads": 21000, "Meta": 18500, "TikTok": 8000, "Email": 1500, "Affiliate": 4000, "Influencer": 3500},
    2025: {"Google Ads": 27000, "Meta": 27000, "TikTok": 15200, "Email": 1700, "Affiliate": 4800, "Influencer": 5200},
}
SEASON = {1: 0.85, 2: 0.85, 3: 0.95, 4: 0.95, 5: 1.0, 6: 0.95, 7: 0.95, 8: 1.0,
          9: 1.0, 10: 1.08, 11: 1.35, 12: 1.25}
CPM = {"Google Ads": 9.5, "Meta": 8.5, "TikTok": 5.5, "Email": 0.4, "Affiliate": 6.0, "Influencer": 12.0}
CTR = {"Google Ads": 0.022, "Meta": 0.016, "TikTok": 0.011, "Email": 0.028, "Affiliate": 0.018, "Influencer": 0.007}
spend_rows = []
for y, m in daterange_months(START, END):
    for ch, base in CH_BASE[y].items():
        spend = base * SEASON[m] * float(rng.uniform(0.93, 1.07))
        if ch == "TikTok" and y == 2025 and m == 11:
            spend *= 8.5
        if ch == "Meta" and y == 2025 and m in (10, 11, 12):
            spend *= 1.08
        spend = round(spend, 2)
        impressions = int(round(spend / CPM[ch] * 1000 * float(rng.uniform(0.94, 1.06))))
        clicks = int(round(impressions * CTR[ch] * float(rng.uniform(0.85, 1.15))))
        spend_rows.append({"month": f"{y}-{m:02d}", "channel": ch, "spend_usd": f"{spend:.2f}",
                           "impressions": impressions, "clicks": clicks})
pd.DataFrame(spend_rows).to_csv(DATA / "marketing_spend.csv", index=False)

# -------------------------------------------------------------------- fx rates
fx_rows = []
gbp, eur, cad = 1.27, 1.08, 0.74
for y, m in daterange_months(START, END):
    gbp = float(np.clip(gbp + rng.normal(0, 0.012), 1.19, 1.36))
    eur = float(np.clip(eur + rng.normal(0, 0.010), 1.00, 1.16))
    cad = float(np.clip(cad + rng.normal(0, 0.006), 0.69, 0.79))
    for cur, rate in (("USD", 1.0), ("GBP", gbp), ("EUR", eur), ("CAD", cad)):
        fx_rows.append({"month": f"{y}-{m:02d}", "currency": cur, "rate_to_usd": f"{rate:.4f}"})
pd.DataFrame(fx_rows).to_csv(DATA / "fx_rates.csv", index=False)

manifest = {
    "dataset": "harbor-hearth-retail-benchmark",
    "version": "1.0",
    "seed": 20260214,
    "date_range": ["2023-01-01", "2025-12-31"],
    "files": {
        "customers.csv": len(pd.read_csv(DATA / "customers.csv")),
        "orders.csv": len(pd.read_csv(DATA / "orders.csv")),
        "order_items.csv": len(pd.read_csv(DATA / "order_items.csv")),
        "products.csv": len(pd.read_csv(DATA / "products.csv")),
        "marketing_spend.csv": len(spend_rows),
        "support_tickets.csv": len(tickets),
        "fx_rates.csv": len(fx_rows),
    },
}
(ROOT / "dataset_manifest.json").write_text(json.dumps(manifest, indent=2), encoding="utf-8")
print("tickets:", len(tickets), "| spend rows:", len(spend_rows), "| manifest:", manifest["files"])
