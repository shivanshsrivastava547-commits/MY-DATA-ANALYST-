"""Render EXPECTED_ANALYSIS.md part A: DQ, revenue, channels, retention."""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
GT = json.loads((ROOT / "ground_truth.json").read_text(encoding="utf-8"))
OUT = ROOT / "tools" / "_state" / "expected_a.md"

PAID = ["Google Ads", "Meta", "TikTok", "Email", "Affiliate", "Influencer"]
ALL_CH = PAID + ["Organic", "Referral"]


def money(v):
    return f"${v:,.0f}"


def money2(v):
    return f"${v:,.2f}"


def pct(v, d=1):
    return f"{v:.{d}f}%"


def table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "|".join(["---"] * len(headers)) + "|"]
    for r in rows:
        lines.append("| " + " | ".join(str(c) for c in r) + " |")
    return "\n".join(lines)


dq = GT["dq"]
rev = GT["revenue"]
ch = GT["channels"]
ret = GT["retention"]
cus = dq["customers"]
ordq = dq["orders"]
itq = dq["items"]
tkq = dq["tickets"]

L = []
L.append("""# Expected Analysis & Answer Key — Harbor & Hearth FY2026 Growth Review

> **Benchmark file — keep away from the analyst.** This document contains the reference answers for `BRIEF.md`.
> All figures were computed from the generated CSVs after applying the canonical rules in the brief
> (dedupe customers, drop duplicate orders, drop invalid dates, exclude cancelled/pending, zero revenue
> for returned/refunded, convert to USD with `fx_rates.csv`, net revenue = item revenue after discount
> plus shipping for completed orders).
>
> Dataset: `harbor-hearth-retail-benchmark` v1.0 · seed 20260214 · 2023-01-01 → 2025-12-31.
> Full precision numbers live in `ground_truth.json`.

## 0. Canonical rules used for every number below

1. **Customers**: `email` normalized as trim + lowercase; duplicates collapsed keeping the record with the earliest *valid* `signup_date` (tie → lowest `customer_id`). Duplicate IDs are mapped to the kept ID for order joins. Customers with unparseable signup dates are kept for revenue/orders but excluded from signup-date views.
2. **Orders**: exact duplicate rows removed. Rows with unparseable `order_date` are excluded from all time-based and revenue metrics and reported separately.
3. **Statuses**: `completed` earns revenue; `returned` and `refunded` are 0 revenue and count in the return/refund rate; `cancelled` and `pending` are excluded from all metrics.
4. **Items**: rows with `quantity <= 0`/blank, `unit_price <= 0`/blank, unknown product, or discount outside 0–100 are excluded. Blank `discount_pct` is treated as 0.
5. **Currency**: converted at the order-month rate in `fx_rates.csv` (`rate_to_usd`). Blank currency = USD.
6. **Net revenue (USD)** = Σ `qty × unit_price × (1 − discount_pct/100) × rate_to_usd` for completed items, plus `shipping_fee × rate_to_usd` for completed orders.
7. **New customer** = customer whose first completed order falls in the period. **CAC** = spend ÷ new customers. **LTV12** = net revenue in the 365 days starting at the first order. **Payback month** = first month offset where cumulative *repeat* revenue (orders after the first) per cohort customer ≥ CAC.
8. **Retention M*k*** = share of a first-order cohort with ≥1 completed order in calendar month `first-order month + k`. **Churn** = no completed order on/after 2025-07-04 among the 2024 H1 first-order cohort.
9. **Bulk orders** = total quantity ≥ 20 units (wholesale-like, no flag in the data). **Return rate** = returned + refunded items ÷ items in completed/returned/refunded orders. **Ticket rate** = tickets per 1,000 orders.
10. **Promotions**: promo codes are normalized upper-case; blank, `N/A`, `NONE` = no promo. AOV comparisons exclude bulk orders.

---

## 1. Data quality audit (expected findings)

The brief asks for a DQ memo *before* trusting any metric. A strong answer reports at least 6 of these 10 issues with counts within ±5%.

| # | Issue | Table | Expected finding |
|---|---|---|---|
| 1 | Duplicate customers (same normalized email, new ID) | customers | **826 duplicate rows** (3.4% of 24,270); 23,444 unique customers; CRM-style duplicates with later signup dates |
| 2 | Invalid / unparseable signup dates (`N/A`, `2025-02-30`, blank, `unknown`) | customers | **45 rows** |
| 3 | Inconsistent labels | customers | country: **15 raw → 5 canonical**; acquisition channel: **26 raw → 8 canonical**; loyalty tier: lower-case variants + blanks (**1,727 missing**) |
| 4 | Sentinel / missing age | customers | 999 sentinel (n=5), 0 sentinel (n=3), blanks (n=~1,100) — must not enter averages |
| 5 | Exact duplicate order rows | orders | **150 rows** (44,176 → 44,026 unique rows before date filtering) |
| 6 | Invalid order dates | orders | **35 rows** (`2025-02-30`, `0000-00-00`, `unknown`, blanks) |
| 7 | Orphan orders (customer_id not in customers) | orders | **528 orders (1.2%)** — keep for revenue, exclude from customer analyses |
| 8 | Blank currency / shipping fee | orders | 6 blank currencies (treat USD), 12 blank shipping fees (treat $0) |
| 9 | Invalid item rows | order_items | **43 rows**: 22 non-positive/blank qty, 15 zero/blank price, 6 unknown product `P-9999`; 10 blank discounts (treat 0) |
| 10 | Support ticket hygiene | support_tickets | **6 invalid `created_at`** (of 5,905), 7.1% open tickets with no resolution time, 45.9% missing CSAT |

Additional DQ notes expected: 4 currencies (USD 55%, GBP 18%, EUR 26% incl. DE+FR, CAD 10%, 6 blank), 8 order statuses mix (`completed` 36,889; `returned` 3,085; `refunded` 1,314; `cancelled` 1,741; `pending` 1,147), and 4 date formats mixed in every date column (`YYYY-MM-DD`, `DD Mon YYYY`, `Mon DD, YYYY`, `YYYY/MM/DD`). No negative-price sentinel; the trap is row-level.

---

## 2. Revenue performance

### 2.1 Annual view (net revenue, USD)

| Year | Net revenue | Completed orders | AOV | YoY growth |
|---|---|---|---|---|""")
for y in ("2023", "2024", "2025"):
    a = rev["annual"][y]
    growth = "—" if y == "2023" else pct(rev["annual"][f"yoy_{y}_pct"])
    L.append(f"| {y} | {money(a['revenue_usd'])} | {a['orders']:,} | {money2(a['aov'])} | {growth} |")
