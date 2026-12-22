# Expected Analysis & Answer Key — Harbor & Hearth FY2026 Growth Review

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
|---|---|---|---|---|
| 2023 | $1,396,203 | 6,337 | $220.33 | — |
| 2024 | $2,812,992 | 13,491 | $208.51 | 101.5% |
| 2025 | $3,688,134 | 16,980 | $217.20 | 31.1% |

- **2025 net revenue: $3,688,134** (+31.1% YoY); 2024 was +101.5% on 2023.
- **Growth decelerated sharply inside 2025**: H1 2025 $1,909,541 (**+68.4%** YoY) vs H2 2025 $1,778,593 (**+5.9%** YoY).
- Q4 share of annual revenue: 35.2% (2024) → 27.1% (2025); the holiday peak flattened in 2025.
- AOV (completed, including shipping): $214.55 blended; $208.51 (2024) → $217.20 (2025).
- Return + refund rate: **10.5%** of in-scope orders (3,068 returned + 1,270 refunded); cancelled 1,759, pending 1,086 excluded.
- **Bulk orders** (≥20 units): only 88 completed orders but $373,327 = **4.7% of revenue**, AOV $4,242 vs $0. They must be segmented out of D2C AOV.
- Top 3 revenue months: 2024-12 ($435,790), 2025-12 ($413,442), 2025-03 ($352,705).

### 2.2 Monthly net revenue and completed orders

| Month | 2024 revenue | 2024 orders | 2025 revenue | 2025 orders |
|---|---|---|---|---|
| 01 | $156,732 | 816 | $315,229 | 1,436 |
| 02 | $180,806 | 796 | $288,472 | 1,355 |
| 03 | $191,320 | 923 | $352,705 | 1,561 |
| 04 | $192,583 | 902 | $309,684 | 1,432 |
| 05 | $211,078 | 986 | $320,971 | 1,459 |
| 06 | $201,248 | 940 | $322,481 | 1,395 |
| 07 | $218,251 | 1,044 | $281,319 | 1,325 |
| 08 | $234,211 | 1,089 | $267,455 | 1,234 |
| 09 | $235,669 | 1,068 | $231,175 | 1,065 |
| 10 | $236,283 | 1,167 | $254,385 | 1,161 |
| 11 | $319,020 | 1,628 | $330,817 | 1,570 |
| 12 | $435,790 | 2,132 | $413,442 | 1,987 |

*(2023 monthly detail is in `ground_truth.json`; 2023 total = $1,396,203 on 6,337 orders.)*

---

## 3. Marketing efficiency & channel economics

### 3.1 Spend vs revenue trend

| Year | Marketing spend | Net revenue | Spend % of revenue | Revenue per $1 spend |
|---|---|---|---|---|
| 2023 | $372,798 | $1,396,203 | 26.7% | $3.75 |
| 2024 | $694,564 | $2,812,992 | 24.7% | $4.05 |
| 2025 | $1,140,607 | $3,688,134 | 30.9% | $3.23 |

- **H2 2025 marketing spend rose +84.2% YoY** ($375,525 → $691,851) while **H2 revenue grew only +5.9%** — the core efficiency problem.
- Reported 2025 spend +64.2% YoY; even after removing the TikTok anomaly (see §8) spend grew +41.3% while revenue grew +31.1%.
- New-customer acquisition slowed while spend rose: blended CAC $106.68 (2024) → **$158.20 (2025)**, +48%. Excluding the TikTok anomaly it is still **$136.14** (+28% vs 2024).

### 3.2 2024 acquisition cohorts — full 12-month LTV (complete window)

