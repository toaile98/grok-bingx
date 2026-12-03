# VST funding history probe (2026-12-03)

Question: why did BTC-USDT funding coverage differ between two acceptance runs on the same
day (97% in the Dip Buyer run, 62% in the Squeeze Breaker run)?

Method: read-only calls to the public VST endpoint `/openApi/swap/v2/quote/fundingRate`, no key,
no order. Probe script was temporary and deleted; numbers below were printed by it.

## Findings

1. **The client paging is not the cause.** Two consecutive full-history pulls with 30-day windows
   returned identical counts per window (1777 and 1777 over the probe range). The same query is
   deterministic.
2. **The data itself is missing on VST.** BTC-USDT, 2024-04-27 to 2026-12-03, union of the windowed
   pull and the newest-1000 pull: 1758 settlements, 61.7% of the 2850 expected at an 8h cadence.
   The gaps are one hole of 8,432 hours (2025-11-26 to 2026-11-12), one of 320 hours (2026-11-12 to
   2026-11-25) and one of 16 hours. ETH-USDT: 2734 settlements (95.9%), holes of 624 hours
   (2025-11-26 to 2025-12-22) and 320 hours (2026-11-12 to 2026-11-25).
3. **The history shrinks over time.** Counts reported by our own committed runs, same range:

   | Run (2026-12-02/03) | BTC-USDT | ETH-USDT |
   |---|---|---|
   | Trend Rider | 2753 | 2807 |
   | Dip Buyer | 2754 | 2753 |
   | Squeeze Breaker | 1755 | 2752 |
   | This probe | 1758 | 2734 |

   BTC lost about 1000 settlements between the Dip Buyer and Squeeze Breaker runs (roughly 25
   minutes apart) and has stayed at that level; ETH lost 73 over the day. The cause is on the
   exchange side (demo data), not in this repository. It is not explained further here.
4. **Recent data is intact.** The last 1 day returns 3 settlements and the last 7 days return 21
   (both correct at 8h). Windows longer than about 7 days that reach into the recent period come
   back short, which is another sign that the server's stored history is uneven.

## What this means

- Backtest base-scenario funding (A8 uses a synthetic funding scenario, so A8 is not affected)
  for BTC is understated. The committed acceptance results stay as written; they already print
  the coverage they had. No result changes sign because of this: funding was small relative to
  fees in every run.
- Forward paper test: criterion F5 (funding coverage >= 90% over the window) is measured on
  forward data. Recent history is intact today, so F5 can be met, but VST may lose data again.
  The runner already reports `funding_events_seen` per record. Check that number at each window
  review before calling F5 met.
- Funding Hunter stays blocked on B2 (funding coverage): one source, which loses data, is not
  enough to pre-register a funding strategy.
- There is no code fix to make: the client already pages correctly and de-duplicates. Using any
  host other than the VST allowlist is not permitted, so a second funding source is not an option
  without an owner decision.

## Open question for the owner

Accept that funding-sensitive work (Funding Hunter, any funding-based conclusion) cannot be
trusted on VST history until the exchange side is stable? Suggested answer: yes; keep B2 open.
