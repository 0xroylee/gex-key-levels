# Quote providers

- Keep provider requests serialized and paced. With the default 1.25 s interval and a fake monotonic clock at 100, a 429 blocks automatic retries until 160. Manual refresh may clear that cooldown. The next request must still wait until at least 101.25. See `tests/test_yahoo_rate_limit.py` for the bounded regression.
- Distinguish listed, still-open expiries from loaded expiries. A near request loads only the first open expiry. The separate forecast query requests the session and weekly dates once each, without changing loaded coverage for the dashboard. Preserve partial coverage and price-only index fallback. Count reported put/call activity independently of usable gamma.
- Keep demo mode labeled and offline with `--no-cnn`. Yahoo authorization and request pacing apply even when the user changes symbols.
