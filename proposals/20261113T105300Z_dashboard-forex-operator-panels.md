# Dashboard: forex operator panels, using what is already vendored
Status: PROPOSED — awaiting owner review | Domain: dashboard/UI | Date: 2026-11-13 | Author: atlas-dashboard-scout

## Question
Owner, 2026-11-13 (Turkish, verbatim): "Dashboard’la ilgili de çalışmalar yap daha da profesyonelleştir kullanacağın atlas için tüm kaynaklar githubda en yüksek yıldızlı olanlar olabilir onları kullanabilirsin"

## 1. Current state (FACT, from the repo)
- Server: FastAPI in `web_app.py`.
  - The HTML templates are served at `/home`, `/trading`, `/governance`, `/system`, `/security` and `/hq` (`web_app.py:1943-1954`). The rest are in `templates/`.
  - JSON endpoints include `/api/portfolio` (`:2625`), `/api/candles` (`:2508`), `/api/risk-accounting` (`:2720`), `/api/execution-gates` (`:2784`), `/api/system-integrity` (`:2752`), `/api/agent-evidence` (`:2653`), `/api/liveness` and `/api/readiness`.
- Assets load only through a loopback-guarded `/assets/{name}` allowlist (`web_app.py:221-235, 2816-2831`). The Content-Security-Policy is `script-src 'self' 'unsafe-inline'` with `connect-src 'self'` (`:258-264`). There is no CDN reference.
- Vendored, with hashes, in `static/vendor/VENDORED_ASSETS.json`:
  - AdminLTE 4.9.1 (MIT), which carries Bootstrap 5.3 CSS.
  - Chart.js 4.5.1 (MIT).
  - TradingView lightweight-charts 4.2.3 (Apache-2.0).
  - three.js 0.185.1 (MIT).
- Lightweight-charts is already in use: `templates/trading.html:26` loads it, and line 56 draws 1-minute candles with trade markers. Chart.js draws the sparkline and telemetry bars.
- The pages use inline `fetch` plus a `getJSON` helper (`trading.html:69`, `home.html:108`). There is no SSE or htmx in the templates.
- `home.html` already has:
  - KPI tiles for equity, starting capital and cash (`:57, 172-173`).
  - Drawdown against warning, restrict and halt levels (`trading.html:171-174`, `home.html:191-195`).
  - A price-staleness indicator (`home.html:200-222`).
  - A cumulative closed-trade P/L curve of the last 50 trades (`home.html:67, 156`).
- Every page carries its own copy-pasted `.pane`/`.wrap` CSS (for example `trading.html:18-20`, `governance.html:20-22`, `system.html:22-24`).
- Trading text is still crypto-flavoured: "Coin" column headers, "Binance'ten aldığı gerçek mum" (`trading.html:63, 117`), "aynı coinde" (`postmortem.html:63`).

## 2. Gaps (INFERENCE from greps; not a full read of every template)
A grep of `web_app.py` and `templates/` found no `margin_level`, `EXIT_GUARD`, session-countdown or `"side"` handling. So the following appear absent:
1. A margin level gauge, with the 100 % stop-out line shown.
2. An open-positions table with a long/short side. The "Kapanan işlemler" table is closed trades only, with a "Coin" column.
3. A session open/close countdown (Sunday 17:00 to Friday 17:00 New York; the 60-minute no-new-risk window; the 30-minute close-out window).
4. An exit-guard alert panel (`EXIT_GUARD_EXIT_NOT_EXECUTED`, pending-price alerts).
5. A risk-rejection feed.
6. A true equity and drawdown time series. The existing curve is closed-trade P/L only.
7. Duplicated CSS across templates, and crypto wording that should say forex pair.
8. Whether the backend already exposes these fields is UNKNOWN — requires verification.

Added by the calling session (FACT, Task 031): a depleted FOREX account (equity at or below zero) is shown by `/api/risk-accounting` as `RISK_STATE_INVALID`, because the dashboard loads the risk state without the leveraged-book flag. It does not look healthy, but it does not say what happened. Phase A should show `ACCOUNT_DEPLETED` explicitly.

## 3. Candidates
Star counts and licences were read from each repo's GitHub page on 2026-11-13. Release recency could not be established for any candidate.

| Candidate | Repo | Stars (approx.) | Licence | Vendorable, no build | Verdict |
|---|---|---|---|---|---|
| lightweight-charts (vendored 4.2.3) | tradingview/lightweight-charts | 17.9k | Apache-2.0 | Yes (already) | Use for the equity/drawdown curve. Do not upgrade to v5 in this work. |
| Chart.js (vendored 4.5.1) | chartjs/Chart.js | UNKNOWN | MIT (Atlas manifest) | Yes (already) | Margin gauge and rejection counts. |
| uPlot | leeoniya/uPlot | 10.6k | MIT | Yes | REJECT: duplicates two vendored charting libraries. |
| Apache ECharts | apache/echarts | 67.7k | Apache-2.0 | Probably | REJECT: heavy and redundant. |
| htmx | bigskysoftware/htmx | 49.6k | UNKNOWN (not read from LICENSE) | Yes | REJECT for now: `fetch` polling already works. |
| SSE (`EventSource`) | web standard | n/a | n/a | Yes | DEFER: polling suffices at this scale. |
| FreqUI | freqtrade/frequi | 1.1k | GPL-3.0 | No (Node build) | Layout ideas only. Copy no code. |
| Grid libraries | not fetched | UNKNOWN | UNKNOWN | UNKNOWN | Not evaluated; Bootstrap tables suffice for tens of rows. |

