# Arin Huxley — Multi-Timeframe ICT Toolkit

Indicator for **TradingView (Pine Script)** and the **Exness web terminal (Indie)** that shows
ICT Concepts points of interest from several timeframes on one chart — no switching timeframes.

**[Get Arin Huxley on TradingView](https://www.tradingview.com/script/aEfxy1CE-Arin-Huxley/)** — free and open-source, no code to copy.

![Arin Huxley on XAUUSD](screenshots/screenshotsxauusd.png)

| BTCUSD | OILUSD |
|---|---|
| ![Arin Huxley on BTCUSD](screenshots/screenshotsbtcusd.png) | ![Arin Huxley on OILUSD](screenshots/screenshotsoilusd.png) |

## Features

- **Fair Value Gaps (FVG)** from 4 timeframes at once (default 1H · 30M · 15M · 5M), each with its own color
  - by default only TF 1 FVGs are shown; turn on **Show FVG** for the other timeframes in the settings
- **Balanced Price Range (BPR)** — bullish FVG meeting bearish FVG on the same timeframe
  - only active FVGs form a BPR; one new FVG can form several BPRs
  - BPR is invalid if its overlap area was already mitigated by a candle body
  - broken BPR can flip into the opposite BPR
  - min / max BPR size filter
- **Full-body mitigation**: an FVG / BPR disappears once a candle body closes completely through it
- **Realtime**: higher-timeframe zones update with the forming candle, not only at candle close
- **MSS / BOS** market structure on the chart timeframe
- **Order Blocks & Breaker Blocks**, multi-timeframe (4 slots) + optional chart-timeframe OB
- Per-timeframe **Show FVG / Show BPR** toggles, labels like `FVG 1H`, `BPR 15M`, `OB 1H`

## Files

| File | Platform |
|---|---|
| `Arin_Huxley.pine` | TradingView |
| `Arin_Huxley_Indie.py` | Exness web terminal (Indie language) |

## Install

**TradingView**

Open [Arin Huxley on TradingView](https://www.tradingview.com/script/aEfxy1CE-Arin-Huxley/) and add it to your chart from there.

Or install it from the code in this repo:
1. Open a chart → **Pine Editor** (bottom panel)
2. Delete the template, paste the whole content of `Arin_Huxley.pine`
3. **Save** → **Add to chart**

**Exness web terminal**
1. Open the terminal and its **Indie script editor**
2. Paste the content of `Arin_Huxley_Indie.py` → **Save** → add it to the chart
3. Exness resets settings on refresh, so the defaults are baked into the script — edit them at the top of the file

## Known limitations

- **TradingView:** each timeframe uses its latest 5,000 candles, so older zones may not show. If TradingView still
  reports the calculation time limit, lower **Max Candle History per TF** in the settings.
- **Exness:** older higher-timeframe zones are loaded from that timeframe's own history, as far back as Exness provides it.
  If the script times out, turn off **Load Older Zones**. Older breaker blocks are not loaded this way.

## Credits

This indicator builds on open-source work by **LuxAlgo**, used under
[CC BY-NC-SA 4.0](https://creativecommons.org/licenses/by-nc-sa/4.0/):

- [Fair Value Gap [LuxAlgo]](https://www.tradingview.com/script/jWY4Uiez-Fair-Value-Gap-LuxAlgo/) — FVG detection & visuals
- [ICT Concepts [LuxAlgo]](https://www.tradingview.com/script/ib4uqBJx-ICT-Concepts-LuxAlgo/) — MSS / BOS
- [Order Blocks & Breaker Blocks [LuxAlgo]](https://www.tradingview.com/script/piIbWMpY-Order-Blocks-Breaker-Blocks-LuxAlgo/) — order blocks

Multi-timeframe approach inspired by the **MTF FVG** script by **SpaceManBTC**.

Changes in this version: multi-timeframe FVG / OB, BPR detection & invalidation rules,
full-body mitigation, realtime higher-timeframe updates, per-timeframe colors & toggles,
Exness (Indie) port.

## License

[CC BY-NC-SA 4.0](LICENSE.md) — free to use, share and modify **with credit**,
**non-commercial only**, and modified versions must use the same license.

---

<sub>⚠️ For education and analysis only. Not financial advice.</sub>
