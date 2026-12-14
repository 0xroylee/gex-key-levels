# Desktop performance check

Run `python -m benchmarks.dashboard` at the repository root on macOS with a working Tk display. The benchmark uses temporary settings and synthetic quotes at a fixed market time. It disables network requests and injects complete cards so provider latency cannot affect timing.

## Results on 2026-12-14

Both runs used the same Mac, Python 3.11.11, Tk 8.6, the pinned runtime packages and a 1280 × 740 window. Each displayed both expiry panels for 20 symbols. The reference was commit `723d558` extracted into a temporary directory.

| Measurement | Reference | Canvas dashboard |
| --- | ---: | ---: |
| First panel update, one sample | 211.20 ms | 1.50 ms |
| Median warm panel update, 100 samples | 58.71 ms | 0.90 ms |
| Median cached switch, 1,000 samples | 41.72 ms | 8.34 ms |
| 95th percentile cached switch | 50.11 ms | 8.77 ms |
| Resident memory after visiting 20 symbols | 451.2 MiB | 269.1 MiB |
| Resident memory after 1,000 switches | 414.2 MiB | 269.4 MiB |
| Resident memory after 100 further refreshes | 442.5 MiB | 270.5 MiB |

A panel update times the Python call to `paint_panel`. It includes preparation of drawing commands and excludes deferred screen presentation. The reference cleared its bitmap cache before each warm panel update to force rendering. For both builds, switches kept the cache warm and included selection, temporary preference writes and a Tk event loop update. Each refresh replaced all 20 cards, then selected one symbol. The reference already displayed both panels by default, so its harness omitted the comparison toggle and the Matplotlib import assertion.

The full process exceeded the proposed 150 MiB target. A separate check on this Mac measured 177 MiB after opening the Tk dashboard before loading the trading calendar. The earlier 230 MiB estimate used a rendering-only process without a Tk window. Memory here comes from `ps` after garbage collection and includes native libraries and window buffers. Across the final four batches of 25 refreshes, memory ranged from 269.5 to 270.5 MiB. This bounded run does not establish long-term stability for live Yahoo sessions.

## Probability profile

Run `python -m benchmarks.dashboard --probability` for the horizontal GEX and probability view. With the same native setup, the synthetic profile took 1.06 ms per warm panel update (median), and 1,000 cached switches measured 8.33 ms median and 8.51 ms at the 95th percentile. The process used 273.1 MiB after 20 symbols and 274.4 MiB after the additional switches and 100 refreshes. This isolates the UI workload. It excludes Yahoo network latency, live storage and calibration.
