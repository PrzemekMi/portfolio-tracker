# portfolio-tracker

Track what you paid for your investments, what they are worth now, and the difference —
from a terminal or a local web page.

Built for a mixed portfolio: US and European shares plus **physical** precious metals,
all reported in one currency (PLN by default) while each position keeps its native one.

```
Holdings (PLN)

                                     Avg buy      Price        Cost       Value          P/L
 Holding                      Qty   PLN/unit   PLN/unit         PLN         PLN          PLN      P/L %     Wgt
 ──────────────────────────────────────────────────────────────────────────────────────────────────────────────
 Apple Inc.                    20     814.69   1 142.18   16 333.98   22 843.53    +6 509.55    +39.85%   39.7%
 AAPL @ NASDAQ
 Silver coins               500 g       3.35       7.79    1 675.00    3 894.94    +2 219.94   +132.53%    6.8%
 XAG @ Precious metals (spot)
 ...
 TOTAL                                                    44 767.14   57 519.96   +12 752.82    +28.49%
```

## Your holdings stay private

This repository is meant to be public. **What you own is not.**

| Committed | Gitignored |
|---|---|
| `data/markets.yaml` — exchanges and metal-spot venues | `data/portfolio.yaml` — your positions and buy prices |
| `data/portfolio.example.yaml` — arbitrary made-up positions | `.privacy-denylist` — your real tickers, for the leak guard |
| all the code, including the API clients | `.cache/` — cached quotes (it contains your ticker list) |

So a fresh clone is immediately useful — the market registry and the working API clients
are the public half — while `finance show` only ever reads a file that git does not track.

Two guards back that up:

1. **`.gitignore`** covers `data/portfolio.yaml`, `data/*.private.yaml`, `.privacy-denylist`
   and `.cache/`.
2. **A pre-commit hook** (`scripts/check_private.py`) fails the commit if a private path is
   staged anyway — `git add -f` and renames included — or if the staged diff mentions a
   ticker listed in `.privacy-denylist`. Enable it once per clone:

   ```bash
   finance install-hooks     # git config core.hooksPath .githooks
   finance check-privacy     # audit on demand
   ```

To make the second guard cover your real symbols, create `.privacy-denylist` (gitignored,
one symbol per line, `#` comments allowed):

```
INTC
UNH
NOVO-B
```

> **Git history is forever.** If a real portfolio ever does get committed, deleting the file
> in a later commit is not enough — the old blob stays in the history and on any fork. That
> means rewriting history (`git filter-repo`) and force-pushing. The hooks exist so you
> never have to.

## Setup

