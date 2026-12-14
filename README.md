# TailCheck Agent

**A Solana token can score 13 out of 100 and still stop a research draft.** TailCheck shows which evidence added points, which evidence stopped the draft, and what changed the next time the server checked the same mint.

[Try a refusal offline](#try-it-without-a-key) · [Compare patrols](#compare-two-patrols) · [Check a live mint](#run-with-provider-access) · [MCP tools](#mcp-over-stdio)

| What a researcher needs to know | What TailCheck does |
|---|---|
| Which token did I mean? | Returns **HTTP 409** with mint choices for ambiguous, fuzzy-only or truncated matches with candidates. A popular lookalike never wins by pool size. |
| Why stop on a low score? | A listing notice adds **zero points**, raises a scored verdict to at least CAUTION and pauses the draft for review. The source text is in the report. |
| What if the evidence is incomplete? | Missing mandatory inputs yield **INSUFFICIENT_EVIDENCE**, a null score and no interval. Gaps in optional evidence stay visible on scored reports. |
| Did anything change while the tab was closed? | A separate worker records observations. Compare the score, verdict, notice fingerprint and research decision. An unsuccessful investigation gets an **error** row with no carried-forward score. |
| Can I check the permissions myself? | Compare CoinGecko and finalized Solana mint data side by side. A missing counterpart reads **unknown**. RPC cannot rescue a refusal or change a score. |

TailCheck is a deterministic research tool. It has no wallet connection, signing, custody or trade execution. Only the **shared server watchlist** is editable. The MCP tools are read-only.

![Deployed patrol history on 2026-12-14: 07:49 UTC baseline and 08:00 UTC timer round, both 13/100 CAUTION with the draft paused](docs/screenshots/05-patrol.png)

## One real decision, with its clock

At **2026-12-14 06:50:06.865 UTC**, the deployed baseline returned **BONK · CAUTION · 13/100 · interval 13–33**. All five mint requests to CoinGecko returned HTTP 200. The uncached investigation took 0.461 seconds on that single loopback request. All 17 ledger entries had inputs.

| Evidence at that observation | Points |
|---|---:|
| 24-hour volume relative to market cap | +6 |
| Top ten holder concentration | +5 |
| Largest holder concentration | +2 |
| Public notice | +0 |

The returned decision was **HUMAN_REVIEW**, with `pause=true`, `allow_research_draft=false` and reason `public_notice`. The honeypot check was unverified. On the same UTC date the listing clock read 06:48:58, top ten 06:48:24 and top holders 06:48:24.479. Token, info and pool update times were unknown.

The CoinGecko snapshot SHA-256 was `bcec755bfd635f009058aab61186f2c1b586f156d58feac2fee7345d8f36a0eb`. The hash identifies the input snapshot, including retrieval metadata. It cannot retrieve an old report.

**Evidence boundary.** The 06:50 check above was the earlier [public baseline](https://longtail.162-35-56-112.sslip.io/), with RPC disabled. The patrol and expanded RPC comparison were then deployed on that public server on 2026-12-14. A manually started first patrol recorded BONK at **07:49:17 UTC** as a non-synthetic, uncached **baseline: CAUTION, 13/100, interval 13–33**; finalized RPC slot 481331778 matched CoinGecko on revoked mint authority, revoked freeze authority and 5 decimals, **disagreed on supply**, and had no CoinGecko counterpart for program (unknown), so the decision paused as `RETRY_REQUIRED` for `source_conflict`. Re-running the same UTC window reused the record without adding a row. The systemd timer then ran the next window itself at **08:00:05 UTC**: **no_change** in score, verdict, notice fingerprint and decision, with listing and holder source clocks advanced while token, info and pool clocks remained unknown. An interactive uncached check at 07:49:40 UTC instead hit the two-second RPC limit and reported the RPC comparison unavailable, which is the intended degradation, not a verified match. This is two patrol windows for one mint on one server; it establishes no latency, uptime or coverage guarantee and cannot prove another application stopped. Local test observations and RPC responses remain synthetic.

## Try it without a key

Use Python 3.10+ with SQLite on Linux and a modern browser. The application uses the standard library and plain HTML, CSS and JavaScript. Run from this directory. No package installation, bundler or LLM is required.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tests/local_smoke.py
python3 -B app.py
```

The optional smoke test needs permission to bind an ephemeral loopback port. It creates a temporary database, checks HTTP and MCP, and exits. Unit tests need no listener. The application listens on `127.0.0.1:8403` by default.

1. [See a refusal](http://127.0.0.1:8403/?demo=1&case=refusal). Read **Score withheld**. The synthetic fixture has had its pools removed.
2. [Restore the sample pools](http://127.0.0.1:8403/?demo=1). Open **How the verdict formed** and select a rule to inspect the threshold, raw inputs, source field and clock. Both fixture variants use **2026-12-11 00:00 UTC**.
3. [Open Watchlist & patrol](http://127.0.0.1:8403/#patrol). A new database starts empty with no recorded patrol. **Use BONK mint** only fills the input. **Add to watchlist** saves the address. Reload to confirm it persists. A new entry has no observation until a worker checks it. With no key a worker records an error.

### Compare two patrols

For an isolated, **synthetic** walkthrough, start this second process.

```sh
python3 -B tests/patrol_demo.py
```

Open [the temporary demonstration](http://127.0.0.1:8404/#patrol). Its frozen clock starts at **2026-12-11 00:00 UTC**. Compare the 02:30 and 03:00 UTC observations. The score stays at zero, a notice appears and the draft pauses. Select 01:30 UTC to see a failed investigation alongside a refusal. Select 02:00 UTC and expand **RPC comparison** for a deliberate supply mismatch.

The script injects synthetic inputs through the patrol logic, labels the records, disables list writes and uses a private temporary database. Closing it discards that database. The normal server and worker never seed observations.

## Run with provider access

Provision `COINGECKO_API_KEY` in the server and worker environments with access to the Pro endpoints below. Keep it out of the browser, MCP client, command history and repository. [Configuration examples](.env.example) are documentation. Python does not load the file automatically.

```sh
python3 -B app.py
```

- [Try PEPE in exact ticker mode](http://127.0.0.1:8403/?q=PEPE&mode=ticker&auto=1). Results can change. Confirm the full mint if choices appear. Default search prioritizes a mint or exact CoinGecko ID. Ticker mode checks up to eight exact-symbol listings, collapsing duplicate mints. A unique verified match can resolve directly.
- [Check BONK by full mint](http://127.0.0.1:8403/?q=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263&auto=1). Follow **RPC comparison**, **Agent trace** and **View or watch this mint**. Check current values against their own times.
- [Inspect a public wallet](http://127.0.0.1:8403/#wallet). Triage uses the largest priced non-major holdings. A failed holding lookup shows a gap. Unpriced holdings contribute neither dollars nor shares to the priced total.

### Verify a deployed patrol

Use a server running this checkout. On a fresh shared database, add a full mint before starting the first worker. Close the page. Run the worker on the server with the same database and provider environment, or let the installed timer start it.

```sh
python3 -B patrol.py
```

Read the result from a new page or the HTTP endpoints. For example, on the server itself, use the following commands.

```sh
base=http://127.0.0.1:8403
mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263
curl -sS "$base/api/watchlist"
curl -sS "$base/api/changes?mint=$mint"
```

A successful first report has `status=baseline`, `cached=false` and `synthetic=false`. Inspect `as_of`, `source_updates`, the snapshot hash, notice fingerprint and decision. A same-window repeat must leave the row count unchanged. In the next UTC window, check the new row and compare the two records on the page. A real `no_change` is a valid result. A missing new run, an error and a reported refusal have distinct displays.

For RPC, inspect `solana_rpc` on an uncached verdict or patrol record. Confirm `getAccountInfo`, the mint, slot, recognized owner and the per-field comparisons when successful. A timeout, non-mint or unparseable response must leave a gap. Never count a failed call as a verified match.

## What the CoinGecko API makes possible

[CoinGecko API](https://www.coingecko.com/en/api) provides the evidence for every score. Paths below are relative to the configured Pro API base. A mint investigation fetches the five token, pools, info, top holders and contract listing resources concurrently.

| GET endpoint | What would be lost without it |
|---|---|
| `/search?query=…` | No candidate set for name and ticker collisions. A full mint still works. |
| `/coins/{id}` | No `platforms.solana` bridge from a listing to the mint a person must confirm. |
| `/onchain/networks/solana/tokens/{mint}` | No address match, mandatory price or total DEX reserve, volume/cap and FDV context, raw supply or decimal reference. An unknown indexed mint returns 404. |
| `/onchain/networks/solana/tokens/{mint}/pools?page=1` | No pool evidence for the mandatory gate, concentration, age, volatility, traders or reserve comparison. Only the first page is assessed. |
| `/onchain/networks/solana/tokens/{mint}/info` | No top-ten share, authority flags, honeypot check, developer holding or GeckoTerminal verification context. |
| `/onchain/networks/solana/tokens/{mint}/top_holders` | No separate largest-holder share and source clock. The info timestamp cannot stand in for this one. |
| `/coins/solana/contract/{mint}` | No listing rank or notice to trigger independent review. A 404 is handled as unlisted. It cannot confirm a notice was removed. |
| `/onchain/wallets/{address}/balances?networks=solana` | No point-in-time balances and USD values to prioritize wallet triage. |
| `/coins/markets?vs_currency=usd&category=solana-ecosystem` | No on-demand ecosystem market panel. It contributes no score. |

The unused `/search/trending` client helper supplies no product evidence. Provider failures never fall back to a sample. Missing optional data can reduce coverage or widen the interval. A service outage is distinct from a valid report with missing evidence.

## How to read a decision

The following are rules and configuration in this **2026-12-14 UTC checkout**, separate from the dated observation above.

- [Scoring](engine.py) remains `tailcheck-rules-1.0.1`. A token record, positive price, positive reserve and pool evidence are mandatory. Score bands are 0–24, 25–49, 50–74 and 75–100. The notice floor applies after scoring. The interval tests adverse values for missing top-ten, mint, freeze and honeypot evidence. It has no statistical confidence interpretation.
- Coverage counts six optional checks. A full set can coexist with other gaps. Holder shares can include pools and exchanges. Invalid, future or over-24-hour clocks skip the affected concentration calculation. Missing clocks cannot establish freshness. The oldest pool update is reported only if every pool supplies one. A page-one reserve ratio cannot predict sale proceeds.
- [Caller policy](decision.py) remains `research-only-v1`. Review `state`, `pause`, `allow_research_draft` and `reasons`. A conflict blocks a draft. A notice requires review even with no added points. A research note requires confirmed identity, a fresh complete lower-risk report, known holder times, no gaps and an upper bound below 25. A refusal supplies no score. No decision authorizes trading.

[The example MCP consumer](research_client.py) accepts a full mint only. Run `python3 -B research_client.py "$mint" --once` for a single check. Without `--once` it waits the returned TTL plus one second and checks once more. It verifies the decision and suppresses a follow-up note when source clocks cannot establish a fresh comparison. This stricter caller check is separate from comparing reported fields in the patrol log.

## HTTP and MCP

See [OpenAPI on localhost](http://127.0.0.1:8403/api/openapi.json) and [the agent guide](http://127.0.0.1:8403/llms.txt). Existing reads include `/api/health`, `/api/verdict?q=…` with optional `mode=ticker`, `/api/wallet?address=…`, `/api/markets`, `/api/demo` and `/api/demo?case=refusal`.

| Watch endpoint | Result |
|---|---|
| `GET /api/watchlist` | Current members, latest status, capacity, configured window and `last_run`. Null means no recorded run. |
| `POST /api/watchlist` | Send `application/json` with only `{"mint":"<full mint>"}`. Creation returns 201. Retrying an existing membership returns 200 without another entry. |
| `DELETE /api/watchlist?mint=…&added_at=…` | Removes future membership. Pass the optional URL-encoded membership time to guard against a delayed delete after re-addition. A running lookup can finish. Existing history stays public. |
| `GET /api/changes?mint=…&limit=30&before=…` | Newest observations first, including failures. Omit the cursor for the first page. Use `next_before` for earlier pages. Limit is 1–60. |

Malformed mints return 400. Read-only mode or cross-site writes return 403, capacity or changed membership 409, write throttling 429 and unavailable storage 503. The UI can open a mint directly at `/?watch=<full-mint>#patrol`.

## MCP over stdio

Use an explicit upgraded server address to discover all five GET-only tools. The original public default advertises the three legacy tools until a server is selected. The adapter speaks MCP `2024-11-05`. It returns JSON as text or `isError` with the HTTP error. Exact ticker mode remains available through HTTP and the UI.

```json
{
  "mcpServers": {
    "tailcheck": {
      "command": "python3",
      "args": ["/absolute/path/to/tailcheck-agent/mcp_server.py"],
      "env": {"TAILCHECK_API_BASE": "http://127.0.0.1:8403"}
    }
  }
}
```

Call `tailcheck_verdict` with `q`, `tailcheck_wallet` with `address`, `tailcheck_health` or `tailcheck_watchlist` with an empty object, and `tailcheck_changes` with `mint`. The last tool returns the newest page. Use HTTP for deeper history. No MCP tool can change membership or start a patrol.

## Architecture, budgets and limits

**Web.** [app.py](app.py) serves the native UI and orchestrates [CoinGecko](coingecko.py), the pure rule engine, the independent RPC check and the caller policy. The verdict cache defaults to 300 seconds. `served_at` and `as_of` have different meanings. The original rate budget is 30 units per IP per five minutes, one per verdict and three per wallet. Wallet triage displays up to ten holdings and checks up to three priced non-majors. Keep the origin private behind a trusted proxy that replaces forwarding headers and preserves Host. A browser cancellation can leave server work in progress.

**Shared state.** [watchlist.py](watchlist.py) uses SQLite schema version 1. A new file is initialized on first use at `var/tailcheck.sqlite3`. Use the same absolute `TAILCHECK_DB` path for both processes in production, in a service-owned directory outside the release tree. Keep the directory at 0700 and file at 0600. The watchlist, runs and per-mint observations have separate lifetimes. There is no automatic pruning. Monitor disk use and back up SQLite consistently. Do not put the file on a shared network filesystem.

**Public writes.** There are no accounts. Anyone reaching the write endpoints can fill the list or remove someone else's entry. Addresses must decode to 32 bytes in base58. Syntax alone cannot prove an initialized mint. Writes have a 512-byte body cap, cross-site checks and per-process rolling five-minute budgets of 8 per socket peer and 30 overall. A reverse proxy may share one peer allowance across visitors. Controls reset on restart. Apply edge access controls for a private group or set `WATCHLIST_WRITES=0` to freeze membership. No public endpoint triggers a worker.

**Patrol.** [patrol.py](patrol.py) runs once per invocation. Install the example [service](deploy/tailcheck-patrol.service) and [timer](deploy/tailcheck-patrol.timer) only after matching the account, checkout path, external environment file and database to the web service. The timer schedules UTC minutes 00 and 30. Starting the web server alone does not install it.

| Operator setting | How to tune it |
|---|---|
| `WATCHLIST_LIMIT` | Choose 1–10 mints. Lowering the limit keeps existing members visible and records over-limit skips. |
| `PATROL_INTERVAL_MINUTES` | Choose 30–1440 minutes. Align the timer to the window and restart both processes when changing it. |
| `PATROL_SPACING_SECONDS` | Space mint investigations by 5–60 seconds. Reduce the list or frequency for a smaller quota. |
| `WATCH_WRITES_PER_5MIN`, `WATCH_GLOBAL_WRITES_PER_5MIN` | Set the peer and process write budgets independently of the existing verdict rate. |

- The default is 5 mints, up to 10. Windows are at least 30 minutes. A full default round costs up to 25 CoinGecko requests plus 5 RPC reads. Mints run serially with a 15-second gap and a 10-second provider socket timeout. HTTP 401, 403, 429 or 503 stops further mint lookups in the batch. Skips receive errors. A partial or failed round exits nonzero. Budget separately for interactive traffic.
- The worker takes a host file lock, freezes membership and calls the investigator directly, bypassing the HTTP cache. Short transactions commit one result per mint and UTC window. A repeated completed window is a no-op. An interrupted run resumes unsaved entries in the same window. A later run marks unfinished older work as interrupted. A crash before commit may cost another fetch. The unique key prevents duplicate observations.
- Every valid report, including a refusal, records its time, score or null, interval, verdict, decision, gaps, source times, cache flag, snapshot hash, notice SHA-256 when available and RPC result. The first valid report establishes a baseline. Only score, verdict, comparable notice or decision changes count. Hash churn, interval movement or a clock change alone cannot create a change. `no_change` describes returned fields. It never proves upstream freshness. Errors have no substitute values. Recovery compares with the last valid observation.

**Chain check.** [solana_rpc.py](solana_rpc.py) defaults to `https://api.mainnet-beta.solana.com` when `SOLANA_RPC_URL` is absent. Explicitly empty disables RPC. A trusted HTTPS endpoint may replace it. Each uncached single-mint investigation attempts at most one finalized `getAccountInfo` with `jsonParsed`. There are no retries or redirects. The wait is bounded to two seconds with four concurrent workers per process and a 128 KiB response cap. No RPC runs for wallet triage or offline demos.

An initialized SPL Token or Token-2022 mint must have matching program identifiers. Only an explicit null authority is revoked. Supply uses exact unsigned integers compared with raw `token.total_supply` and sent as decimal strings for browser precision. Normalized floats are excluded. Decimals are compared separately. Program ownership lacks a CoinGecko counterpart here. Disagreement goes into `conflicts` and gaps. RPC failure leaves a gap. Neither changes score, rules, refusal, coverage or CoinGecko snapshot hash.

Data by [CoinGecko API](https://www.coingecko.com/en/api). Scores and policy are TailCheck's own. The wallet balance mapping is adapted from the team's Weekbook work. Research only. No financial advice.
