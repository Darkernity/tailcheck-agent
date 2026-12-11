# TailCheck Agent

A read-only due-diligence agent for Solana tokens that turns live CoinGecko
onchain data into a deterministic verdict, explicit uncertainty, and evidence
another agent can verify — and **refuses to score** (`INSUFFICIENT_EVIDENCE`)
when mandatory evidence is missing.

Solana's long tail moves faster than manual research. A ticker can map to
several mints, liquidity can sit in one thin pool, and a confident AI summary
can hide missing holder or authority data. TailCheck is built for that failure
mode: the mint is the identity, rules are versioned and public, every material
number names its endpoint, field and fetch time, and unknown is never shown as
safe.

**Live demo:** https://longtail.162-35-56-112.sslip.io

![Live BONK investigation](docs/screenshots/01-bonk-live.png)
![Home and live Solana market panel](docs/screenshots/02-home.png)

## What it does

- Input a Solana mint, ticker, or CoinGecko id. Ambiguous tickers return the
  candidate mints (HTTP 409) instead of guessing.
- Agent trace: plan → tools called (endpoint, status, ms) → evidence ledger →
  verdict → gaps/uncertainty → *what would change my mind*.
- Deterministic rules `tailcheck-rules-1.0.0` (`engine.py`): DEX liquidity,
  liquidity concentration, pool count and oldest-pool age, volume/market cap,
  FDV/market cap, 1h/24h volatility, trader breadth, top-1/top-10 holder
  concentration, mint/freeze authority, honeypot flag, developer holding,
  CoinGecko listing/rank, and public notices (0 points, no keyword scoring —
  manual-review flag plus a CAUTION floor).
- `INSUFFICIENT_EVIDENCE` with `risk_score: null` when token identity, price,
  DEX reserve, or pools are missing. Upstream failures are loud (404/502/503);
  sample data is never substituted for live data.
- Score interval showing missing-evidence sensitivity (not statistical
  confidence), snapshot SHA-256, and an offline replayable fixture.
- Agent-to-agent JSON API, `/llms.txt`, and OpenAPI. Deep links:
  `/?q=<mint>&auto=1`.

Verdicts and risk scores are **TailCheck's own rules, not CoinGecko fields or
ratings**, and not financial advice. Data by CoinGecko API.

## Setup

Python 3.10+, standard library only — no dependencies, no build step.

```bash
cp .env.example .env        # put your key in .env, never commit it
set -a; . ./.env; set +a
python3 app.py              # entry point; HOST/PORT default 127.0.0.1:8403
# open http://127.0.0.1:8403
```

Environment (see `.env.example`): `COINGECKO_API_KEY` (server-side only,
sent only as the `x-cg-pro-api-key` header, never logged or returned),
`HOST`, `PORT`, `CACHE_TTL_SECONDS` (default 300), `RATE_LIMIT_PER_5MIN`
(default 30 per IP) — caching and rate limiting protect the public demo's
API quota.

## API

```bash
curl "http://127.0.0.1:8403/api/verdict?q=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
curl http://127.0.0.1:8403/api/health
curl http://127.0.0.1:8403/llms.txt
```

`/api/verdict` returns mint, verdict, `risk_score` (null when refused),
`score_interval`, `evidence[]` (rule, observed, scale, points, endpoint,
field, fetched_at), `metrics` with provenance, pools, gaps, uncertainty,
`what_would_change_my_mind`, `tools_called`, `rules_version`,
`snapshot_sha256`. Also `/api/markets` and `/api/openapi.json`.

## How Coingecko API is used

CoinGecko API is the core data layer, not a price widget — removing it removes
the verdict. Plain REST against `https://pro-api.coingecko.com/api/v3`:

| Endpoint | Used for |
|---|---|
| `GET /search?query=` | ticker/name resolution candidates |
| `GET /coins/{id}` | `platforms.solana` mint for disambiguation |
| `GET /onchain/networks/solana/tokens/{mint}` | price, reserve, market cap, FDV, 24h volume, supply |
| `GET /onchain/networks/solana/tokens/{mint}/pools?page=1` | Solana DEX pools: liquidity, volume, 5m/1h/24h change, age, traders |
| `GET /onchain/networks/solana/tokens/{mint}/info` | holders, mint/freeze authority, honeypot flag, GT score/verified, developer holding |
| `GET /onchain/networks/solana/tokens/{mint}/top_holders` | top holder share and snapshot time |
| `GET /coins/solana/contract/{mint}` | listing, rank, categories, public notice (404 = unlisted, not an error) |
| `GET /coins/markets?category=solana-ecosystem` | live Solana market panel |

The five mint-level calls run in parallel. Keys stay server-side;
`.env.example` contains placeholders only. Data by CoinGecko API.

## How Solana is used

Solana-native at the data layer: the primary key is a Solana mint (validated
as Base58 decoding to 32 bytes, and checked against the returned record),
network paths use CoinGecko's `solana` onchain network, and checks cover
Solana DEX pools (Orca/Raydium/Meteora/…), holder distribution, and
mint/freeze authority. A read-only research task deliberately requires no
wallet connection or signature; the JSON output is designed to sit before a
wallet, trading agent, or human review step.

## Tests and offline replay

```bash
python3 -m unittest discover -s tests -v   # offline, no key
python3 replay_fixture.py                  # SYNTHETIC fixture, not live data
COINGECKO_API_KEY=... python3 tests/live_smoke.py
```

The fixture in `fixtures/sample_snapshot.json` is synthetic and labelled as
such; it exists so judges can replay the deterministic logic without a key.
Same snapshot + same clock always gives the same verdict.

## Architecture

`app.py` (stdlib HTTP server, cache, rate limit, agent report) ·
`coingecko.py` (REST client, mint resolution/disambiguation, snapshot) ·
`engine.py` (pure, versioned rules; no network) · `static/index.html`
(one-page terminal UI, no CDNs). No LLM is required: the report is generated
deterministically from the evidence, so it cannot invent numbers.

## Limitations

Pools are page 1 only (labelled everywhere; counts can only be understated,
deepest-pool share is an upper bound). Holder shares include exchange/pool
wallets. `is_honeypot: unknown` is common on Solana and is reported as a gap,
not reassurance. Stale (>24h) holder snapshots are not scored. Reserve is
reported DEX liquidity, not executable exit depth. Thresholds are transparent
heuristics, not a fraud probability.

## Built during the Long Tail hackathon

Built from 1 December 2026 for Long Tail (CoinGecko × Superteam), AI Agents
track. New in this window: this entire repository — TailCheck product, CoinGecko
Solana onchain integration, mint disambiguation, the `tailcheck-rules-1.0.0`
engine with refusal state and provenance, agent trace, JSON/llms/OpenAPI
interfaces, UI, tests and fixture. Honest disclosure of prior work: the team
had earlier explored deterministic, evidence-first verdict design principles
in a separate internal prototype; no code, data, credentials, or paid
components from it are included here — the approach was re-implemented for
Solana/CoinGecko in this repo.

## Screenshots

`docs/screenshots/` — live investigation and home/market panel (see top).
Data by CoinGecko API.
