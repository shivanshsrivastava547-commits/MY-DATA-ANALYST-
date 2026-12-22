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

## 5. Products

### 5.1 Top products
| Product | Category | Revenue (USD) | Units | Margin % |
|---|---|---|---|---|
| P-1143 — Sage Clay Round Mirror | Decor | $244,873 | 924 | 45.1% |
| P-1147 — Marble Stoneware Round Mirror | Decor | $229,164 | 966 | 50.7% |
| P-1077 — Linen Glass Pillowcase Set | Textiles | $218,734 | 1018 | 44.0% |
| P-1094 — Matte Linen Sheet Set | Textiles | $196,529 | 997 | 51.8% |
| P-1120 — Amber Brass Floor Lamp | Lighting | $181,141 | 620 | 54.3% |
| P-1134 — Rustic Linen Round Mirror | Decor | $156,768 | 719 | 56.3% |
| P-1099 — Copper Metal Sheet Set | Textiles | $156,754 | 851 | 47.9% |
| P-1153 — Terracotta Bamboo Round Mirror | Decor | $144,710 | 707 | 54.6% |

### 5.2 Category performance
| Category | Units Sold | Revenue (USD) | Revenue Share % | Gross Margin % | Return Rate % | Tickets per 1k Orders |
|---|---|---|---|---|---|---|
| Decor | 18025 | $2,033,926 | 26.1% | 51.9% | 10.2% | 127.8% |
| Textiles | 20514 | $1,889,210 | 24.3% | 51.0% | 10.4% | 129.5% |
| Kitchen & Dining | 26456 | $1,790,382 | 23.0% | 55.0% | 10.4% | 126.9% |
| Lighting | 10827 | $1,174,518 | 15.1% | 54.8% | 14.8% | 226.0% |
| Home Fragrance | 29322 | $898,464 | 11.5% | 54.5% | 10.1% | 128.7% |

### 5.3 Lighting vs others
- **Lighting** gross margin: 54.8%; return rate: 14.8%; tickets per 1k orders: 226.0%
- Other categories average return rate: 10.3%; average tickets per 1k orders: 128.2%

### 5.4 Bottom margin products
| Product | Category | Margin % | Units |
|---|---|---|---|
| P-1122 — Rustic Clay Fairy Lights | Lighting | 40.7% | 673 |
| P-1119 — Woven Rattan String Lights | Lighting | 41.2% | 503 |
| P-1002 — Woven Velvet Reed Diffuser | Home Fragrance | 41.4% | 1152 |
| P-1141 — Sage Brass Round Mirror | Decor | 42.4% | 854 |
| P-1027 — Terracotta Linen Room Spray | Home Fragrance | 42.6% | 1197 |

- **9.7%** of total product revenue came from 2025 launches.

## 6. Discounts

### 6.1 Summary
- **8.7%** effective discount across completed items
- **54.6%** of items are discounted
- **52.6%** of discounted-item revenue
- **35.9%** of orders carry a promo
- Promo orders AOV: $188.33 (completed orders excluding bulk orders (>=20 units))
- Non-promo orders AOV: $214.20
- Promo margin: 49.9% vs non-promo margin: 56.0%

### 6.2 Discount buckets
| Bucket | Items | Revenue (USD) | Revenue Share % | Gross Margin % |
|---|---|---|---|---|
| 0% | 31679 | $3,691,207 | 47.4% | 57.8% |
| 1-15% | 22390 | $2,460,578 | 31.6% | 52.4% |
| 16-30% | 13637 | $1,474,744 | 18.9% | 44.6% |
| 31-50% | 2100 | $159,971 | 2.1% | 37.1% |
| >50% | 0 | $0 | 0.0% | 0.0% |

### 6.3 Top promo codes
| Code | Orders |
|---|---|
| WELCOME10 | 3952 |
| FREESHIP | 2041 |
| HOLIDAY15 | 1802 |
| VIP25 | 1510 |
| CLEARANCE30 | 1144 |
| BF20 | 1124 |
| SPRING15 | 831 |
| SUMMER10 | 793 |

## 7. Support tickets

### 7.1 Summary
- 5905 tickets (5899 with valid created_at)
- 134.2 tickets per 1,000 orders
- Avg first response: 13.9 hours; avg resolution: 45.1 hours
- CSAT avg: 3.93; CSAT response rate: 54.1%
- Open ticket share: 7.1%; SLA breach rate: 26.7%

### 7.2 Issue mix
| Issue | Count | Share % |
|---|---|---|
| Delivery delay | 1325 | 22.4% |
| Damaged item | 1162 | 19.7% |
| Product quality | 922 | 15.6% |
| Other | 902 | 15.3% |
| Return/refund | 838 | 14.2% |
| Wrong item | 404 | 6.8% |
| Account/login | 346 | 5.9% |

### 7.3 Priority mix
| Priority | Share % |
|---|---|
| Medium | 43.7% |
| Low | 28.1% |
| High | 19.8% |
| Urgent | 8.4% |

## 8. Anomalies

### 8.1 TikTok spend anomaly
- TikTok Nov 2025 spend: $173,441
- May–Oct 2025 median: $14,420
- Nov / median: 12.0
- TikTok 2025 total spend: $338,154
- Excess over normal: $159,021
- TikTok share of 2025 spend: 29.6%

### 8.2 Bulk orders
- 88 bulk orders; bulk revenue $373,327 = 4.7% of revenue
- Bulk AOV: $4,242; non-bulk AOV: $205

### 8.3 Return/refund by year
| Year | Return/Refund Rate % |
|---|---|
| 2023 | 10.7% |
| 2024 | 10.0% |
| 2025 | 10.9% |

### 8.4 Marketing efficiency
| Year | Spend (USD) | Revenue (USD) | Spend % of Revenue | Revenue per $1 Spend |
|---|---|---|---|---|
| 2023 | $372,798 | $1,396,203 | 26.7% | $3.75 |
| 2024 | $694,564 | $2,812,992 | 24.7% | $4.05 |
| 2025 | $1,140,607 | $3,688,134 | 30.9% | $3.23 |
- H2 2025 marketing spend grew 84.2% YoY while H2 revenue grew 5.9%
- Adjusted 2025 blended CAC: $136

## 9. Forecast

### 9.1 Forecast values
- Q1 2025 actual: $956,405
- Q4 2024 actual: $991,094
- Q4 2025 actual: $998,644
- Q1 2026 reference: $963,691
- Q1 2026 simple YoY: $1,253,950
- Acceptance range: $848,048 – $1,079,334 (Q1 2025 actual x (Q4 2025 / Q4 2024); a full-year YoY method gives the too-optimistic 1253950.01; any defensible method landing inside +/-12% of the reference is accepted)