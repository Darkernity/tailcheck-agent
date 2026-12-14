# TailCheck evidence record · Solana devnet only

This native program records a 32-byte digest once. It cannot update or close a record. Both the new record and its distinct publisher must sign. The record must be writable, owned by this program and entirely zeroed. The system create instruction and the write share one atomic transaction. No Anchor framework, Memo, CPI or on-chain JSON parser.

| Byte offset | Stored field |
|---|---|
| 0–7 | ASCII `TAILCHK1` |
| 8–39 | 32 raw SHA-256 bytes |
| 40–71 | publisher public key, 32 raw bytes |
| 72–79 | `Clock.slot`, little-endian u64 |
| 80–87 | `Clock.unix_timestamp`, little-endian i64 seconds |

The instruction body is just the digest. Account 0 is the new record, account 1 is the signing publisher. The program rejects nonzero state, wrong owner, wrong size, missing signatures, identical accounts and empty hashes. Anyone can publish to a new account they sign for. Readers trust the configured record, publisher and program. An upgrade authority could change program behavior. A digest alone cannot establish truth, publisher identity or permanent availability on a test network.

## Reproduce the evidence

The source is the change item for BONK window 1797238800 in `phase3/evidence-stage1/alerts.json` at 2026-12-14 09:00:05.691434 UTC. It is a change in risk_score. The item includes the original URLs. Use the entire item, recursively sort object keys in ascending order, preserve array order and encode compact JSON as UTF-8, literal Unicode, no BOM or final newline. This item has ASCII keys and only safe integral numbers. No floating-point normalization is implied. SHA-256 must equal `81e4f6d6262e53de22881a4ab9e1592f674987f6225e949fa293d5b90f022f0d`. The exact bytes are in `bonk-change.json`.

```sh
# From tailcheck-agent/chain
node anchor.cjs hash
node anchor.cjs hash ../../../evidence-stage1/alerts.json
sha256sum bonk-change.json
cargo test --offline
cargo-build-sbf --arch v3
wc -c target/deploy/tailcheck_evidence.so
```

## Operator steps on the research host

The client uses Node and an existing `@solana/web3.js` 1.x installation. Provide module resolution via `NODE_PATH` if needed. Use absolute paths to a devnet-only fee payer (`TAILCHECK_DEVNET_KEYPAIR`) and a separate program keypair (`TAILCHECK_PROGRAM_KEYPAIR`), both outside this checkout. Never paste key contents. The client fixes the devnet RPC URL. Before deploying, check available test funds, reserved program capacity, temporary buffers, program data, account rent and transaction fees. The rent queries below cover only two individual sizes. Do not use mainnet. This source was built with SBPF v3 (12,992 bytes) and deployed to devnet on 2026-12-14 as `AzTrVMMaEVbxEr7GcZJ5z9cJJV8kT8q7Ckvb5wJCCr8i`; the verified public receipt is `../anchor.json`.

```sh
set -eu
: "${TAILCHECK_DEVNET_KEYPAIR:?}" "${TAILCHECK_PROGRAM_KEYPAIR:?}"
export TAILCHECK_PROGRAM_ID="$(solana-keygen pubkey "$TAILCHECK_PROGRAM_KEYPAIR")"
devnet=https://api.devnet.solana.com
solana --url "$devnet" --keypair "$TAILCHECK_DEVNET_KEYPAIR" balance
solana --url "$devnet" rent 88
solana --url "$devnet" rent "$((45 + $(wc -c < target/deploy/tailcheck_evidence.so)))"
# Only after operator budget verification
solana --url "$devnet" --keypair "$TAILCHECK_DEVNET_KEYPAIR" program deploy --program-id "$TAILCHECK_PROGRAM_KEYPAIR" target/deploy/tailcheck_evidence.so
solana --url "$devnet" program show "$TAILCHECK_PROGRAM_ID"
test ! -e ../anchor.json && test ! -e ../anchor.pending.json || exit 1
node anchor.cjs write-devnet > ../anchor.pending.json
node -e "const r=require('../anchor.pending.json'); if(!r.account||!r.slot||r.program!==process.env.TAILCHECK_PROGRAM_ID)process.exit(1)"
mv -n ../anchor.pending.json ../anchor.json
```

Recheck from the public receipt without access to a keypair. Require equality of every public field.

```sh
set -eu
export TAILCHECK_PROGRAM_ID="$(jq -er .program ../anchor.json)"
export TAILCHECK_PUBLISHER="$(jq -er .publisher ../anchor.json)"
export TAILCHECK_ACCOUNT="$(jq -er .account ../anchor.json)"
export TAILCHECK_SIGNATURE="$(jq -er .signature ../anchor.json)"
receipt=$(node anchor.cjs read-devnet)
printf '%s' "$receipt" | jq -e --slurpfile original ../anchor.json '. == $original[0]'
```

The write prints public identifiers on stderr for reconciliation. Stdout receives JSON only after finalized account bytes and transaction slot match. On interruption inspect the pending public record and signature in devnet Explorer. Do not repeat a write blindly. To recheck without signing, export `TAILCHECK_ACCOUNT`, `TAILCHECK_PUBLISHER` and `TAILCHECK_SIGNATURE` from that receipt alongside `TAILCHECK_PROGRAM_ID` and run `node anchor.cjs read-devnet`. Install only the verified `anchor.json` in the server's TailCheck root. Never copy build output, keypair files or a pending receipt into a release.
