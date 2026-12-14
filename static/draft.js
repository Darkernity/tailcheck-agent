"use strict";
(() => {
 const form=$('#draft-form'),mint=$('#draft-mint'),amount=$('#draft-amount'),wallet=$('#draft-wallet');
 const state=$('#draft-state'),result=$('#draft-result'),cancel=$('#draft-cancel'),go=$('#draft-go');
 const previous=$('#draft-previous');
 const usdc='EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v';
 const atomic=s=>typeof s==='string'&&/^[1-9][0-9]{0,19}$/.test(s)&&BigInt(s)<2n**64n;
 let pending;
 function clear(message=''){
  pending?.abort();pending=null;
  result.replaceChildren();state.textContent=message;
  previous.hidden=!previous.dataset.mint||previous.dataset.mint!==mint.value.trim();
  go.disabled=false;cancel.hidden=true;
 }
 form.oninput=()=>clear();
 cancel.onclick=()=>{clear('Stopped waiting. No signing or broadcast.');go.focus()};
 document.addEventListener('click',e=>{
  const link=e.target.closest('[data-draft]');
  if(!link||form.hidden)return;
  e.preventDefault();
  if(mint.value!==link.dataset.draft)amount.value='';
  mint.value=link.dataset.draft;
  clear();
  jump('#draft');amount.focus({preventScroll:true});
 });
 function prefill(){
  const args=new URLSearchParams(location.hash.slice(7));
  history.replaceState(null,'',location.pathname+location.search+'#draft');
  jump('#draft');
  if(args.size===2&&validMint(args.get('mint'))&&atomic(args.get('amount_atomic'))){
   mint.value=args.get('mint');amount.value=args.get('amount_atomic');
   state.textContent='Prefilled amount from a link. Check the mint and current balance before submitting.';
   wallet.focus({preventScroll:true});
  }else state.textContent='Invalid draft link. Enter a full mint and exact atomic amount.';
 }
 function show(d,body){
  if(d.mint!==body.mint||d.cached!==false||d.demo||d.replay||d.synthetic)throw Error('Unverified response.');
  if(d.status==='paused'&&d.decision?.pause===true){
   state.textContent='Draft paused · No Jupiter order or simulation.';
   result.innerHTML=`<b>${esc(readable(d.verdict))} · ${d.risk_score==null?'Score withheld':esc(d.risk_score)+'/100'}</b>
    <p class="gold">${esc(explain(d.decision))}</p>${decisionTrail(d)}`;
   return;
  }
  if(d.decision?.pause!==false||d.decision.state!=='RESEARCH_READY'||d.decision.allow_research_draft!==true)
   throw Error('Fresh decision unavailable.');
  if(d.status==='unknown'&&!d.transaction){state.textContent='Draft unknown · '+(d.reason||'Order unavailable.');return}
  const q=d.quote,s=d.simulation;
  if(q?.inputMint!==body.mint||q.outputMint!==usdc||q.inAmount!==body.amount_atomic||!atomic(q.outAmount)||
     typeof d.transaction!=='string'||!d.transaction.trim()||s?.sigVerify!==false)throw Error('Unverified order.');
  const ok=d.status==='simulated'&&s.status==='ok'&&s.err===null;
  const failed=d.status==='simulation_failed'&&s.status==='failed'&&s.err!=null;
  const digits=q.outAmount.padStart(7,'0');
  state.textContent='Fresh evidence · '+at(d.as_of)+' · '+d.decision.state;
  result.innerHTML=`<h3 class="${ok?'green':failed?'down':'gold'}">${ok?'Simulation passed':failed?'Simulation failed':'Simulation unknown'}</h3>
   <p>${esc(q.inAmount)} atoms → ${digits.slice(0,-6)}.${digits.slice(-6)} USDC · Jupiter indication</p>
   <p class="small muted">Router ${esc(q.router)} · ${esc(q.route_steps)} route steps · Fee ${esc(q.feeBps)} bps</p>
   <p class="small">Solana mainnet · sigVerify=false · slot ${esc(s.slot)} · ${esc(s.unitsConsumed)} compute units</p>
   ${ok?'':`<p class="gold">${esc(failed?JSON.stringify(s.err):s.reason||'No confirmed simulation.')} Do not sign.</p>`}
   <details><summary>Simulation log tail</summary><pre class="mono">${esc(s.logs?.join('\n')||'No logs available.')}</pre></details>
   ${ok?`<p>Unsigned draft only. The blockhash expires. Verify every instruction and amount in your own wallet tool before signing. Simulation cannot guarantee execution. TailCheck never signs or broadcasts.</p>
   <div class="tools"><button class="ghost" id="copy-draft">Copy unsigned base64</button>
   <a class="ghost" download="unsigned-order.json" href="data:application/json;charset=utf-8,${key(JSON.stringify({transaction:d.transaction,requestId:d.requestId,quote:q}))}">Download unsigned JSON</a></div>`:''}`;
  if(ok)$('#copy-draft').onclick=()=>copyText(d.transaction,'Unsigned draft copied');
 }
 form.onsubmit=async e=>{
  e.preventDefault();
  if(pending)return;
  clear();
  if(form.hidden||mint.value.trim()==='1'.repeat(32)){
   state.textContent='Synthetic demo · Drafts are always blocked.';return;
  }
  const body={mint:mint.value.trim(),amount_atomic:amount.value,wallet:wallet.value.trim()};
  if(!validMint(body.mint)||!validMint(body.wallet)||!atomic(body.amount_atomic)){
   state.textContent='Enter a full mint, public wallet and a positive whole number of atoms.';return;
  }
  const controller=pending=new AbortController();
  previous.hidden=true;
  const timer=setTimeout(()=>controller.abort(),30000);
  go.disabled=true;cancel.hidden=false;
  state.textContent='Checking fresh evidence. Only eligible drafts proceed to simulation…';
  try{
   const response=await fetch('/api/draft',{method:'POST',headers:{'Content-Type':'application/json'},
    cache:'no-store',signal:controller.signal,body:JSON.stringify(body)});
   const data=await response.json();
   if(controller!==pending||controller.signal.aborted)return;
   if(!response.ok){state.textContent='Draft unknown · '+(data.error||'Fresh check unavailable.');return}
   show(data,body);
   if(result.innerHTML)result.focus({preventScroll:true});
  }catch{
   if(controller===pending){result.replaceChildren();state.textContent='Draft unknown · No confirmed response. Check inputs and try again later.'}
  }finally{
   clearTimeout(timer);
   if(controller===pending){
    if(controller.signal.aborted)state.textContent='Draft unknown · Request timed out.';
    go.disabled=false;cancel.hidden=true;pending=null;
   }
  }
 };
 form.hidden=offline;
 if(!offline){
  state.textContent='';
  if(!p.get('q')&&!p.get('wallet')&&location.hash.startsWith('#draft?'))prefill();
 }
})();
