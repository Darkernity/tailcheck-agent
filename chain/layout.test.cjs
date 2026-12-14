'use strict';
const {verify,digest}=require('./anchor.cjs');
const assert=require('node:assert/strict');
const hash=digest();
const owner={equals:k=>k===owner},publisher={toBuffer:()=>Buffer.alloc(32,4)};
const bytes=Buffer.concat([Buffer.from("TAILCHK1"),hash,publisher.toBuffer(),Buffer.alloc(16)]);
bytes.writeBigUInt64LE(72n,72);
bytes.writeBigInt64LE(1797249900n,80);
const result=verify({owner,data:bytes,executable:false},owner,publisher,hash);
assert.equal(result.slot,72);
assert.equal(result.sha256,hash.toString('hex'));
for (const index of [0,8,39,40,71]){
 const bad=Buffer.from(bytes);
 bad[index]^=1;
 assert.throws(()=>verify({owner,data:bad,executable:false},owner,publisher,hash));
}
console.log("Verified layout and hash counterexamples");