| Channel | 2024 spend | New customers | CAC | LTV12 | LTV / CAC | Payback month |
|---|---|---|---|---|---|---|
| Google Ads | $253,988 | 1,665 | $152.55 | $447.61 | 2.93× | 5 mo |
| Meta | $229,572 | 1,364 | $168.31 | $424.57 | 2.52× | 8 mo |
| TikTok | $99,719 | 537 | $185.70 | $435.84 | 2.35× | 9 mo |
| Email | $18,382 | 718 | $25.60 | $454.11 | 17.74× | 1 mo |
| Affiliate | $49,515 | 509 | $97.28 | $419.99 | 4.32× | 3 mo |
| Influencer | $43,387 | 203 | $213.73 | $373.04 | 1.75× | >12 mo |
| Organic | $0 | 1,267 | — (owned) | $448.07 | — | — |
| Referral | $0 | 248 | — (owned) | $436.98 | — | — |

- **Email** (CAC $25.60, LTV/CAC 17.74×, payback 1 mo) and **Affiliate** (4.32×, payback 3 mo) are the only clearly healthy paid channels.
- **Meta** (2.52×) and **TikTok** (2.35×) sit just under a 3× guardrail; **Influencer** (1.75×, no payback within 12 months) is the weakest.
- Organic and Referral carry no media spend and deliver 1,267 and 248 new customers respectively.

### 3.3 2025 CAC by channel (no LTV yet — annual window incomplete)

| Channel | 2024 CAC | 2025 spend | 2025 new customers | 2025 CAC | CAC change |
|---|---|---|---|---|---|
| Google Ads | $152.55 | $326,341 | 1,639 | $199.11 | +31% |
| Meta | $168.31 | $335,476 | 1,653 | $202.95 | +21% |
| TikTok | $185.70 | $338,154 | 904 | $374.06 | +101% |
| Email | $25.60 | $20,767 | 757 | $27.43 | +7% |
| Affiliate | $97.28 | $57,656 | 518 | $111.31 | +14% |
| Influencer | $213.73 | $62,214 | 378 | $164.59 | -23% |

- Total new customers: 3,732 (2023) → 6,511 (2024) → 7,210 (2025), only +10.7% in 2025 while spend rose +64.2% (reported).
- **TikTok 2025 CAC is distorted by the November spend anomaly**: reported $374.06; adjusted for the excess charge it is **$198.16** (see §8).
- Influencer CAC fell ($213.73 → $164.59) because volume rose, but its 2024 cohort LTV/CAC is still the worst.

---

## 4. Retention, cohorts and churn

### 4.1 2024 first-order cohorts by quarter

| Cohort | Customers | M1 | M3 | M6 | M12 |
|---|---|---|---|---|---|
| 2024-Q1 | 1,272 | 16.3% | 10.8% | 6.3% | 4.2% |
| 2024-Q2 | 1,454 | 16.4% | 11.9% | 11.1% | 3.1% |
| 2024-Q3 | 1,654 | 16.8% | 14.8% | 7.8% | 2.4% |
| 2024-Q4 | 2,131 | 19.3% | 11.2% | 6.1% | 6.0% |
| **2024 overall** | **6,511** | **17.4%** | **12.2%** | **7.7%** | **4.1%** |

- Month-1 repeat purchase is ~17.4% and falls to 4.1% by month 12 — the brand buys customers well enough but does not keep them.
- **71.2%** of the 2024 cohort placed a second completed order within 12 months (cumulative), yet monthly retention decays quickly (the 12-month repeat is spread thin across the year).
- **Churn: 81.5%** of the 6,511 customers who first purchased in 2024 H1 had **no completed order on/after 2025-07-04** (no purchase in the trailing ~6 months).

### 4.2 Churn by acquisition channel (2024 H1 cohort)

| Channel | Customers | Churn rate |
|---|---|---|
| Google Ads | 1,665 | 82.0% |
| Meta | 1,364 | 81.4% |
| Organic | 1,267 | 80.0% |
| Email | 718 | 80.5% |
| TikTok | 537 | 83.1% |
| Affiliate | 509 | 82.9% |
| Referral | 248 | 80.2% |
| Influencer | 203 | 83.7% |

- Churn is remarkably uniform (~80–84%) across channels: the retention problem is product/lifecycle-wide, not a traffic-quality issue.
- In 2025, **9,770 of 16,980 completed orders (57.5%) came from repeat customers** — existing customers already carry most volume, so small retention gains compound.

---
