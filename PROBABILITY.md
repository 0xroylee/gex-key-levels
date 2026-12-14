# Intraday price probabilities

The horizontal profile estimates outcomes through the end of the US regular session. Values are conditional model estimates. An option-implied distribution can differ materially from the frequencies observed in the market. See the [Bank of England discussion of implied and realized distributions](https://www.bankofengland.co.uk/working-paper/2012/estimating-probability-distributions-of-future-asset-prices).

## Reading the chart

- **Close** gives the mass between the two prices printed on each row. The detail view reports mass outside the displayed bands. The visible rows are never rescaled to sum to 100%.
- **Touch** gives the chance of reaching each row's price at least once from the forecast time through the close. Multiple levels can be reached. Upper and lower touches can both occur.
- **Range** gives the chance of staying strictly between two prices throughout the remaining session. These intervals can overlap. Range rows are ordered by width. Close and Touch rows use the same vertical price scale as the adjacent GEX bars.
- **Auto** centers up to 21 bins on the quote, typically covering roughly five standard deviations in total. Fixed steps are in dollars. Strike mode uses midpoints between consecutive strikes. Very few strikes can leave too little data to draw a distribution.
- The compact summary shows the highest-mass displayed closing band, central 68% closing interval, probabilities of closing above and below the snapshot price, and containment between the strongest negative exposure below and positive exposure above that price. These are distinct events. A central closing interval does not imply the price will stay inside it all day.

Select **Probability ↗** to inspect 95% bounds, reference prices, a custom target or range, and the model diagnostics. Click a price for its target probabilities. In Range mode click below and above spot on the left chart to set boundaries, or enter two comma-separated prices. Symmetric mode accepts a percentage on either side of spot.

When a GEX model is available, a gold marker gives the IV baseline and a blue bar gives the adjusted estimate. Expand to see both bars. Hover for the difference in percentage points. The expiry comparison control keeps its original two GEX panels. The probability details remain accessible. PNG export retains the original GEX report format.

## Inputs and limitations

- The clock uses the existing XNYS calendar, including holidays and early closes. Check the [NYSE calendar](https://www.nyse.com/markets/hours-calendars) for session hours. The model targets the regular cash close even for contracts with different settlement conventions.
- The collector requests the session expiry and that week's Friday expiry, moved back to the last trading day for a Friday holiday. It counts a shared expiry once. It uses available Yahoo chains and keeps the full-expiry comparison on demand. The left probability profile sums signed GEX by strike across the targeted chains that were available. The original dashboard metrics retain their near-expiry definition.
- IV uses the nearest three usable strikes on each side (calls and puts), within 3% of spot. The two side medians are averaged. Missing same-day IV falls back to the weekly IV, explicitly labeled. Annualized IVs outside 0.5%–500%, missing quote timestamps and live quotes over 15 minutes old are excluded. Yahoo's chain data and open interest can lag the underlying. The quote timestamp does not certify freshness of the options.
- The model assumes constant volatility, continuous lognormal paths and no jumps. Time is remaining trading seconds divided by 252 × 6.5 hours. The log return has mean `(rate - dividend yield - IV²/2) × time` and standard deviation `IV × sqrt(time)`. Close integrates the normal distribution, Touch uses the reflection principle with drift, and Range integrates the two absorbing barrier transition density by reflected images. Tests compare the latter with an independent zero-drift series. Scaling weekly IV ignores the timing of earnings, gaps and other discrete events.
- A missing estimate stays unavailable. Premarket and next-session previews use the full regular session horizon and may use a prior quote up to four days old. They omit overnight gap risk. After hours, the last completed session takes priority when available. Use the date picker to inspect the next preview. Elapsed session forecasts are labeled for review. A stale estimate remains timestamped and is removed from the main price profile.
- Demo mode shows a labeled synthetic scenario at 22% IV using demo levels. It cannot train the model or supply historical results.

## Recording and replay

Collection runs locally while the Yahoo dashboard is open and network access is enabled. Set core symbols in **••• → Tracking list**. The default is SPY, QQQ, NVDA, SPX and NDX plus the selection. Refresh intervals are targets subject to provider pacing, availability and foreground work.

| Data | Selected | Other core tickers |
| --- | --- | --- |
| Regular-session option observations | 5 min | 15 min |
| One-minute price bars | Fetch each minute | Fetch each 15 min |

Pausing automatic refresh stops periodic collection. Selecting a symbol or manually refreshing can still request an estimate. No system background service is installed. The database is `forecasts.sqlite3` under the configured data directory. Collection prunes records older than 365 days. No user history is submitted to GitHub.

The slider selects stored observations. **Latest** returns to automatic selection. The mini chart shows the 68% closing interval and spot over time. The change indicator compares upside probabilities at successive snapshot prices. Live predictions retain their original IV, levels, per-mode fitted coefficients, validation scores and benchmark event probabilities. Replaying interactive targets uses those stored parameters. Imported observations are reconstructed as IV-only baselines.

Final comparisons use the last regular-session minute's close as a proxy for the closing print. Range and touch evaluation use subsequent complete one-minute bars only, starting at the next whole minute for a mid-minute forecast. Missing minutes suppress path results. A movement inside the excluded fraction of the first minute can be missed. Final bars may only become available on a later poll or restart.

## When GEX estimates appear

Each symbol and mode is evaluated separately. The candidate changes IV by a factor of `exp(coefficient × signal)`. The signal averages normalized signed GEX across usable expiries, with exponentially decreasing strike weights on a 2% spot scale. Candidate coefficients are 0, ±0.15 and ±0.30. Zero represents the IV baseline.

Use up to 90 prior session dates, taking one regular-session observation nearest each session midpoint. The evaluation grid uses the IV baseline's log-price distances of 0.5, 1 and 1.5 standard deviations. Close scores terminal containment, Touch scores both individual boundaries and Range scores continuous containment. The bucket and custom-target estimates share the corresponding mode's fitted volatility. Individual strikes and times of day have no independent validation.

After 15 usable training sessions, each test day uses a fit on up to 40 **earlier** sessions. The latest 40 test days contribute to the rolling comparison. Display requires at least 20 test days, a nonzero current fit, a Brier score more than 2% lower than IV, and five-bin expected calibration error at most 0.10 and no more than 0.01 worse than IV. A lower Brier score is better. See [probability calibration and scoring](https://scikit-learn.org/stable/modules/calibration.html). Status counts show held-out days and total usable days. A failed gate returns that mode to IV. These are screening thresholds, not evidence of profitability or a guarantee of future accuracy.

## Optional import

Use `python -m gex --import-history history.jsonl` with the same `--config` as the dashboard. The command runs offline. Supply a JSON object per line, using Unix seconds, New York session dates, annualized IVs and carry as fractions, and GEX in the dashboard's signed millions per 1% move. Minute arrays are start time, open, high, low, close. The following synthetic example illustrates the format. Use a separate test configuration for sample data.

```jsonl
{"observation":{"symbol":"SPY","at":1796849940,"quote":1796849940,"opening":1796826600,"closing":1796850000,"spot":610,"iv":0.2,"expiry":"2026-12-09","carry":0.04,"levels":{"2026-12-09":[[608,-3],[612,5]],"2026-12-11":[[607,-2],[614,4]]},"ivs":{"2026-12-09":0.2,"2026-12-11":0.22}}}
{"symbol":"SPY","minute":[1796849940,610,612,609,611]}
```

Use only trusted, timestamped, completed-session inputs available at the stated observation time. Optional `previous` and `first` fields specify the previous close and opening price. Only one observation per symbol, session and second and one bar per symbol and minute are kept. Duplicates preserve the original. Invalid records roll back the import. Imported observations can affect subsequent validation. Never mix simulated observations with live training history.