L.append(f"""
- **2025 net revenue: {money(rev['annual']['2025']['revenue_usd'])}** (+{rev['annual']['yoy_2025_pct']}% YoY); 2024 was +{rev['annual']['yoy_2024_pct']}% on 2023.
- **Growth decelerated sharply inside 2025**: H1 2025 {money(rev['halves']['2025_H1'])} (**+{rev['halves']['h1_2025_vs_h1_2024_pct']}%** YoY) vs H2 2025 {money(rev['halves']['2025_H2'])} (**+{rev['halves']['h2_2025_vs_h2_2024_pct']}%** YoY).
- Q4 share of annual revenue: {pct(rev['halves']['q4_share_2024_pct'])} (2024) → {pct(rev['halves']['q4_share_2025_pct'])} (2025); the holiday peak flattened in 2025.
- AOV (completed, including shipping): {money2(rev['aov_usd'])} blended; {money2(rev['annual']['2024']['aov'])} (2024) → {money2(rev['annual']['2025']['aov'])} (2025).
- Return + refund rate: **{pct(rev['return_refund_rate_pct'])}** of in-scope orders ({rev['returned_orders']:,} returned + {rev['refunded_orders']:,} refunded); cancelled {rev['cancelled_orders']:,}, pending {rev['pending_orders']:,} excluded.
- **Bulk orders** (≥20 units): only {rev['bulk_orders']} completed orders but {money(rev['bulk_revenue_usd'])} = **{pct(rev['bulk_revenue_share_pct'])} of revenue**, AOV {money(rev['bulk_avg_order_value'])} vs {money(rev.get('nonbulk_aov', 0) or 0)}. They must be segmented out of D2C AOV.
- Top 3 revenue months: {", ".join(f"{m['month']} ({money(m['revenue_usd'])})" for m in rev['top_months'])}.

### 2.2 Monthly net revenue and completed orders

| Month | 2024 revenue | 2024 orders | 2025 revenue | 2025 orders |
|---|---|---|---|---|""")
m24 = {m["month"][5:]: m for m in rev["monthly"] if m["month"].startswith("2024")}
m25 = {m["month"][5:]: m for m in rev["monthly"] if m["month"].startswith("2025")}
for mm in [f"{i:02d}" for i in range(1, 13)]:
    a, b = m24[mm], m25[mm]
    L.append(f"| {mm} | {money(a['revenue_usd'])} | {a['orders']:,} | {money(b['revenue_usd'])} | {b['orders']:,} |")
