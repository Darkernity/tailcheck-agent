'use strict';
// No wallet library or key access on the hash-only path.
const fs = require('node:fs');
const path = require('node:path');
const {createHash} = require('node:crypto');
const EXPECTED = '81e4f6d6262e53de22881a4ab9e1592f674987f6225e949fa293d5b90f022f0d';
const DEVNET = 'https://api.devnet.solana.com';
const FILE = path.join(__dirname, 'bonk-change.json');

function canonical(value) {
  if (Array.isArray(value)) return value.map(canonical);
  if (value && typeof value === 'object') {
    return Object.fromEntries(Object.keys(value).sort().map(k => [k,canonical(value[k])]));
  }
  return value;
}

function digest(file = FILE) {
  const src = JSON.parse(fs.readFileSync(file, 'utf8'));
  const item = src.items ? src.items.find(i => i.id === 'tailcheck:1797238800:DezXAZ8z7PnrnRJjz3wXBoRgixCa6xjnB7YaB1pPB263') : src;
  const bytes = Buffer.from(JSON.stringify(canonical(item)), 'utf8');
  const hash = createHash('sha256').update(bytes).digest();
  if (hash.toString('hex') !== EXPECTED) throw Error('Evidence mismatch');
  return hash;
}

function verify(info, program, publisher, hash) {
  if (!info || info.executable || !info.owner.equals(program)) throw Error('Bad owner');
  const d = info.data;
  if (d.length !== 88 || !d.subarray(0,8).equals(Buffer.from('TAILCHK1')) ||
      !d.subarray(8,40).equals(hash) || !d.subarray(40,72).equals(publisher.toBuffer()))
    throw Error('Bad record');
  const slot = Number(d.readBigUInt64LE(72)), unixTime = Number(d.readBigInt64LE(80));
  if (![slot, unixTime].every(v => Number.isSafeInteger(v) && v > 0)) throw Error('Bad clock');
  return {slot, unixTime, sha256:hash.toString('hex')};
}

async function main(args) {
  const [mode, file] = args;
  const hash = digest(file);
  if (mode === 'hash') return console.log(hash.toString('hex'));
  if (!['write-devnet','read-devnet'].includes(mode)) throw Error('Missing explicit mode');
  const {Connection,PublicKey,Keypair,Transaction,SystemProgram,TransactionInstruction,sendAndConfirmTransaction} = require('@solana/web3.js');
  const rpc = new Connection(DEVNET, {commitment:'finalized',disableRetryOnRateLimit:true});
  const program = new PublicKey(process.env.TAILCHECK_PROGRAM_ID);
  if (!(await rpc.getAccountInfo(program))?.executable) throw Error('No program');
  let account, publisher, signature;
  if (mode === 'write-devnet') {
    const p = process.env.TAILCHECK_DEVNET_KEYPAIR;
    if (!p || !path.isAbsolute(p)) throw Error('Missing devnet keypair path');
    const payer = Keypair.fromSecretKey(Uint8Array.from(JSON.parse(fs.readFileSync(p,'utf8'))));
    const record = Keypair.generate();
    account = record.publicKey;
    publisher = payer.publicKey;
    const lamports = await rpc.getMinimumBalanceForRentExemption(88);
    const tx = new Transaction().add(
      SystemProgram.createAccount({fromPubkey:publisher,newAccountPubkey:account,lamports,space:88,programId:program}),
      new TransactionInstruction({programId:program,keys:[
        {pubkey:account,isSigner:true,isWritable:true},
        {pubkey:publisher,isSigner:true,isWritable:false}
      ],data:hash})
    );
    console.error('Pending devnet record',account.toBase58(),'publisher',publisher.toBase58());
    signature = await sendAndConfirmTransaction(rpc,tx,[payer,record],{commitment:'finalized',maxRetries:0});
    console.error('Confirmed devnet signature',signature);
  } else {
    account = new PublicKey(process.env.TAILCHECK_ACCOUNT);
    publisher = new PublicKey(process.env.TAILCHECK_PUBLISHER);
    signature = process.env.TAILCHECK_SIGNATURE;
    if (!signature) throw Error('Missing signature');
  }
  const proof = verify(await rpc.getAccountInfo(account,'finalized'),program,publisher,hash);
  const tx = await rpc.getTransaction(signature,{commitment:'finalized',maxSupportedTransactionVersion:0});
  const keys = tx?.transaction.message.staticAccountKeys || [];
  if (!tx?.meta || tx.meta.err !== null || tx.slot !== proof.slot ||
      ![program,account,publisher].every(pk => keys.some(k => k.equals(pk)))) throw Error('Unconfirmed receipt');
  console.log(JSON.stringify({program:program.toBase58(),account:account.toBase58(),
    publisher:publisher.toBase58(),signature,...proof}));
}
module.exports = {canonical,digest,verify};
if (require.main === module) main(process.argv.slice(2)).catch(() => {
  console.error('No verified receipt. Reconcile any pending devnet account before a retry.');
  process.exitCode = 1;
});