## 4. Recommended minimal set (RECOMMENDATION)
Add no new third-party code. The gap is missing forex panels and inconsistent styling, not missing libraries. Everything below is possible with the vendored AdminLTE/Bootstrap, Chart.js and lightweight-charts.

## 5. Phased plan (small, independently testable, most valuable first)
UI work never delays Core. Phase placement is a suggestion; the owner or the registry decides.

**Phase A — Exit-guard and rejection alerts panel**
- What: a banner and list on `/home` showing `EXIT_GUARD_EXIT_NOT_EXECUTED`, pending-price alerts, `ACCOUNT_DEPLETED` and recent risk rejections, with timestamps.
- Why: these are the events an operator of a leveraged book must not miss; the page shows none today.
- Where: Observability, within the existing phases.
- Dependencies: a read-only endpoint exposing these events (UNKNOWN whether one exists).
- Risk: low. Must show "no data" explicitly, never a healthy look when the feed is unavailable.
- Cost: small. Alternative: link to the existing event feed. Decision: ACCEPT (recommendation).

**Phase B — Margin level and open-positions table (long/short)**
- What: a margin level gauge with the 100 % stop-out line, plus cash, used margin and unrealized P/L; a positions table with pair, side, size, entry, mark, unrealized P/L, and stale-price marks.
- Why: the forex invariants are invisible today.
- Where: Observability / Execution.
- Dependencies: margin and position fields in `/api/portfolio` (UNKNOWN whether present).
- Risk: medium. A missing field must render "N/A", never 0 or a healthy colour (NB-4 spirit).
- Cost: small to medium. Alternative: a text-only margin line. Decision: ACCEPT.

**Phase C — Session countdown**
- What: time to the next session open or close in New York time, with the 60-minute and 30-minute windows highlighted.
- Why: the operator sees why trading is or is not allowed.
- Where: Observability.
- Dependencies: a server-supplied value from `atlas_finance/forex` (never duplicated client-side).
- Risk: DST and holiday errors if duplicated. Cost: small. Alternative: only "session: open/closed". Decision: ACCEPT, server-sourced only.

**Phase D — Equity and drawdown curve**
- What: an equity area series and a drawdown pane as the headline chart, with warning, restrict and halt lines.
- Why: the standard operator view.
- Where: Observability.
- Dependencies: an equity snapshot time series; UNKNOWN whether one is persisted. If not, a Core-side change comes first. Never synthesise intermediate points.
- Risk: empty, single-point and gapped data. Cost: medium. Alternative: keep the current curve, clearly labelled. Decision: ACCEPT if the data exists, otherwise DEFER.

**Phase E — Shared stylesheet and forex wording**
- What: one local stylesheet for the duplicated CSS; crypto terms renamed to forex terms.
- Why: consistency and maintainability.
- Where: UI polish, last.
- Dependencies: an allowlist entry in the assets route.
- Risk: low, but every page is touched. Cost: small to medium. Alternative: leave as is. Decision: ACCEPT (lowest priority).

**Deferred:** SSE push, htmx, lightweight-charts v5, any grid library, uPlot, ECharts. A v5 upgrade would be a separate CRITICAL supply-chain proposal.

## 6. Risks
- New third-party JavaScript is a supply-chain change (CRITICAL tier). The plan avoids it.
- Panels backed by missing fields can mislead if they default to zero or green. Every panel needs an unavailable state; agent-vote views must show missing agents against the expected roster (NB-5).
- Client-side session or time math can diverge from `atlas_finance/forex`.
- FreqUI is GPL-3.0: inspiration only.

## 7. What was NOT verified (UNKNOWN — requires verification)
- Which backend fields exist for margin level, position side, session state, exit-guard events and an equity time series.
- The full contents of the templates (only grep hits were read).
- Stars and release dates for Chart.js; release recency for every candidate; htmx's licence; bundle sizes; security advisories.
- Offline and Windows behaviour (inferred from the vendored-asset design, not tested).

## 8. Open questions for the owner
1. Is a persisted equity time series acceptable to add on the Core side, or should Phase D wait?
2. May the read-only API additions (margin, positions, session, guard events) go through the normal tiers as separate items?
3. Is a lightweight-charts v5 upgrade wanted at all?
