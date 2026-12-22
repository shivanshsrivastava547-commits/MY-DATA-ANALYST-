"""Step 2: generate orders.csv and order_items.csv."""
from __future__ import annotations

from datetime import date, timedelta

import numpy as np
import pandas as pd

from common import (
    CURRENCY, DATA, END, START, daterange_months, fmt_date, load_state, rng,
    save_state, weighted_choice,
)

products = load_state("products")
customers = load_state("customers")

CAT_SHARE = {"Home Fragrance": 0.24, "Kitchen & Dining": 0.22, "Textiles": 0.20,
             "Lighting": 0.14, "Decor": 0.20}
month_choice = {}
for y, m in daterange_months(START, END):
    mstart = date(y, m, 1)
    elig = [i for i, p in enumerate(products) if p["launch_date"] <= mstart]
    w = np.array([CAT_SHARE[products[i]["category"]] * (2.5 if products[i]["active"] else 1.0)
                  for i in elig])
    month_choice[(y, m)] = (elig, w / w.sum())

TIER_MULT = {"Bronze": 1.0, "Silver": 1.45, "Gold": 2.1}
CHAN_MULT = {"Email": 1.2, "Organic": 1.15, "Referral": 1.2, "Affiliate": 1.1, "Meta": 1.0,
             "Google Ads": 1.0, "TikTok": 0.95, "Influencer": 0.9}

specs = []
for ci, c in enumerate(customers):
    if rng.random() > 0.82:
        continue
    first = c["signup_date"] + timedelta(days=int(min(59, rng.exponential(12))))
    if first > END:
        continue
    specs.append([ci, first, False])
    mean = 1.45 * TIER_MULT[c["tier"]] * CHAN_MULT.get(c["channel"], 1.0)
    n_rep = min(8, int(rng.poisson(mean)))
    t = first
    for k in range(n_rep):
        t = t + timedelta(days=int(rng.exponential(80 + 45 * k)) + 5)
        if t > END:
            break
        if rng.random() < 0.14:
            cand = date(t.year, 11, 20) + timedelta(days=int(rng.integers(0, 26)))
            if t < cand <= END:
                t = cand
        if t >= date(2025, 7, 1) and rng.random() < 0.22:
            continue
        specs.append([ci, t, False])

specs.sort(key=lambda s: s[1])
b2b_pool = list(range(1, len(specs)))
b2b_idx = set(rng.choice(b2b_pool, size=110, replace=False).tolist())
for i in b2b_idx:
    specs[i][2] = True

SALES_CH = ["Web", "Mobile App", "Marketplace", "Store"]
SALES_W = [0.52, 0.27, 0.13, 0.08]
PROMO_BASE = {"WELCOME10": 10, "SPRING15": 15, "SUMMER10": 10, "BF20": 20,
              "HOLIDAY15": 15, "VIP25": 25, "FREESHIP": 0, "CLEARANCE30": 30}
promo_by_season = {
    "nov": (["BF20", "HOLIDAY15", "VIP25"], [0.5, 0.3, 0.2]),
    "dec": (["HOLIDAY15", "WELCOME10", "VIP25"], [0.5, 0.3, 0.2]),
    "jan": (["WELCOME10", "CLEARANCE30", "FREESHIP"], [0.4, 0.3, 0.3]),
    "spring": (["WELCOME10", "SPRING15", "VIP25", "FREESHIP"], [0.35, 0.3, 0.1, 0.25]),
    "summer": (["WELCOME10", "SUMMER10", "CLEARANCE30", "FREESHIP"], [0.35, 0.3, 0.15, 0.2]),
    "regular": (["WELCOME10", "CLEARANCE30", "VIP25", "FREESHIP"], [0.4, 0.2, 0.15, 0.25]),
}