Needs Python 3.12+ and [uv](https://docs.astral.sh/uv/).

```bash
git clone <your-fork> && cd portfolio-tracker
uv sync                  # creates .venv and installs everything
uv run finance init      # data/portfolio.yaml from the example
uv run finance install-hooks
uv run finance show
```

`uv run finance ...` works from anywhere in the checkout. The examples below drop the
`uv run` for brevity.

**Behind a corporate proxy?** No configuration needed — set the standard variables and
httpx picks them up:

```bash
export HTTPS_PROXY=http://your-proxy:port
```

## Recording holdings

Either edit `data/portfolio.yaml` directly:

```yaml
base_currency: PLN

positions:
  - id: intel                 # any unique slug; how you refer to the position
    market: nasdaq            # an id from `finance markets`
    ticker: INTC
    name: Intel Corporation   # optional, for display
    lots:
      - {date: 2025-03-14, quantity: 50, price: 21.50, currency: USD, fee: 4.95}
      - {date: 2025-09-02, quantity: 25, price: 28.10, currency: USD, fee: 4.95}

  - id: gold-bars
    market: metals_spot
    ticker: XAU               # XAU gold, XAG silver, XPT platinum, XPD palladium
    unit: gram                # you hold grams; the API quotes troy ounces
    lots:
      - {date: 2024-11-02, quantity: 100, price: 290.00, currency: PLN}
```

...or let the CLI append a lot, which keeps your comments and formatting intact and writes
atomically with a `.bak`:

```bash
finance add --market nasdaq --ticker INTC --qty 25 --price 28.10 --date 2025-09-02 --fee 4.95
finance add --market metals_spot --ticker XPT --unit gram --qty 50 --price 3820 --currency PLN
```

**Buy price is never entered by hand.** Record each purchase as its own lot; the weighted
average, the cost basis and the profit/loss are computed from them. Fees are included in
cost basis (so P/L is what you actually made) and excluded from the average buy price (so
it stays comparable to a quoted price).

`quantity` means shares for equities, and grams or troy ounces for metals — whichever
`unit:` says.

## Commands

| Command | What it does |
|---|---|
| `finance show` | the main report: quantity, average buy, price, cost, value, P/L, weight, totals |
| `finance show --lots` | plus every individual purchase and the FX rate applied to it |
| `finance show --group-by market` | subtotal by exchange instead of by asset class |
| `finance show --offline` | never touch the network; use cached prices, marked as cached |
| `finance show --json` | the whole valued view as JSON, for a script or a spreadsheet |
| `finance prices` | raw quotes, before currency and unit conversion — the debugging view |
| `finance markets` | the public market registry |
| `finance add ...` | append a buy lot |
| `finance init` / `finance validate` | create / schema-check the portfolio file |
| `finance serve` | the web dashboard on http://127.0.0.1:8000 |
| `finance check-privacy` / `finance install-hooks` | the leak guard |

Every command takes `--help`.

## The web dashboard

```bash
finance serve            # http://127.0.0.1:8000
```

Read-only by design: the browser can display the portfolio but has no way to change it.
It binds `127.0.0.1` and additionally **refuses requests from any other machine**, because
there is no authentication — override with `FINANCE_ALLOW_REMOTE=1` only if you understand
what you are publishing.

| Route | |
|---|---|
| `GET /` | the dashboard (`?group_by=market`, `?offline=true`, `?refresh=true`) |
| `GET /api/portfolio` | the full valued view as JSON |
| `GET /api/quotes` | raw prices per holding |
| `GET /api/markets` | the public registry |
| `GET /healthz` | liveness; reads neither your file nor the network |

## Price sources — free, no API keys

| What | Source | Notes |
|---|---|---|
| Shares and ETFs | Yahoo Finance chart endpoint | one request per symbol, run concurrently |
| Gold, silver, platinum, palladium | [gold-api.com](https://api.gold-api.com) | **spot**, USD per troy ounce |
| Currency conversion | [NBP](https://api.nbp.pl) table A mid-rates | official Polish rates, including historical |

Quotes are cached in `.cache/prices.json` for 15 minutes (`FINANCE_CACHE_TTL_SECONDS`), so
repeated runs are instant and a network outage degrades to a cached figure marked *cached*
rather than an error. `--refresh` ignores the cache; `--offline` accepts it at any age.

Three deliberate choices worth knowing about:

- **Spot metals, not futures.** Yahoo's `GC=F` is a dated contract and prices about 1% away
  from spot. For bullion in a safe, spot is the honest number.
- **No `yfinance` dependency.** The chart endpoint needs no key and no cookie dance; a
  scraping library is a large dependency that breaks whenever Yahoo moves a field.
- **Cost basis uses the FX rate from each lot's own purchase date**, not today's — that is
  what makes P/L mean "what I actually gained", and it is why NBP's historical endpoint
  matters. Historical rates are cached permanently; published rates never change. If a
  lot's date has no published rate (weekend, holiday) the range endpoint walks back up to
  10 days, and a visible warning appears if it still cannot resolve one.

## Adding an exchange or a data source

**A new exchange** is one entry in `data/markets.yaml` — no code:

```yaml
  - id: tsx
    name: Toronto Stock Exchange
    kind: equity
    provider: yahoo
    symbol_template: "{ticker}.TO"     # how the provider spells the symbol
    currency: CAD
```

`price_divisor: 100` handles venues quoted in minor units (that is the London entry: Yahoo
returns pence). `quote_unit: troy_ounce` marks per-ounce pricing, which is what lets a
position held in grams be valued correctly.

**A new data source** is one file in `src/portfolio_tracker/providers/` implementing

```python
async def fetch(self, client: httpx.AsyncClient, symbols: list[str]) -> dict[str, Quote]
```

plus a line in `providers/registry.py`. Nothing else changes: markets name a provider by
string, and the valuation layer never learns where a price came from.

## How it fits together

```
data/markets.yaml ──┐
                    ├─ markets.py ─ resolve ─┐
data/portfolio.yaml ┘  (position -> symbol)  │
                                             ├─ report.py ─ valuation.py ─┬─ cli.py
providers/{yahoo,metals,nbp}.py ─ pricing.py ┘   (pure math, no I/O)      └─ api.py
                                    fx.py
```

`valuation.py` is pure: positions in, valued view out, no network and no clock of its own.
The CLI and the web app are two renderers of the same numbers, which is why they cannot
disagree; `render.py` holds the formatting they share.

Money is `Decimal` end to end, never `float`. YAML scalars are converted via `str`, so
`21.50` stays `21.50`.

## Development

```bash
uv run pytest            # no network: providers run against recorded responses
uv run ruff check .
```

The suite concentrates on the parts where a silent error would be expensive: gram/ounce
conversion, weighted averages, per-lot FX, the pence divisor, cache expiry, NBP's weekend
walk-back, and the privacy guard itself.

## Out of scope (for now)

Dividends, sales and realised P/L, tax reporting, historical value charts, multiple
portfolios. Lots already carry `date` and `fee` and the valuation layer is pure, so each of
these is an addition rather than a rewrite.