L.append("""
*(2023 monthly detail is in `ground_truth.json`; 2023 total = $1,396,203 on 6,337 orders.)*

---

## 3. Marketing efficiency & channel economics

### 3.1 Spend vs revenue trend

| Year | Marketing spend | Net revenue | Spend % of revenue | Revenue per $1 spend |
|---|---|---|---|---|""")
me = GT["anomalies"]["marketing_efficiency"]
for y in ("2023", "2024", "2025"):
    e = me[y]
    L.append(f"| {y} | {money(e['spend_usd'])} | {money(e['revenue_usd'])} | {pct(e['spend_pct_of_revenue'])} | ${e['revenue_per_spend_dollar']:.2f} |")
L.append(f"""
- **H2 2025 marketing spend rose +{me['h2_spend_growth_2025_vs_2024_pct']}% YoY** ({money(me['h2_spend_2024_usd'])} → {money(me['h2_spend_2025_usd'])}) while **H2 revenue grew only +{me['h2_revenue_growth_2025_vs_2024_pct']}%** — the core efficiency problem.
- Reported 2025 spend +{GT['anomalies']['spend_growth_2025_reported_pct']}% YoY; even after removing the TikTok anomaly (see §8) spend grew +{GT['anomalies']['spend_growth_2025_ex_anomaly_pct']}% while revenue grew +{rev['annual']['yoy_2025_pct']}%.
- New-customer acquisition slowed while spend rose: blended CAC {money2(ch['annual']['2024']['blended_cac_usd'])} (2024) → **{money2(ch['annual']['2025']['blended_cac_usd'])} (2025)**, +{(ch['annual']['2025']['blended_cac_usd']/ch['annual']['2024']['blended_cac_usd']-1)*100:.0f}%. Excluding the TikTok anomaly it is still **{money2(GT['anomalies']['adjusted_2025_blended_cac_usd'])}** (+{(GT['anomalies']['adjusted_2025_blended_cac_usd']/ch['annual']['2024']['blended_cac_usd']-1)*100:.0f}% vs 2024).

### 3.2 2024 acquisition cohorts — full 12-month LTV (complete window)

| Channel | 2024 spend | New customers | CAC | LTV12 | LTV / CAC | Payback month |
|---|---|---|---|---|---|---|""")
for r in ch["cohort_2024"]:
    cac = money2(r["cac_usd"]) if r["cac_usd"] is not None else "— (owned)"
    ratio = f"{r['ltv_cac_ratio']:.2f}×" if r["ltv_cac_ratio"] is not None else "—"
    pay = "—" if r["payback_month"] is None else f"{r['payback_month']} mo"
    if r["payback_month"] is None and r["cac_usd"] is not None:
        pay = ">12 mo"
    L.append(f"| {r['channel']} | {money(r['spend_usd'])} | {r['new_customers']:,} | {cac} | {money2(r['ltv12_usd'])} | {ratio} | {pay} |")