orders = []
items = []
order_seq = 100001
for si, (ci, d, is_b2b) in enumerate(specs):
    c = customers[ci]
    order_id = f"ORD-{order_seq}"
    order_seq += 1
    ym = (d.year, d.month)
    elig, w = month_choice[ym]

    # ----- items
    n_items = min(3, int(rng.integers(1, 4))) if is_b2b else int(rng.choice([1, 2, 3, 4], p=[0.45, 0.30, 0.15, 0.10]))
    month = d.month
    if month == 11:
        promo_opts, promo_w = promo_by_season["nov"]
        has_promo = rng.random() < 0.55
    elif month == 12:
        promo_opts, promo_w = promo_by_season["dec"]
        has_promo = rng.random() < 0.45
    elif month == 1:
        promo_opts, promo_w = promo_by_season["jan"]
        has_promo = rng.random() < 0.40
    elif month in (3, 4, 5):
        promo_opts, promo_w = promo_by_season["spring"]
        has_promo = rng.random() < 0.32
    elif month in (6, 7, 8):
        promo_opts, promo_w = promo_by_season["summer"]
        has_promo = rng.random() < 0.30
    else:
        promo_opts, promo_w = promo_by_season["regular"]
        has_promo = rng.random() < 0.30
    if is_b2b:
        promo_code = ""
    elif has_promo:
        promo_code = weighted_choice(promo_opts, promo_w)
    elif rng.random() < 0.015:
        promo_code = "N/A"
    else:
        promo_code = ""

    picks = [int(rng.choice(elig, p=w)) for _ in range(n_items)]
    order_items = []
    has_lighting = False
    for pi in picks:
        p = products[pi]
        if p["category"] == "Lighting":
            has_lighting = True
        if is_b2b:
            qty = int(rng.integers(20, 61))
            unit_price = round(p["list_price"] * 0.80, 2)
            disc = float(round(rng.uniform(10, 25), 1))
        else:
            qty = int(rng.choice([1, 2, 3, 4, 5], p=[0.72, 0.19, 0.06, 0.025, 0.005]))
            if rng.random() < 0.12:
                unit_price = round(p["list_price"] * float(rng.uniform(0.94, 1.08)), 2)
            else:
                unit_price = p["list_price"]
            if promo_code in PROMO_BASE:
                base = PROMO_BASE[promo_code]
                disc = max(0.0, min(70.0, base + float(rng.uniform(-2, 5))))
            elif promo_code == "N/A":
                disc = 0.0
            elif rng.random() < 0.68:
                disc = 0.0
            else:
                disc = float(round(rng.uniform(5, 20), 1))
            if month == 11 and d.day >= 24 and disc > 0:
                disc = min(70.0, disc + 8.0)
        disc = round(disc, 1)
        order_items.append((p["product_id"], qty, unit_price, disc))
        items.append({"order_id": order_id, "product_id": p["product_id"], "quantity": str(qty),
                      "unit_price": f"{unit_price:.2f}", "discount_pct": f"{disc:.1f}"})

    # ----- status
    p_ret = 0.055 + (0.05 if has_lighting else 0.0) + (0.02 if d >= date(2025, 7, 1) else 0.0)
    p_ref, p_can, p_pen = 0.03, 0.04, 0.025
    p_comp = max(0.3, 1 - p_ret - p_ref - p_can - p_pen)
    status = weighted_choice(["completed", "returned", "refunded", "cancelled", "pending"],
                             [p_comp, p_ret, p_ref, p_can, p_pen])
    currency = CURRENCY[c["country"]]
    sales_ch = weighted_choice(SALES_CH, SALES_W)
    subtotal = sum(q * up * (1 - dc / 100) for _, q, up, dc in order_items)
    if is_b2b or sales_ch == "Store" or subtotal >= 120:
        shipping = 0.0
    else:
        shipping = float(rng.choice([4.95, 5.95, 7.95, 9.95], p=[0.2, 0.35, 0.3, 0.15]))
    cid = c["customer_id"]
    if c["dup_id"] and d > c["dup_signup"] and rng.random() < 0.30:
        cid = c["dup_id"]
    orders.append({
        "order_id": order_id, "customer_id": cid, "order_date_ref": d,
        "status": status, "currency": currency, "sales_channel": sales_ch,
        "promo_code": promo_code, "shipping_fee": shipping, "is_b2b": is_b2b,
        "_items": order_items,
    })

# -------- inject data errors / messiness
n_orph = int(len(orders) * 0.012)
for oi in rng.choice(len(orders), size=n_orph, replace=False):
    orders[int(oi)]["customer_id"] = f"CUST-{int(rng.integers(90001, 99999))}"

invalid_order_dates = set(rng.choice(len(orders), size=35, replace=False).tolist())
for oi in invalid_order_dates:
    orders[oi]["_invalid_date"] = str(weighted_choice(
        ["2025-02-30", "N/A", "0000-00-00", "unknown"], [0.35, 0.3, 0.2, 0.15]))

dup_idx = rng.choice(len(orders), size=150, replace=False)
out_rows = []
for i, o in enumerate(orders):
    date_str = o.get("_invalid_date") or fmt_date(o["order_date_ref"])
    if o["shipping_fee"] == "" or (rng.random() < 0.0002):
        ship = ""
    else:
        ship = f"{o['shipping_fee']:.2f}" if o["shipping_fee"] else "0.00"
    if rng.random() < 0.0001:
        cur = ""
    else:
        cur = o["currency"]
    row = {"order_id": o["order_id"], "customer_id": o["customer_id"], "order_date": date_str,
           "status": o["status"], "currency": cur, "sales_channel": o["sales_channel"],
           "promo_code": o["promo_code"], "shipping_fee": ship}
    out_rows.append(row)
for oi in dup_idx:
    out_rows.append(dict(out_rows[int(oi)]))

# a few blank shipping fees
for oi in rng.choice(len(out_rows), size=12, replace=False):
    out_rows[int(oi)]["shipping_fee"] = ""

for i in rng.choice(len(items), size=18, replace=False):
    items[int(i)]["quantity"] = str(-int(rng.integers(1, 4)))
for i in rng.choice(len(items), size=10, replace=False):
    items[int(i)]["unit_price"] = "0.00"
for i in rng.choice(len(items), size=6, replace=False):
    items[int(i)]["product_id"] = "P-9999"
for i in rng.choice(len(items), size=10, replace=False):
    items[int(i)]["discount_pct"] = ""
for i in rng.choice(len(items), size=4, replace=False):
    items[int(i)]["quantity"] = ""
for i in rng.choice(len(items), size=5, replace=False):
    items[int(i)]["unit_price"] = ""

pd.DataFrame(out_rows).to_csv(DATA / "orders.csv", index=False)
pd.DataFrame(items).to_csv(DATA / "order_items.csv", index=False)
save_state("orders_internal", orders)
save_state("invalid_order_dates", sorted(invalid_order_dates))
print(f"orders_rows={len(out_rows)} unique_orders={len(orders)} items={len(items)}")
