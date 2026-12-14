"use strict";
(async()=>{
 const node=$('#proof-body'),control=new AbortController();
 const timer=setTimeout(()=>control.abort(),5000);
 try{
  const response=await fetch('/api/anchor',{signal:control.signal,cache:'no-store'});
  if(response.status===404)return;
  const d=await response.json();
  if(!response.ok||d.status!=='verified'||d.network!=='devnet')throw Error();
  $('#proof-state').textContent='Devnet · verified';
  node.innerHTML=`<details class="fold" open><summary>Solana devnet · BONK evidence verified</summary>
   <p>Recorded change · ${esc(at(d.event.date_published))} · ${esc(d.event.summary)}</p>
   <p class="mono">SHA-256 · ${esc(d.sha256)}</p>
   <p>Written at slot ${esc(d.slot)} · ${esc(at(new Date(d.unixTime*1000).toISOString()))} · checked at finalized slot ${esc(d.read_slot)}${d.cached?' · cached':''}</p>
   <p class="small muted">The account matches this archived alert. This does not verify market conditions or the scoring rules.</p>
   <div class="tools"><a href="https://explorer.solana.com/address/${key(d.account)}?cluster=devnet" target="_blank" rel="noopener noreferrer">Explorer · devnet account ↗</a>
   <a href="https://explorer.solana.com/tx/${key(d.signature)}?cluster=devnet" target="_blank" rel="noopener noreferrer">Devnet transaction ↗</a>
   <a href="/api/anchor">Receipt and evidence JSON ↗</a></div></details>`;
 }catch{node.innerHTML='<p class="small muted">Solana devnet · Evidence verification unknown</p>'}
 finally{clearTimeout(timer)}

})();
