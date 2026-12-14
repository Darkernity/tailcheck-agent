"use strict";
// Independent browser implementation of priority-recheck-v1. All hashed
// inputs are integers, strings, arrays or null. Follow-up is a separate read.
(() => {
 const pin='81e4f6d6262e53de22881a4ab9e1592f674987f6225e949fa293d5b90f022f0d';
 const canonical=v=>v===null||typeof v!=='object'?JSON.stringify(v):Array.isArray(v)?
  '['+v.map(canonical).join(',')+']':'{'+Object.keys(v).sort().map(k=>JSON.stringify(k)+':'+canonical(v[k])).join(',')+'}';
 async function hash(v){
  const raw=await crypto.subtle.digest('SHA-256',new TextEncoder().encode(canonical(v)));
  return Array.from(new Uint8Array(raw),n=>n.toString(16).padStart(2,'0')).join('');
 }
 function reason(e,mode){
  if(e.status==='error')return 'observation_error';
  const d=e.decision;
  if(d?.policy!=='research-only-v1')return 'unknown_policy';
  if(e.status!=='change'||!Array.isArray(e.changed_fields)||!e.changed_fields.length||
    e.changed_fields.some(k=>!['risk_score','decision','verdict','notice_sha256'].includes(k)))return 'unknown_change';
  if(!Number.isInteger(e.risk_score)||e.risk_score<0||e.risk_score>100||
    !['LOWER_RISK','CAUTION','HIGH_RISK','SEVERE_RISK'].includes(e.verdict))return 'score_unavailable';
  if(d.pause!==true||d.allow_research_draft!==false||!['HUMAN_REVIEW','RETRY_REQUIRED'].includes(d.state)||
   !Array.isArray(d.reasons)||!d.reasons.length||!d.reasons.every(s=>typeof s==='string'&&s))return 'no_verified_pause';
  const valid=d.state==='RETRY_REQUIRED'?['source_conflict']:
   ['public_notice','upper_bound_or_verdict','unresolved_checks','holder_time_unknown'];
  if(!d.reasons.every(s=>valid.includes(s)))return 'unknown_reason';
  if(!Number.isSafeInteger(e.window)||!Number.isSafeInteger(e.previous_window)||
   e.previous_window<=0||e.previous_window>=e.window)return 'unknown_window';
  if(mode!=='archive'&&(typeof e.snapshot_sha256!=='string'||!/^[a-f0-9]{64}$/.test(e.snapshot_sha256)))return 'missing_fingerprint';
  return 'paused_change';
 }
 const cmp=(a,b)=>a===b?0:a<b?-1:1;
 async function check(receipts,mode,interval,window){
  if(!receipts.length||new Set(receipts.map(r=>r.event.mint)).size!==receipts.length||
     !Number.isSafeInteger(window)||!Number.isInteger(interval)||interval<30||interval>1440)throw Error();
  const queue=receipts.map(r=>r.event).filter(e=>reason(e,mode)==='paused_change')
   .sort((a,b)=>b.risk_score-a.risk_score||cmp(a.mint,b.mint)).slice(0,3);
  for(const r of receipts){
   const event=r.event,rank=mode==='archive'?null:queue.indexOf(event)+1||null;
   const body={policy:'priority-recheck-v1',mode,event,interval_minutes:interval,cap:3,rank,
    reason:!rank&&mode!=='archive'&&reason(event,mode)==='paused_change'?'window_cap':reason(event,mode),
    action:mode==='archive'?'replay_only':rank?'prioritize_read':'no_priority',
    due_window:rank?window+interval*60:null,trade_authorized:false};
   if(event.window!==window||canonical({...body,sha256:await hash(body)})!==canonical(r))throw Error();
  }
 }
 async function verify(data){
  if(data.policy!=='priority-recheck-v1'||data.cap!==3)throw Error();
  let count=0;
  for(const round of data.rounds){
   await check(round.items.map(i=>i.receipt),round.synthetic?'synthetic':'worker',round.interval_minutes,round.window);
   count+=round.items.length;
  }
  const a=data.archive;
  if(a){
   if(a.source_sha256!==pin||await hash(a.source)!==pin)throw Error();
   const e=a.receipt.event;
   const projected={observed_at:a.source.date_published,snapshot_sha256:null};
   for(const k of ['mint','window','previous_window','status','changed_fields','decision','risk_score','verdict'])
    projected[k]=a.source[k];
   if(canonical(e)!==canonical(projected))throw Error();
   await check([a.receipt],'archive',30,e.window);
  }
  if(!count&&!a)throw Error();
  const replay=a?' BONK replay · Draft paused on a source conflict. Nothing queued.':'';
  return count+' patrol receipts'+(a?' + pinned BONK replay':'')+' match locally.'+replay+' Follow-up and chain state are separate checks.';
 }

 const refresh=$('#board-refresh'),verifyBtn=$('#verify-board'),save=$('#board-download');
 const status=$('#board-status'),state=$('#verify-state'),rows=$('#board-rows'),log=$('#receipt-rows');
 const money=n=>Number.isFinite(n)?'$'+n.toLocaleString('en-US',{maximumSignificantDigits:9}):'Unknown';
 const percent=n=>Number.isFinite(n)?(n>0&&n<.01?n.toPrecision(2):n.toFixed(2))+'%':'Unknown';
 const score=n=>Number.isInteger(n)?n+'/100':'Unknown';
 const short=m=>esc(m.slice(0,5)+'…'+m.slice(-5));
 const when=v=>v?esc(at(v)):'Unknown';
 const see=(m,w)=>`<a href="/?watch=${key(m)}&amp;window=${key(w)}#patrol">Patrol history ↗</a>`;
 let data,sort='spread';
 function draw(){
  if(!data)return;
  const metric=r=>sort==='risk'?r.risk_score:r.market?.spread_pct;
  const val=r=>Number.isFinite(metric(r))?metric(r):-1;
  const ranked=data.rows.slice().sort((a,b)=>val(b)-val(a)||cmp(a.mint,b.mint));
  const max=sort==='risk'?100:Math.max(0,...ranked.map(val))||1;
  rows.innerHTML=ranked.map(r=>{
   const m=r.market,range=percent(m?.spread_pct),risk=score(r.risk_score);
   const bar=val(r)<0?'':`<span aria-hidden="true" class="band"><i style="width:${Math.min(100,val(r)/max*100)}%"></i></span>`;
   return `<details><summary class="board-grid">
   <span>${r.symbol?esc(r.symbol):short(r.mint)}<small>${r.symbol?short(r.mint):esc(readable(r.status))}</small></span>
   <span>${range}<small>Spread</small>${sort==='spread'?bar:''}</span>
   <span class="pool-median">${money(m?.median_usd)}<small>Median</small></span>
   <span class="pool-reserve">${money(m?.total_reserve_usd)}<small>Reserves</small></span>
   <span>${risk}<small>${esc(readable(r.verdict||'Risk unknown'))}</small>${sort==='risk'?bar:''}</span>
   </summary><div class="board-evidence small"><div class="mono">${esc(r.mint)}</div>
   <div>${esc(readable(r.status))} · ${when(r.observed_at)} · ${esc(readable(r.decision?.state||'Decision unknown'))}</div>
   <div>Low ${money(m?.low_usd)} · Median ${money(m?.median_usd)} · High ${money(m?.high_usd)} · Reserves ${money(m?.total_reserve_usd)}</div>
   <div class="muted">${m?esc(m.priced_count)+'/'+esc(m.pool_count)+' prices · '+esc(m.reserve_count)+'/'+esc(m.pool_count)+' reserves · fetched '+when(m.fetched_at):'Pool evidence unknown for this observation.'}</div>
   <div class="flex">${see(r.mint,data.last_run.window)}<a href="${tokenURL(r.mint)}#structure">Check mint ↗</a></div>
   </div></details>`;
  }).join('')||'<p class="empty">No mints in this round. No prices inferred.</p>';
 }
 function receiptView({receipt:r,follow_up:f}){
  const e=r.event,choice=r.rank?'Priority '+r.rank:'No priority';
  const gate=e.decision?.pause===true?'Draft paused':e.decision?.pause===false?'Research only':'Draft status unknown';
  const due=r.due_window?when(new Date(r.due_window*1000).toISOString()):'No task';
  return `<details><summary><span>${r.mode==='synthetic'?'<b class="synthetic">Synthetic</b> · ':''}${short(e.mint)} · ${score(e.risk_score)} · ${when(e.observed_at)}</span>
    <span>${choice} · ${esc(readable(f.state))}</span></summary>
   <div class="board-evidence small"><div class="mono">${esc(e.mint)}</div>
   <div>${esc(readable(e.status))} · ${esc(readable(e.changed_fields?.join(', ')||'No changed fields'))}</div>
   <div>${gate} · ${esc(readable(e.decision?.state||'Unknown'))} · ${esc(readable(e.decision?.reasons?.join(', ')||'Unknown'))}</div>
   <div>${choice} · ${esc(readable(r.reason))} · ${due}${f.position?' · roster position '+esc(f.original_position)+' → '+esc(f.position):''}</div>
   ${f.observed_at?`<div>Next patrol · ${when(f.observed_at)} · ${esc(readable(f.status))} · ${score(f.risk_score)} · ${esc(readable(f.decision?.state||'Unknown'))}</div>`:''}
   <span class="mono muted">Policy SHA-256 · ${esc(r.sha256)}</span>
   <div class="flex">${see(e.mint,e.window)}${f.observed_at?see(e.mint,r.due_window).replace('Patrol history','Recheck record'):''}</div>
   </div></details>`;
 }
 function progress(items){
  const labels=[];
  for(const mode of ['worker','synthetic']){
   const records=items.filter(i=>i.receipt.mode===mode);
   if(!records.length)continue;
   const tasks=records.filter(i=>i.receipt.rank);
   const seen=tasks.filter(i=>i.follow_up.state==='observed').length;
   const waiting=tasks.filter(i=>['queued','pending'].includes(i.follow_up.state)).length;
   const outcomes=tasks.length?`${seen} of ${tasks.length} priority reads observed · ${waiting} waiting · ${tasks.length-seen-waiting} missed or failed`:'No priority reads';
   labels.push((mode==='synthetic'?'Synthetic':'Patrol')+' · '+outcomes+' · '+(records.length-tasks.length)+' declined');
  }
  return labels.join(' / ')||'No follow-up in the displayed windows.';
 }
 function show(d){
  const last=d.last_run;
  const items=d.rounds.flatMap(r=>r.items.slice().sort((a,b)=>(a.receipt.rank??4)-(b.receipt.rank??4)));
  const identified=d.rows.filter(r=>Number.isFinite(r.market?.spread_pct)).length;
  const prefix=last?.synthetic?'Synthetic · ':d.overdue?'Overdue · ':'';
  status.textContent=last?prefix+readable(last.status)+' · '+at(last.finished_at||last.started_at)+
   ' · '+identified+' / '+d.rows.length+' measurable spreads. Select a mint for the range.':'No patrol recorded yet.';
  $('#board-count').textContent=last?prefix+identified+' / '+d.rows.length+' measured':'No patrol yet';
  $('#receipt-count').textContent=items.some(i=>i.receipt.mode==='synthetic')?'Includes synthetic':items.length+' receipts';
  $('#recheck-summary').textContent=progress(items);
  draw();
  // Offer the latest completed follow-up first. Preserve window order within each state.
  items.sort((a,b)=>Number(b.follow_up.state==='observed')-Number(a.follow_up.state==='observed'));
  log.innerHTML=items.length?items.map(receiptView).join('')+
   '<p class="small muted">Up to four receipt rounds from the last 48 patrols. Older observations remain in history.</p>':
   '<p class="empty">No policy receipts in the last 48 patrols. Baselines and unchanged reads create none.</p>';
  const a=d.archive;
  if(a){
   $('#archive-body').innerHTML=`<strong>BONK · ${score(a.source.risk_score)} · ${esc(readable(a.source.decision.state))}</strong>
    <p>Archived ${when(a.source.date_published)} · ${esc(readable(a.source.decision.reasons.join(', ')))}. Draft paused.</p>
    <p>Policy replay only. This alert predates the queue. The devnet account covers the original alert alone.</p>
    <p class="mono">Alert SHA-256 · ${esc(a.source_sha256)}</p><a href="#receipts">Recompute in this browser ↑</a>`;
  }
  state.textContent='Check the rule, priority order and SHA-256 from the recorded inputs.';
  verifyBtn.disabled=!(items.length||a);
  save.disabled=false;
 }
 async function loadBoard(){
  if(refresh.disabled)return;
  data=null;
  refresh.disabled=verifyBtn.disabled=save.disabled=true;
  status.textContent='Reading the latest patrol…';
  state.textContent='Receipts unknown';
  $('#recheck-summary').textContent='Follow-up unknown';
  $('#board-count').textContent='Patrol board';
  $('#receipt-count').textContent='Policy receipts';
  $('#archive-body').textContent='Archived alert unknown';
  rows.replaceChildren();log.replaceChildren();
  const control=new AbortController(), timer=setTimeout(()=>control.abort(),4500);
  try{
   const response=await fetch('/api/board',{cache:'no-store',signal:control.signal});
   if(!response.ok)throw Error();
   const result=await response.json();
   if(result.policy!=='priority-recheck-v1'||result.cap!==3||!Array.isArray(result.rows)||!Array.isArray(result.rounds)||
      result.rounds.some(r=>typeof r.synthetic!=='boolean'||!Array.isArray(r.items)||
       r.items.some(i=>i.receipt.mode!==(r.synthetic?'synthetic':'worker')||i.receipt.trade_authorized!==false||
        !(i.receipt.rank?['queued','pending','observed','failed','expired','skipped']:['none']).includes(i.follow_up.state)))||
      (result.last_run!==null&&(typeof result.last_run.synthetic!=='boolean'||result.rows.length!==result.last_run.total)))throw Error();
   data=result;show(data);
   const hash=globalThis.location?.hash;
   if(['#receipts','#devnet'].includes(hash)&&document.activeElement===$(hash))$(hash).scrollIntoView();
  }catch{
   data=null;rows.replaceChildren();log.replaceChildren();
   $('#archive-body').textContent='Archived alert unknown';
   state.textContent='Receipts unknown';
   $('#recheck-summary').textContent='Follow-up unknown';
   verifyBtn.disabled=save.disabled=true;
   status.textContent='Patrol board unknown. Refresh to retry. Token checks remain available.';
   $('#board-count').textContent=$('#receipt-count').textContent='Unknown';
  }finally{clearTimeout(timer);refresh.disabled=false}
 }
 document.querySelectorAll('[data-sort]').forEach(btn=>btn.onclick=()=>{
  sort=btn.dataset.sort;
  document.querySelectorAll('[data-sort]').forEach(b=>b.setAttribute('aria-pressed',b===btn));
  draw();
 });
 refresh.onclick=loadBoard;
 verifyBtn.onclick=async()=>{
  const current=data;
  if(!current||verifyBtn.disabled)return;
  verifyBtn.disabled=true;state.textContent='Recomputing…';
  try{
   const msg=await verify(current);
   if(current===data)state.textContent=msg;
  }catch{if(current===data)state.textContent=globalThis.crypto?.subtle?
   'Verification failed. Do not rely on this receipt.':'Verification unknown. Use HTTPS or the offline verifier.'}
  finally{if(current===data)verifyBtn.disabled=false}
 };
 save.onclick=()=>{
  if(!data)return;
  const link=document.createElement('a');
  link.href=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
  link.download='tailcheck-board.json';link.click();setTimeout(()=>URL.revokeObjectURL(link.href),3000);
 };
 loadBoard();
})();
