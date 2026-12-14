# TailCheck Agent · No evidence, no score

TailCheck is a read-only due diligence agent for Solana. Give it a mint and it checks the evidence, explains the risk signals and **refuses to score** if required data is missing.

[Live demo](https://longtail.162-35-56-112.sslip.io/) · [Run BONK by mint](https://longtail.162-35-56-112.sslip.io/?q=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263&auto=1) · [MCP setup](#mcp-over-stdio) · [Earlier video, 2:38](https://youtu.be/aqDTeomPMq8)

**Why CAUTION at 10/100?** On **11 Dec 2026 at 04:14:34 UTC**, the BONK check below found a CoinGecko public notice about BonkDAO. The notice added **zero points** and required manual review, raising the label to CAUTION. The score came from holder concentration and volume relative to market cap. [Powered by CoinGecko API](https://www.coingecko.com/en/api). Scores and labels are TailCheck’s own. A new lookup can change both.

![Earlier BONK investigation at 04:14 UTC on Dec 11, showing 10/100 and the public notice](docs/screenshots/01-bonk-live.png)

The image shows the earlier interface and rules 1.0.0. The video predates MCP, wallet triage and offline examples. This checkout uses `tailcheck-rules-1.0.1`. The public demo may still run an earlier release.

## Run this checkout

Python 3.10+ standard library and a browser. No build step. Start in the repository root.

```sh
python3 -m unittest discover -s tests -v
PORT=8403 python3 app.py
```

Live requests need a server-side `COINGECKO_API_KEY` with access to the CoinGecko Pro endpoints below. Set it in the environment **before** starting the server. [Environment example](.env.example) contains placeholders. Python does not load it automatically. Do not put secrets in a URL shared with users, a browser, or the repository.

Open [localhost](http://127.0.0.1:8403/). Pick a **live mint** or try the following cases. They use the same rule engine.

| Try it locally | What to look for |
|---|---|
| [Investigate BONK](http://127.0.0.1:8403/?q=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263&auto=1) | Check the actual notice, drivers, missing evidence and Solscan mint. Copy the dated conclusion or follow the evidence to the source fields. |
| [Recheck the original public wallet](http://127.0.0.1:8403/?wallet=J8DF274FN8GHueeaYAAkU4Nk8awP4ZJeVozsJH7ATLxs) | An earlier wallet scan flagged a high-risk holding. The record did not preserve its mint. Inspect only current holdings and open a specific mint. No historical score is carried forward by name. |
| [Look for PEPE ticker collisions](http://127.0.0.1:8403/?q=PEPE&mode=ticker&auto=1) | Live search, no guaranteed collision. Explicit ticker mode checks up to eight exact-symbol listings even if a coin ID matches. A single verified match may resolve directly. |
| [See a refusal without a key](http://127.0.0.1:8403/?demo=1&case=refusal) | **Synthetic.** Replay a fixture with all pools removed. Expect `INSUFFICIENT_EVIDENCE`, `risk_score: null` and no interval. There is no confirmed stable live refusal mint. |
| [Restore sample pools](http://127.0.0.1:8403/?demo=1#size-panel) | **Synthetic.** Compare a hypothetical USD amount with the largest reserve on page 1. The ratio is calculated in the browser. It cannot predict slippage, executable depth or proceeds. |

## How to read the decision

- **Identity first.** The default lookup prefers a base58 mint or an exact CoinGecko ID, then exact symbol/name matches. The eight-listing cap applies to the selected group. Duplicate listings for one mint collapse into one choice. Ambiguous, fuzzy-only and truncated results with candidates require confirmation (HTTP 409). Check the full mint before continuing.
- **A refusal is a result.** The engine requires a token record, positive price and DEX reserve, and pool evidence. Failure of a mandatory gate returns a refusal with reasons. Unknown token lookups (404), missing or mismatched provider mint addresses (502), throttling and upstream errors are separate. The app never fills a failed live request with a sample.
- **Risk bands.** 0–24 lower risk, 25–49 caution, 50–74 high, 75–100 severe. A public notice sets a minimum of CAUTION for scored tokens. No keywords add points. The label is a prompt for review, never a safety certificate or financial advice.
- **Coverage** counts six optional checks. They cover top-ten and largest-holder shares, mint and freeze authority, pool age and 24-hour volume relative to market cap. A refusal skips them. Coverage of 100% can still leave other gaps.
- **Score interval** starts at the current score. Its upper end applies adverse values only to missing top-ten, mint, freeze and honeypot checks, up to 100. Unknown authorities already incur points, so only the remaining difference is added. This measures sensitivity, with no statistical confidence claim.
- **Evidence limits.** Pool metrics use page 1 and the UI shows up to ten pools. Holder shares may include exchange and pool accounts. Each holder source is checked against its own update time when supplied. Invalid, future or over-24-hour timestamps cause that concentration check to be skipped. An absent timestamp cannot establish freshness. Unknown flags provide no reassurance.

## Agent and wallet API

```sh
curl "http://127.0.0.1:8403/api/verdict?q=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263"
curl "http://127.0.0.1:8403/api/verdict?q=PEPE&mode=ticker"
curl "http://127.0.0.1:8403/api/wallet?address=J8DF274FN8GHueeaYAAkU4Nk8awP4ZJeVozsJH7ATLxs"
curl "http://127.0.0.1:8403/api/demo?case=refusal"
curl http://127.0.0.1:8403/llms.txt
curl http://127.0.0.1:8403/api/openapi.json
```

`/api/verdict` returns the mint, verdict, risk score, optional interval, missing inputs, uncertainty, metrics, pools, rule evidence, possible changes, calls, rules version and snapshot SHA-256. Use `endpoint`, `field` and `fetched_at` to trace each rule. Reopening a live link fetches the latest available report, which may be cached. A hash identifies source data and cannot retrieve a historical report.

`/api/wallet` validates a 32-byte base58 public address and returns the ten largest holdings at most. Unpriced holdings carry null values and shares. Their value is excluded from the priced total. A confirmed empty list has zero holdings. An all-unpriced wallet has a null priced total. Up to three largest priced holdings outside native and wrapped SOL, USDC and USDT are checked by mint. A failed token lookup has a null score and gaps. Only a returned refusal verdict indicates refusal.

`/api/health` exposes service and key configuration status. The default report cache lasts 300 seconds. The default limit is 30 units per IP per five minutes, one per verdict and three per wallet request. Keep the origin private and overwrite `X-Forwarded-For` at a trusted reverse proxy. Cancel or the 45-second UI timeout ends the browser wait. Server work may continue.

### Optional Solana cross-check

Set `SOLANA_RPC_URL` to a trusted HTTPS endpoint on the server to enable one read-only `getAccountInfo` on an uncached single-mint investigation. It uses `jsonParsed` and finalized commitment with a two-second connection/socket timeout and 128 KiB body limit. A recognized initialized SPL Token or Token-2022 mint can corroborate mint and freeze authority. Disagreements appear as gaps. The RPC result has its own time and status. It changes neither score, coverage, refusal nor the CoinGecko snapshot hash. No RPC call is made by default, in wallet triage or in offline demos. Live RPC access was not tested in this checkout.


## MCP over stdio

Add this JSON to your MCP client's config and set `args` to the absolute
path to `mcp_server.py` in your checkout. The adapter uses the live demo URL
above by default and speaks MCP `2024-11-05`.

```json
{
  "mcpServers": {
    "tailcheck": {
      "command": "python3",
      "args": ["/absolute/path/to/tailcheck-agent/mcp_server.py"]
    }
  }
}
```

For a locally running `app.py`, use this `tailcheck` entry under `mcpServers`.

```json
{
  "command": "python3",
  "args": ["/absolute/path/to/tailcheck-agent/mcp_server.py"],
  "env": {"TAILCHECK_API_BASE": "http://127.0.0.1:8403"}
}
```

The tools are `tailcheck_verdict` with `q`, `tailcheck_wallet` with `address`,
and `tailcheck_health` with `{}`. Each returns the API response as MCP text
content. The explicit ticker mode is available via HTTP and the UI only. HTTP errors appear as `isError: true` with the status and body.

## How CoinGecko API is used

CoinGecko API is the core data layer. Removing it removes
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
| `GET /onchain/wallets/{address}/balances?networks=solana` | point-in-time wallet holdings and available USD values |
| `GET /coins/markets?category=solana-ecosystem` | on-demand Solana market panel |

The five mint-level calls run in parallel. Keys stay server-side.
`.env.example` contains placeholders only. See the [Token Info field reference](https://docs.coingecko.com/reference/token-info-contract-address). Individual responses can still lack these values.

## How Solana is used

The primary key is a Solana mint. TailCheck checks that its base58 address decodes to 32 bytes and matches the provider record. Requests use CoinGecko's `solana` network. Checks cover
Solana DEX pools (Orca/Raydium/Meteora/…), holder distribution, and
mint/freeze authority. A read-only research task deliberately requires no
wallet connection or signature. The JSON output is designed to sit before a
wallet, trading agent, or human review step.

## Tests and offline replay

**40 offline tests passed** on this checkout, including rule boundaries, mint choices, provider failures, mocked RPC, wallet triage, the two demos and the three MCP tools. No real provider, deployed service or browser rendering is covered by that count.

`python3 replay_fixture.py` runs the original synthetic [snapshot](fixtures/sample_snapshot.json) with a fixed clock. The two HTTP demos run **variants** at 2026-12-11 00:00 UTC. Their source fingerprints differ from that original.

- `/api/demo` (`/?demo=1` or legacy `/?fixture=1`) replaces the first pool’s price changes with a null five-minute value, omitted one-hour value and measured 24-hour zero. The UI shows —, — and +0.00% respectively.
- `/api/demo?case=refusal` removes the pool list from the original. Both variants return `demo: true` and no tool calls. Neither represents a real token.

## Architecture

`app.py` coordinates HTTP, cache, limits and the report. `coingecko.py` resolves mints and fetches evidence. `engine.py` evaluates rules offline. `solana_rpc.py` provides optional corroboration. `mcp_server.py` adapts the HTTP interface to stdio. `static/index.html` contains the UI. The workflow is triggered on demand. It uses deterministic rules and requires no LLM, trading permission or scheduler.

## Built during the Long Tail hackathon

We built TailCheck for the AI Agents track during the December 2026 Long Tail build window. Work since December 1 includes the Solana integration, mint selection, refusal engine, evidence trace, APIs, UI, tests and fixture. The team had earlier explored deterministic, evidence-first verdict design principles
in a separate internal prototype. No code, data, credentials, or paid
components from it are included here — the approach was re-implemented for
Solana/CoinGecko in this repo.

The wallet balance endpoint and response mapping were adapted from our
team's Weekbook project. The UI also uses one of Weekbook's public example wallet addresses. TailCheck's existing rules generate the wallet verdicts.

This checkout adds explicit ticker searches, optional RPC corroboration, a reproducible refusal, corrected interval and coverage handling, a sell-size comparison and copyable conclusions. Weekbook separately reconstructs a seven-day activity report. TailCheck produces a point-in-time mint decision.

<details>
<summary>Earlier home screen and market panel · Data by CoinGecko API</summary>

![Earlier TailCheck home screen](docs/screenshots/02-home.png)

</details>