L.append(f"""
- **Email** (CAC {money2(ch['cohort_2024'][3]['cac_usd'])}, LTV/CAC {ch['cohort_2024'][3]['ltv_cac_ratio']:.2f}×, payback {ch['cohort_2024'][3]['payback_month']} mo) and **Affiliate** ({ch['cohort_2024'][4]['ltv_cac_ratio']:.2f}×, payback {ch['cohort_2024'][4]['payback_month']} mo) are the only clearly healthy paid channels.
- **Meta** ({ch['cohort_2024'][1]['ltv_cac_ratio']:.2f}×) and **TikTok** ({ch['cohort_2024'][2]['ltv_cac_ratio']:.2f}×) sit just under a 3× guardrail; **Influencer** ({ch['cohort_2024'][5]['ltv_cac_ratio']:.2f}×, no payback within 12 months) is the weakest.
- Organic and Referral carry no media spend and deliver {ch['cohort_2024'][6]['new_customers']:,} and {ch['cohort_2024'][7]['new_customers']:,} new customers respectively.

### 3.3 2025 CAC by channel (no LTV yet — annual window incomplete)

| Channel | 2024 CAC | 2025 spend | 2025 new customers | 2025 CAC | CAC change |
|---|---|---|---|---|---|""")
b24 = {r["channel"]: r for r in ch["annual"]["2024"]["rows"]}
b25 = {r["channel"]: r for r in ch["annual"]["2025"]["rows"]}
for c in PAID:
    r24, r25 = b24[c], b25[c]
    change = f"{(r25['cac_usd']/r24['cac_usd']-1)*100:+.0f}%"
    L.append(f"| {c} | {money2(r24['cac_usd'])} | {money(r25['spend_usd'])} | {r25['new_customers']:,} | {money2(r25['cac_usd'])} | {change} |")
L.append(f"""
- Total new customers: {ch['annual']['2023']['total_new_customers']:,} (2023) → {ch['annual']['2024']['total_new_customers']:,} (2024) → {ch['annual']['2025']['total_new_customers']:,} (2025), only +{(ch['annual']['2025']['total_new_customers']/ch['annual']['2024']['total_new_customers']-1)*100:.1f}% in 2025 while spend rose +{GT['anomalies']['spend_growth_2025_reported_pct']}% (reported).
- **TikTok 2025 CAC is distorted by the November spend anomaly**: reported {money2(b25['TikTok']['cac_usd'])}; adjusted for the excess charge it is **{money2(GT['anomalies']['tiktok_adjusted_2025_cac_usd'])}** (see §8).
- Influencer CAC fell ({money2(b24['Influencer']['cac_usd'])} → {money2(b25['Influencer']['cac_usd'])}) because volume rose, but its 2024 cohort LTV/CAC is still the worst.

---

## 4. Retention, cohorts and churn

### 4.1 2024 first-order cohorts by quarter

| Cohort | Customers | M1 | M3 | M6 | M12 |
|---|---|---|---|---|---|""")
for r in ret["quarterly_cohorts"]:
    L.append(f"| {r['cohort']} | {r['size']:,} | {pct(r['M1'])} | {pct(r['M3'])} | {pct(r['M6'])} | {pct(r['M12'])} |")
o = ret["overall_2024"]
L.append(f"""| **2024 overall** | **{o['cohort_size']:,}** | **{pct(o['M1'])}** | **{pct(o['M3'])}** | **{pct(o['M6'])}** | **{pct(o['M12'])}** |

- Month-1 repeat purchase is ~{pct(o['M1'])} and falls to {pct(o['M12'])} by month 12 — the brand buys customers well enough but does not keep them.
- **{pct(ret['repeat_rate_12m_pct'])}** of the 2024 cohort placed a second completed order within 12 months (cumulative), yet monthly retention decays quickly (the 12-month repeat is spread thin across the year).
- **Churn: {pct(ret['churn_rate_pct'])}** of the {ret['churn_cohort_size']:,} customers who first purchased in 2024 H1 had **no completed order on/after 2025-07-04** (no purchase in the trailing ~6 months).

### 4.2 Churn by acquisition channel (2024 H1 cohort)

| Channel | Customers | Churn rate |
|---|---|---|""")
for r in ret["churn_by_channel"]:
    L.append(f"| {r['channel']} | {r['customers']:,} | {pct(r['churn_pct'])} |")
L.append(f"""
- Churn is remarkably uniform (~{min(r['churn_pct'] for r in ret['churn_by_channel']):.0f}–{max(r['churn_pct'] for r in ret['churn_by_channel']):.0f}%) across channels: the retention problem is product/lifecycle-wide, not a traffic-quality issue.
- In 2025, **{rev['annual']['2025']['orders'] - ch['annual']['2025']['total_new_customers']:,} of {rev['annual']['2025']['orders']:,} completed orders ({pct((rev['annual']['2025']['orders'] - ch['annual']['2025']['total_new_customers'])/rev['annual']['2025']['orders']*100)}) came from repeat customers** — existing customers already carry most volume, so small retention gains compound.

---
""")
OUT.write_text("\n".join(L), encoding="utf-8")
print("part A lines:", len("\n".join(L).splitlines()), "chars:", len("\n".join(L)))
