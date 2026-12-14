# TailCheck Agent

**Which mint should the next patrol read first?** A low score can still pause a research draft. Compare Solana pool prices, inspect the recorded decision and check what the worker read next.

## Follow a recheck in 60 seconds

1. Open [Pool spreads](http://127.0.0.1:8403/#board) on a populated instance. Switch to **Risk** and expand the top result. Compare prices for the same mint on page one of CoinGecko pools. The unweighted spread is `100 × (high − low) / median`. Fewer than two prices gives unknown. Missing any reserve withholds the total. These observations do not identify stock tokens, US equity prices or executable routes.
2. Open [Recheck queue](http://127.0.0.1:8403/#receipts). A paused change can move one existing read forward. Expand a row for the due window, original and assigned positions and the next observed decision. Select **Recompute policy & hashes** and **Save evidence JSON**. On a fresh database use the [synthetic worker walkthrough](#compare-two-patrols) or the archived alert below.
3. Open [BONK proof](http://127.0.0.1:8403/#devnet). The archived 09:00 UTC change on Dec 14 scored 10/100 and paused for a source conflict. Replaying it never schedules work. The optional devnet check covers the original alert only. Unknown means the chain comparison is unconfirmed.

The board and priority scheduler are candidate code. The deployment observations and screenshots below predate them. Offline checks used a real archived alert, recorded BONK pool fields and explicitly synthetic patrol runs. No network call is necessary to replay the policy.

### What the worker actually does

At the end of a window [the worker](patrol.py) commits one [policy receipt](policy.py) per change or error with the completion marker. Baseline and unchanged rows create none. `priority-recheck-v1` considers scored changes with an advancing previous window, a snapshot digest and a recognized paused `research-only-v1` decision. Valid reasons are source conflict, public notice, upper bound or verdict, unresolved checks and unknown holder time. Errors, missing evidence, ready decisions and unsupported inputs receive no priority. Rank is risk score descending, then full mint ascending. At most three positions are reserved per window. Overflow receives `window_cap`. All receipts have `trade_authorized=false`.

At the next contiguous window [the store](watchlist.py) recomputes the prior decisions and freezes the new roster order. Only the same enrollment and interval in the same synthetic or worker mode qualify. Removing and re-adding a mint cannot revive its old priority. An interrupted worker resumes uncommitted reads in roster order. No extra price requests, accelerated timers, orders, chain writes or transfers result from priority. `none` means no task, `queued` awaits a run, `pending` has an assigned position, `skipped` means the new roster did not accept it, `expired` means the due window passed without a run, `failed` includes provider errors and aborted reads. Only `observed` links to a subsequent non-error observation. A new observation can still withhold its score.

`GET /api/board` reads the latest started roster and up to four receipt windows within 48 runs. Running, missing, old and failed observations never borrow a previous price. Each receipt hashes its JSON fields except `sha256` with recursive key sorting, compact UTF-8, no trailing newline and no floats in the event projection. The later `follow_up` and market panel are separate reads. Recompute from the saved file locally.

```sh
python3 -B policy.py < tailcheck-board.json
node chain/anchor.cjs hash
```

This checks policy consistency for the supplied events and the pinned alert bytes. It cannot authenticate the operator, prove completeness, re-score raw inputs or verify RPC. For a specific scheduled read, compare the full mint and window in `/api/changes?mint=<mint>&before=<window+1>&limit=1` against the event, then repeat for `due_window` and compare the returned snapshot hash with `follow_up.snapshot_sha256`. The browser uses Web Crypto on HTTPS or localhost. The offline Python verifier works without a browser.

[Try a refusal offline](#try-it-without-a-key) · [Compare patrols](#compare-two-patrols) · [Check a live mint](#run-with-provider-access) · [MCP tools](#mcp-over-stdio)

| What a researcher needs to know | What TailCheck does |
|---|---|
| Which token did I mean? | Returns **HTTP 409** with mint choices for ambiguous, fuzzy-only or truncated matches with candidates. A popular lookalike never wins by pool size. |
| Why stop on a low score? | A listing notice adds **zero points**, raises a scored verdict to at least CAUTION and pauses the draft for review. The source text is in the report. |
| What if the evidence is incomplete? | Missing mandatory inputs yield **INSUFFICIENT_EVIDENCE**, a null score and no interval. Gaps in optional evidence stay visible on scored reports. |
| Did anything change while the tab was closed? | A separate worker records observations. Compare the score, verdict, notice fingerprint and research decision. An unsuccessful investigation gets an **error** row with no carried-forward score. |
| Can I check the permissions myself? | Compare CoinGecko and finalized Solana mint data side by side. A missing counterpart reads **unknown**. RPC cannot rescue a refusal or change a score. |

TailCheck is a deterministic research tool. It has no wallet connection, signing, custody or trade execution. Watchlist writes and optional approved notification subscriptions are separate from research. The MCP tools are read-only.

![Deployed patrol history on 2026-12-14: 07:49 UTC baseline and 08:00 UTC timer round, both 13/100 CAUTION with the draft paused](docs/screenshots/05-patrol.png)

**Earlier features** · [Wallet patrol and alert feeds](#wallet-patrol-and-alert-feeds) · [Market evidence and preflight](#market-evidence-and-preflight). The dated deployment observations below predate these additions.

## Verified on the live server, 2026-12-14 (UTC)

- **Patrol is real and running.** BONK has 11 recorded observations from 07:49 to 12:30 UTC (one manual baseline, then the systemd timer every 30 minutes); the shared list holds **8 of 10 slots** since a public-wallet import at 11:29 UTC, and the 12:30 round finished `ok` with 8 mints. Three real `change` alerts are in the JSON/RSS inbox (09:00, 12:00, 12:01 UTC). Baselines and no-change rounds produce no alerts. Counts keep moving; check the home strip for the current round.
- **The risk gate stops real tokens.** Fresh BONK and ANT decisions on Dec 14 both paused on `source_conflict` (exact supply disagreement between CoinGecko and finalized Solana RPC), so the draft endpoint requests no order and no simulation for them. No live token has reached `RESEARCH_READY` yet, and we did not loosen thresholds to manufacture one. The order-and-simulation plumbing was verified separately in a test harness on Dec 14: one Jupiter V2 unsigned order for 10,528 ANT atoms passed pair/amount/route/taker checks, and mainnet `simulateTransaction` returned `err: null` at slot 481409181. That proves the pipeline, not an approved trade; nothing was signed or broadcast.
- **Our own Solana program, devnet.** Program `AzTrVMMaEVbxEr7GcZJ5z9cJJV8kT8q7Ckvb5wJCCr8i` (native Rust, no Anchor/Memo) holds a write-once record of the 09:00 UTC BONK change digest at account `3sxxkvbiz3rhyYo235FeYKMGjT7PeUpWR96aTz6hJgao`, transaction `3MFWetCNcUzMUmU2AETQCjaF4aHMNJ7HwEqNevNYG6uwq9skuw89rLgHHhZiE5QsFrH7T29GYA7HZKUKTyafDFUC`, slot 532982170. `GET /api/anchor` re-reads devnet and compares every field. Test network only; a digest proves bytes, not upstream truth, and the program is upgradeable.
- **Boundaries.** Webhooks are off by default and off on the live server (RSS/JSON are the delivered feeds; no Telegram). No wallet connection, signing button, custody or broadcast. That build ran 136 offline tests. The candidate runs 149 tests in an empty environment. We claim no real users or retention; the public examples are ours to verify, not adoption.

![Live BONK draft paused on a fresh check, 2026-12-14 12:39 UTC: no Jupiter order or simulation](docs/screenshots/07-draft-blocked.png)

![Solana devnet BONK evidence verified on the live page, with Explorer links](docs/screenshots/08-devnet-anchor.png)

## Check a proposed sale without signing

Open [Unsigned swap draft](http://127.0.0.1:8403/#draft) or follow **Check a swap draft** from a verdict. If that report paused the draft, its reason and time appear before you enter an address. Submitting runs a separate fresh check. A Weekbook handoff fills the mint and exact amount locally. Confirm both and enter a public Solana wallet address. Only base-unit digits are accepted. No decimal points, scientific notation, leading zero, numeric JSON or amounts over `18446744073709551615`. Never enter a secret. TailCheck has no sign, execute or broadcast path.

```sh
# Set PUBLIC_WALLET to an address you may share with Jupiter. This call never signs.
jq -nc --arg wallet "${PUBLIC_WALLET:?set a public address}" \
  '{mint:"DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263",wallet:$wallet,amount_atomic:"100000"}' |
curl -sS -H 'Content-Type: application/json' --data-binary @- http://127.0.0.1:8403/api/draft
```

The endpoint bypasses verdict caching and spends three units of the check budget. There are also ten draft attempts per peer and thirty per server process per five minutes. The existing score and research policy are unchanged. A paused decision returns the reasons, source times and available RPC comparisons. There is no Jupiter or simulation request. Synthetic examples always stop. On Dec 14, 2026 at 11:29:08 UTC the deployed investigation returned BONK 10/100 CAUTION, a supply mismatch at RPC slot 481392799, and `source_conflict`. The new route was tested locally with those recorded fields. A future fresh check can differ.

Only `RESEARCH_READY` with `pause=false` can request [Jupiter V2 order](https://developers.jup.ag/docs/swap/order-and-execute). Jupiter then receives the public taker, sell mint, atomic amount and USDC mint. Solana mainnet RPC receives the unsigned base64 transaction for [simulateTransaction](https://solana.com/docs/rpc/http/simulatetransaction), with `sigVerify=false` and the original blockhash. There is no order retry. The single-process gate permits one provider call at a time, waits at least two seconds after completion, pauses for five minutes on HTTP 403/429 and thirty seconds on other transport failures. Run only one web process per shared budget. These controls do not coordinate other apps on the same egress IP. The server neither caches drafts nor records wallet bodies in its logs. Disable body logging at the proxy.

Leave `JUPITER_ORDER_URL` unset for `https://api.jup.ag/swap/v2/order` and `DRAFT_RPC_URL` unset for `https://api.mainnet-beta.solana.com`. The official `https://api.mainnet.solana.com` RPC is also accepted. Only HTTPS on port 443 is permitted. Empty or invalid overrides disable downstream requests. This is independent of `SOLANA_RPC_URL` for the existing evidence check.

| Draft status | Interpretation |
|---|---|
| paused | The risk policy stopped the order. Review the decision trail. |
| simulated | RPC returned an explicit null error. Copy unsigned base64 or download JSON to inspect in your own wallet tools. |
| simulation_failed | A real simulation error in the response. Review err, the last six log lines and unitsConsumed when available. |
| unknown | No confirmed order or simulation. Missing data and access limits never become successes. |

A verified order can accompany a failed or unavailable simulation in API JSON. The page withholds export in those cases. Amount, pair, route and taker checks do not decode every instruction. Inspect instructions and amounts independently before any signing in your own wallet tool. The blockhash expires. No trade is authorized. The browser never signs. A cancelled browser request can leave provider work running.

## Recorded activity and optional devnet evidence

The home strip reads the last run, current membership and total non-synthetic change/error count from existing APIs. It distinguishes missing, synthetic, overdue and failed runs. Pool medians display up to eight significant digits. More than sixteen formatted characters use scientific notation. The single-line cell has its own scroll area for extreme widths or font scaling.

See [chain instructions](chain/README.md). Deployed on Solana devnet on 2026-12-14: program `AzTrVMMaEVbxEr7GcZJ5z9cJJV8kT8q7Ckvb5wJCCr8i`, record `3sxxkvbiz3rhyYo235FeYKMGjT7PeUpWR96aTz6hJgao` at slot 532982170, transaction `3MFWetCNcUzMUmU2AETQCjaF4aHMNJ7HwEqNevNYG6uwq9skuw89rLgHHhZiE5QsFrH7T29GYA7HZKUKTyafDFUC` (test network, no mainnet funds). The public receipt is `anchor.json`. An absent or malformed `anchor.json` disables RPC verification and its discovery entry. The independent pinned local replay remains available. Only a configured receipt enables `GET /api/anchor`. It compares a finalized devnet account to the archived BONK change, owner, publisher, layout and recorded clock. Timeout is three seconds. Verified results are cached for sixty seconds, unknown for ten. A match only verifies the bytes. The transaction is checked separately by the devnet client.

## Optional patrol Webhooks

Off by default. Telegram is omitted because no bot token was provisioned. Use RSS or JSON without registration. To enable Webhooks, configure the same HTTPS `TAILCHECK_PUBLIC_URL`, private database directory and comma-separated `TAILCHECK_WEBHOOK_URLS` in the web service and the worker. Approve **only exact endpoints you control**, with plain HTTPS DNS hostnames, port 443 implicit and simple paths. No secrets in URLs. Empty disables the feature. Restrict outbound traffic to approved receivers at the network layer as well.

Send same-origin POST JSON to `/api/webhooks` with `Origin` matching the configured public origin, the matching `Host`, and a privately generated, randomly selected 32-byte management token as 64 lowercase hex characters. Protect this token. The server stores only its SHA-256. Limit eight attempts per socket peer and twenty overall per five minutes. Maximum three subscriptions, including disabled ones. Each URL may be registered once.

```json
{"action":"subscribe","token":"<management token>","url":"https://receiver.example.org/alerts"}
{"action":"status","token":"<management token>"}
{"action":"unsubscribe","token":"<management token>"}
```

Only the first 201 contains the 32-byte hex `secret`. A repeated subscription returns state without revealing it. If the first reply is lost, check status, unsubscribe and register anew. Status includes up to ten latest delivery records. Unsubscribe removes the record, signing key and logs. An in-flight delivery may still arrive. Re-enable a disabled receiver by unsubscribing first.

The receiver gets the exact JSON Feed item. Verify `X-TailCheck-Signature` as `sha256=` plus lowercase HMAC-SHA256 with the decoded secret over the ASCII `X-TailCheck-Timestamp` in Unix seconds, a dot and the raw request body. Compare in constant time, apply a freshness check, and deduplicate on the signed body `id` (also `X-TailCheck-ID`). Return 2xx within four seconds and at most 4096 response bytes. No redirects. All DNS answers must be public at registration and delivery. TLS connects to a validated numeric address while verifying the hostname.

The one-shot worker reads the newest 60 non-synthetic alerts after commit. This bounded catch-up may miss older backlog. At most 12 sends per invocation. Attempts are committed before sending. Retry eligibility begins after five minutes on a later worker run. Three consecutive failures or three failures of the same event disable delivery. An interrupted final attempt remains uncertain. A private `.hooks.sqlite3` file beside `TAILCHECK_DB` keeps at most 120 events per subscriber and the signing secrets. Restrict the directory to 0700 and file to 0600. No guaranteed delivery. Use `TAILCHECK_TEST_LOOPBACK=1 python3 -B -m unittest discover -s tests -p test_hooks.py` for an isolated local HTTP receiver. This test setting has no effect on production transport.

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

Use Python 3.10+ with SQLite on Linux and a modern browser. The web application uses the standard library and plain HTML, CSS and JavaScript. Run from this directory. For the full offline suite also provide Node 18+ on PATH. The DOM, hash and layout tests need no npm packages. The separate devnet client needs web3.js only for network operations.

```sh
python3 -B -m unittest discover -s tests -v
python3 -B tests/local_smoke.py
# HTTP handlers over memory streams on hosts without loopback access
python3 -B tests/local_smoke.py --in-process
python3 -B app.py
```

The optional smoke test needs permission to bind an ephemeral loopback port. It creates a temporary database, checks HTTP and MCP, and exits. Unit tests need no listener. The application listens on `127.0.0.1:8403` by default.

1. [See a refusal](http://127.0.0.1:8403/?demo=1&case=refusal). Read **Score withheld**. The synthetic fixture has had its pools removed.
2. [Restore the sample pools](http://127.0.0.1:8403/?demo=1). Open **How the verdict formed** and select a rule to inspect the threshold, raw inputs, source field and clock. Both fixture variants use **2026-12-11 00:00 UTC**.
3. [Open Watchlist & patrol](http://127.0.0.1:8403/#patrol). A new database starts empty with no recorded patrol. The following editing steps require a writable local list. **Use BONK mint** only fills the input. **Add to watchlist** saves the address. Reload to confirm it persists. A new entry has no observation until a worker checks it. With no key a worker records an error.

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

## Wallet patrol and alert feeds

On a writable local instance, open [Wallet](http://127.0.0.1:8403/#wallet), enter a public Solana address and choose **Add wallet mints to patrol**. This separate action writes to a public list. The existing **Check wallet** still performs a first-page triage of up to three mints without writing. Enrollment does not run an investigation in the browser.

- One import reads up to **300 rows** from [CoinGecko wallet balances](https://docs.coingecko.com/reference/wallet-token-balances) for Solana, in up to three pages of 100. A positive balance and a valid mint are required. SOL including wrapped SOL, USDC and USDT are excluded by address. Use positive USD value or a positive unit price times balance when value is missing or rounded to zero. Invalid or negative values carry no rank. Duplicate mints take their largest observed value. The order is descending USD.
- The list defaults to **10 shared slots** (also the Dec 14 live setting, deployment environment takes precedence), configurable from 1 to 30. Import commits in one SQLite transaction, skips existing members and never evicts someone else. The receipt separates added mints, existing mints, eligible mints truncated by capacity and unscanned balance rows. The last count may be unknown if the provider omits its total. Unscanned rows have no known eligibility. Pages are observations at different times. A failed lookup writes nothing.
- The server caches the scan in memory under the wallet address for the configured TTL. A repeat uses current membership and available capacity. SQLite stores only the public mints and membership times. CoinGecko receives the address. The wallet is never periodically rescanned. New mints wait for a subsequent worker window. Deleting a mint leaves history public.
- Open [Alert inbox](http://127.0.0.1:8403/#alerts) or subscribe to [RSS 2.0](http://127.0.0.1:8403/api/alerts.rss) or [JSON](http://127.0.0.1:8403/api/alerts). Only recorded, non-synthetic **change** and **error** rows qualify. Each stable ID includes the window and mint. Select one to open its history at that window. Baselines, unchanged reports and synthetic walkthroughs produce no alerts. Check the heartbeat separately for a missing worker. Readers poll these feeds. An optional Webhook requires server configuration. Telegram is unavailable.
- Both feeds support optional full `mint`, `limit` from 1 to 60 (default 30) and `before` using JSON's opaque `next_before`. A shared feed allowance permits 60 requests per IP per five minutes. Set `TAILCHECK_PUBLIC_URL` to the canonical origin for feed links. The default points to the project site. Set it to `http://127.0.0.1:8403` for local links.

## Market evidence and preflight

Open [Trade preflight](http://127.0.0.1:8403/?preflight=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263#preflight), enter USD size and run the check. The link only fills the mint. The page separates the research decision from the estimate. A ready draft never authorizes a trade. A refusal still withholds the score.

```sh
curl 'http://127.0.0.1:8403/api/preflight?mint=DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263&amount_usd=100'
```

[market.py](market.py) uses every pool on the already fetched [CoinGecko token pools page](https://docs.coingecko.com/reference/top-pools-contract-address), including rows beyond the ten shown in the legacy table. No extra price requests. The queried mint's `token_price_usd` avoids guessing the base side. Each positive price has a signed deviation of `100 × (price − median) / median`. The high–low band uses the same unweighted median. Fewer than two prices means unknown spread. A spread of at least **2%** raises an informational warning. This is a local display threshold. Neither market evidence nor amount changes the score, gates, snapshot fingerprint or research policy.

Page-one reserve shares use `reserve_in_usd`. HHI is the sum of squared percentage shares, up to 10,000. Missing reserves or no positive total leave concentration, deepest share and impact unknown. For the deepest reported pool, a balanced constant-product model assumes half its total USD reserve on the input side. Estimated average shortfall versus spot is `100 × size / (reserve / 2 + size)` percent. It ignores fees, concentrated liquidity and routing. This is an **estimate**, with no execution, external reference price or guaranteed proceeds. The separate sell-size ratio retains its original definition.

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

| Endpoint | Result |
|---|---|
| `POST /api/draft` | Full mint, public wallet and amount_atomic string. New investigation, gated unsigned order and simulation. |
| `GET /api/board` | Latest roster, nullable page-one evidence, priority receipts, follow-up states and a separate archived replay. No parameters. |
| `GET /api/anchor` | Only when configured. Verified devnet digest or unknown. |
| `POST /api/webhooks` | Only when enabled. Subscribe, check delivery status or unsubscribe. |
| `GET /api/preflight?mint=…&amount_usd=…` | One full mint and a positive finite USD size up to 1 trillion. Returns the verdict, `decision.pause`, `impact.estimate_pct`, assumptions, `market_structure` and nullable `spread_warning`. |
| `POST /api/watchlist/wallet` | JSON with only `{"address":"<full address>"}`. HTTP 200 includes `added`, `already_watched`, `truncated_count`, `truncated`, `limit`, `scan_limit` and `unscanned_count`, even at capacity. |
| `GET /api/alerts` and `GET /api/alerts.rss` | Pull the public inbox without running patrol. |
| `GET /api/watchlist` | Current members, latest status, capacity, configured window and `last_run`. Null means no recorded run. |
| `POST /api/watchlist` | Send `application/json` with only `{"mint":"<full mint>"}`. Creation returns 201. Retrying an existing membership returns 200 without another entry. |
| `DELETE /api/watchlist?mint=…&added_at=…` | Removes future membership. Pass the optional URL-encoded membership time to guard against a delayed delete after re-addition. A running lookup can finish. Existing history stays public. |
| `GET /api/changes?mint=…&limit=30&before=…` | Newest observations first, including failures. Omit the cursor for the first page. Use `next_before` for earlier pages. Limit is 1–60. |

Malformed mints return 400. Read-only mode or cross-site writes return 403, single-mint capacity or changed membership 409, write throttling 429 and unavailable storage 503. The UI can open a mint directly at `/?watch=<full-mint>#patrol`.

## MCP over stdio

Use an explicit upgraded server address to discover all seven GET-only tools. The original public default advertises the three legacy tools until a server is selected. The adapter speaks MCP `2024-11-05`. It returns JSON as text or `isError` with the HTTP error. Exact ticker mode remains available through HTTP and the UI.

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

Call `tailcheck_verdict` with `q`, `tailcheck_wallet` with `address`, `tailcheck_health` or `tailcheck_watchlist` with an empty object, and `tailcheck_changes` with `mint`. The last tool returns the newest page. Use HTTP for deeper history. Call `tailcheck_alerts` with an empty object or a full `mint` to filter. Call `tailcheck_preflight` with `{"mint":"DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263","amount_usd":100}`. No MCP tool can change membership or start a patrol.

## Architecture, budgets and limits

**Web.** [app.py](app.py) serves the native UI and orchestrates [CoinGecko](coingecko.py), the pure rule engine, the independent RPC check and the caller policy. The verdict cache defaults to 300 seconds. `served_at` and `as_of` have different meanings. The original rate budget is 30 units per IP per five minutes, one per verdict or preflight and three per wallet triage or import. The latter also uses the shared write allowance. Preflight reuses the full-mint verdict cache and re-evaluates the draft pause on cache hits. The process caches up to 512 entries. Wallet triage displays up to ten holdings and checks up to three priced non-majors. Keep the origin private behind a trusted proxy that replaces forwarding headers and preserves Host. A browser cancellation can leave server work in progress.

**Shared state.** [watchlist.py](watchlist.py) uses SQLite schema version 1. A new file is initialized on first use at `var/tailcheck.sqlite3`. Use the same absolute `TAILCHECK_DB` path for both processes in production, in a service-owned directory outside the release tree. Keep the directory at 0700 and file at 0600. The watchlist, runs and per-mint observations have separate lifetimes. There is no automatic pruning. Monitor disk use and back up SQLite consistently. Do not put the file on a shared network filesystem.

**Public writes.** Use `WATCHLIST_WRITES=0` to freeze all roster edits during public review. Checks, board, history, feeds and wallet triage remain readable. Local direct writes retain their previous default when this variable is unset. Forwarded requests also require `WATCHLIST_PROXY_WRITES=1` to opt into edits. Keep the origin on loopback behind a proxy that sets forwarding headers. Header presence is an extra restriction, never authentication. Read `GET /api/watchlist` and respect `writable`. A stale client receives HTTP 403 when frozen.

There are no accounts. Anyone reaching the write endpoints can fill the list or remove someone else's entry. Addresses must decode to 32 bytes in base58. Syntax alone cannot prove an initialized mint. Writes have a 512-byte body cap, cross-site checks and per-process rolling five-minute budgets of 8 per socket peer and 30 overall. A reverse proxy may share one peer allowance across visitors. Controls reset on restart. Apply edge access controls for a private group or set `WATCHLIST_WRITES=0` to freeze membership. No public endpoint triggers a worker.

**Patrol.** [patrol.py](patrol.py) runs once per invocation. Install the example [service](deploy/tailcheck-patrol.service) and [timer](deploy/tailcheck-patrol.timer) only after matching the account, checkout path, external environment file and database to the web service. The timer schedules UTC minutes 00 and 30. Starting the web server alone does not install it.

| Operator setting | How to tune it |
|---|---|
| `WATCHLIST_LIMIT` | Choose 1–30 mints. Lowering the limit keeps existing members visible and records over-limit skips. |
| `PATROL_INTERVAL_MINUTES` | Choose 30–1440 minutes. Align the timer to the window and restart both processes when changing it. |
| `PATROL_SPACING_SECONDS` | Space mint investigations by 5–60 seconds. Reduce the list or frequency for a smaller quota. |
| `WATCH_WRITES_PER_5MIN`, `WATCH_GLOBAL_WRITES_PER_5MIN` | Set the peer and process write budgets independently of the existing verdict rate. |

- The default is 10 mints, up to 30. The deployment environment takes precedence. Windows are at least 30 minutes. A full default round costs up to 50 CoinGecko requests plus 10 RPC reads. Mints run serially with a 15-second gap and a 10-second provider socket timeout. HTTP 401, 403, 429 or 503 stops further mint lookups in the batch. Skips receive errors. A partial or failed round exits nonzero. Budget separately for interactive traffic.
- The worker takes a host file lock, freezes membership and calls the investigator directly, bypassing the HTTP cache. Short transactions commit one result per mint and UTC window. A repeated completed window is a no-op. An interrupted run resumes unsaved entries in the same window. A later run marks unfinished older work as interrupted. A crash before commit may cost another fetch. The unique key prevents duplicate observations.
- Every valid report, including a refusal, records its time, score or null, interval, verdict, decision, gaps, source times, cache flag, snapshot hash, notice SHA-256 when available and RPC result. The first valid report establishes a baseline. Only score, verdict, comparable notice or decision changes count. Hash churn, interval movement or a clock change alone cannot create a change. `no_change` describes returned fields. It never proves upstream freshness. Errors have no substitute values. Recovery compares with the last valid observation.

**Chain check.** [solana_rpc.py](solana_rpc.py) defaults to `https://api.mainnet-beta.solana.com` when `SOLANA_RPC_URL` is absent. Explicitly empty disables RPC. A trusted HTTPS endpoint may replace it. Each uncached single-mint investigation attempts at most one finalized `getAccountInfo` with `jsonParsed`. There are no retries or redirects. The wait is bounded to two seconds with four concurrent workers per process and a 128 KiB response cap. No RPC runs for wallet triage or offline demos.

An initialized SPL Token or Token-2022 mint must have matching program identifiers. Only an explicit null authority is revoked. Supply uses exact unsigned integers compared with raw `token.total_supply` and sent as decimal strings for browser precision. Normalized floats are excluded. Decimals are compared separately. Program ownership lacks a CoinGecko counterpart here. Disagreement goes into `conflicts` and gaps. RPC failure leaves a gap. Neither changes score, rules, refusal, coverage or CoinGecko snapshot hash.

Data by [CoinGecko API](https://www.coingecko.com/en/api). Scores and policy are TailCheck's own. The wallet balance mapping is adapted from the team's Weekbook work. Research only. No financial advice.
