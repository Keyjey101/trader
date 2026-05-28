# Universe — Stock Screening Pool

<!-- 
AGENT: This is the search space you screen every premarket.
You do NOT need human input to trade — run the screener against this list,
analyze the top candidates, and build your own watchlist from the results.

You CAN add tickers here if you find compelling companies not yet listed.
You CANNOT trade tickers not in this list (add them first, then screen next cycle).
-->

## How This Works
1. Screener runs every premarket on this list (fast filter: market cap, growth, valuation)
2. Top 20–30 pass to full fundamental analysis (ROIC, Piotroski, CAGRs, red flags)
3. Claude reviews analysis + news → autonomously builds/updates watchlist.md
4. watchlist.md is the AGENT'S output, not a human input

## Core Universe (~150 tickers, diversified quality companies)

### Technology
AAPL MSFT GOOGL GOOG META NVDA AMD INTC AVGO QCOM
TSM ASML ORCL CRM ADBE NOW SNOW PLTR PANW CRWD
ANET FTNT ZS DDOG OKTA NET TEAM HUBS TTD TWLO

### Healthcare
UNH JNJ LLY ABBV MRK PFE ABT TMO DHR BSX
ISRG SYK MDT EW BAX BDX ZBH HOLX IDXX ALGN
VRTX REGN BIIB AMGN GILD

### Consumer Staples
PG KO PEP COST WMT TGT MDLZ CL KMB SYY
HSY MKC GIS HRL

### Consumer Discretionary
AMZN NKE MCD SBUX YUM CMG BKNG EXPE ABNB LYFT
HD LOW TJX ROST ULTA DRI

### Industrials
CAT DE HON GE RTX LMT NOC BA UPS FDX
FAST ROK EMR PH ITW ETN CARR OTIS

### Financials (asset-light, fee-based preferred)
V MA AXP PYPL SPGI MCO ICE CME CBOE BRK-B
BLK MS GS JPM BAC

### Energy (selective — cyclical, use with caution)
XOM CVX COP PSX VLO MPC OXY SLB HAL

### Materials
LIN APD SHW ECL NEM FCX NUE

### Communication
T VZ DIS NFLX SPOT

### Real Estate (REITs — interest-rate sensitive)
PLD AMT EQIX CCI SBAC

---

## Excluded by Default (in blacklist in config.yaml)
- TSLA (excessive volatility vs fundamentals)
- MEME, GME, AMC (speculative)
- Penny stocks, SPACs

## Expanding the Universe
Add tickers below when you identify compelling companies not yet listed.
Format: one per line or space-separated, with optional comment.

<!-- AGENT: append new tickers here with a brief note -->
