"use strict";
(() => {
 const form=$('#watch-form'), input=$('#watch-mint'), list=$('#watch-list'), historyPanel=$('#history');
 const body=$('.history-body'), heartbeat=$('#heartbeat'), state=$('#history-state'), message=$('#watch-message');
 const timeline=$('#timeline'), compare=$('#compare'), more=$('#older'), remove=$('#remove-watch');
 const statuses={baseline:'Baseline',change:'Changed',no_change:'No change',error:'Error'};
 const fields={risk_score:'score',verdict:'verdict',notice_sha256:'notice',decision:'decision'};
 const clocks=sourceNames;
 const synthetic=r=>r.synthetic?'<span class="synthetic">Synthetic</span> ':'';
 const badge=r=>`<b class="event-${esc(r.status)}">${esc(statuses[r.status])}</b>`;
 const fmt=t=>esc(at(t));
 const watchURL='/api/watchlist';
 const query=m=>'/api/changes?mint='+key(m);
 let model,selected='',rows=[],cursor,epoch=0,working=false,removing;
 let left=1,right=0;

 async function request(path,init={},timeout=10000){
  const control=new AbortController(), timer=setTimeout(()=>control.abort(),timeout);
  try{
   const response=await fetch(path,{...init,cache:'no-store',signal:control.signal});
   const result=await response.json();
   if(!response.ok)throw new Error(result.error||'Request failed.');
   return result;
  }catch(e){
   if(e.name==='AbortError'||e instanceof TypeError||e instanceof SyntaxError)
    throw new Error('No confirmed response. Refresh records to check the server.');
   throw e;
  }finally{clearTimeout(timer)}
 }

 function controls(busy){
  working=busy;
  enroll.disabled=busy||!model?.writable;
  $('#watch-refresh').disabled=busy;
  $('#watch-add').disabled=busy||!model?.writable;
  input.disabled=busy||!model?.writable;
  $('#watch-example').disabled=input.disabled;
  list.querySelectorAll('button').forEach(b=>b.disabled=busy);
 }

 function notice(text,error=false){
  message.className=error?'small down':'small green';
  message.textContent=text;
 }

 function renderList(){
  const {items,limit,writable,last_run:run,interval_minutes:minutes,server_time}=model;
  const late=run&&!run.synthetic&&Date.parse(server_time)-Date.parse(run.started_at)>(minutes+5)*60000;
  const clock=$('#patrol-time');
  const recorded=run&&typeof run.synthetic==='boolean'&&typeof run.status==='string'&&
   Number.isFinite(Date.parse(run.started_at))&&Number.isFinite(Date.parse(server_time))&&
   (run.finished_at===null||Number.isFinite(Date.parse(run.finished_at)));
  clock.className=recorded&&!late&&!run.synthetic&&run.status==='ok'&&run.finished_at?'green':'gold';
  clock.textContent=recorded?(run.synthetic?'Synthetic patrol':(late?'Patrol overdue':'Patrol')+' · '+readable(run.status))+
   ' · '+at(run.finished_at||run.started_at)+(run.finished_at?'':' start'):run===null?'No patrol recorded':'Patrol · unknown';
  $('#patrol-roster').textContent=Array.isArray(items)&&Number.isSafeInteger(limit)&&limit>0?
   items.length+' / '+limit+' mints':'Watchlist · unknown';
  heartbeat.classList.toggle('late',!!(late||['partial','error'].includes(run?.status)));
  const summary=run?`${synthetic(run)}<b class="${['partial','error'].includes(run.status)?'down':''}">Last patrol · ${esc(readable(run.status))}</b>
   <span>Started ${fmt(run.started_at)}${run.finished_at?' · finished '+fmt(run.finished_at):' · no completion recorded'}</span>
   <span>${run.total} scheduled${Object.entries(run.counts).map(([k,n])=>' · '+esc(n)+' '+esc(readable(k))).join('')}</span>
   ${late?'<strong class="gold">No recent patrol. Check the timer.</strong>':''}`:
   '<b>No patrol recorded yet.</b> The server needs a scheduled worker. Refreshing this view never starts a check.';
  heartbeat.innerHTML=`<div>${icon('clock')}${summary}${run?.synthetic?'<b>Offline walkthrough · no live checks</b>':''}</div><span class="over">${minutes} min windows</span>`;
  $('#watch-count').textContent=items.length+' / '+limit+' slots'+(writable?'':' · list is read-only');
  $('#wallet-cap').textContent=writable?Math.max(0,limit-items.length)+' open / '+limit+' slots · '+minutes+' min patrol windows':'Public list is read-only.';
  form.hidden=!writable;
  enroll.hidden=!writable;
  $('#wallet-import-caption').hidden=!writable;
  $('#watch-example').hidden=!writable;
  list.innerHTML=items.length?items.map(({mint,latest},i)=>`
   <div class="watched"><button class="pick" data-pick="${i}" aria-pressed="${mint===selected}">
    <span class="mono">${esc(mint)}</span>
    <span class="small muted">${latest?synthetic(latest)+badge(latest)+' · '+fmt(latest.observed_at):'No observations yet'}</span>
   </button>${writable?`<button class="text" aria-label="Remove ${esc(mint)}" data-remove="${i}">Remove</button>`:''}</div>`).join(''):
   '<p class="empty">The watchlist is empty. Only full mint addresses can be watched.</p>';
 }

 function details(r){
  if(r.status==='error')return `<b class="down">No report</b><p>${esc(r.error)}</p><p class="muted">Draft paused. No earlier score was reused.</p>`;
  const ready=r.decision.allow_research_draft===true&&r.decision.pause===false;
  return `<div class="result-score">${r.risk_score===null?'Withheld':esc(r.risk_score)+'/100'}</div>
   <div>${esc(readable(r.verdict))}</div>
   <p class="muted">${r.score_interval?'Interval '+esc(r.score_interval.join('–')):'No interval'}</p>
   <div class="why"><b class="seal ${ready?'ready':'paused'}">${ready?'READY':'PAUSED'}</b> <span class="small muted">Research draft</span>
    <p>${esc(explain(r.decision))}</p><p class="mono muted">${esc(r.decision.state)}</p></div>
   <p class="small ${r.solana_rpc?.conflicts?.length?'gold':'muted'}">Solana · ${esc(rpcLabel(r.solana_rpc))}</p>
   <p>${!r.notice_known?'Notice unknown':r.notice_sha256?'Public notice present':'No notice returned'}</p>
   ${r.gaps.length?`<div class="watch-gaps"><b>Evidence gaps</b>${listHTML(r.gaps)}</div>`:'<p>No gaps reported.</p>'}`;
 }

 const listHTML=values=>`<ul>${values.map(x=>`<li>${esc(x)}</li>`).join('')}</ul>`;

 function evidence(r,side){
  if(r.status==='error')return '';
  return `<details><summary>${side} · Times &amp; fingerprints</summary>
    <p>Report · ${fmt(r.as_of)} · ${r.cached?'Cached':'Bypassed verdict cache'}</p>
    ${freshness(r)}
    ${r.source_clocks?'<p class="small muted">Clock changes refer to the previous successful patrol.</p>':''}
    <p>Rules · ${esc(r.rules_version)}</p>
    <p>Snapshot SHA-256</p><div class="mono muted">${esc(r.snapshot_sha256)}</div>
    <p>Notice SHA-256</p><div class="mono muted">${esc(r.notice_known?r.notice_sha256||'No notice returned':'Unknown')}</div>
   </details>
   <details><summary>${side} · RPC comparison · ${esc(rpcLabel(r.solana_rpc))}</summary>${rpcPanel(r.solana_rpc)}</details>`;
 }

 function column(index,side){
  const r=rows[index];
  return `<article class="reading">
   <label>${side}<select aria-label="${side} observation" data-side="${side}" ${rows.length<2?'disabled':''}>
   ${rows.map((x,i)=>`<option value="${i}" ${index===i?'selected':''}>${fmt(x.observed_at)} · ${esc(statuses[x.status])}</option>`).join('')}
   </select></label>
   <div>${synthetic(r)}${badge(r)}</div><div class="small muted">${fmt(r.observed_at)}</div>
   ${details(r)}</article>`;
 }

 function difference(a,b){
  if(!a)return 'One record so far. A second observation enables comparison.';
  if(a.status==='error'||b.status==='error')return 'Comparison unavailable. A patrol failed or was skipped.';
  if(a.synthetic!==b.synthetic||a.rules_version!==b.rules_version)return 'These observations have different origins or rules.';
  const notices=a.notice_known&&b.notice_known;
  const changed=Object.keys(fields).filter(k=>(k!=='notice_sha256'||notices)&&JSON.stringify(a[k])!==JSON.stringify(b[k])).map(k=>fields[k]);
  const newer=Object.keys(clocks).filter(k=>{
   const t=Date.parse(a.source_updates[k]),u=Date.parse(b.source_updates[k]);
   return t<=Date.parse(a.as_of)&&u<=Date.parse(b.as_of)&&u>t;
  });
  return (changed.length?'Changed · '+changed.join(', ')+'.':notices?'Same score, verdict, notice and decision.':'Same score, verdict and decision.')+
   (notices?'':' Notice comparison unknown.')+
   (newer.length?' Later source times · '+newer.map(k=>clocks[k]).join(', ')+'.':' No source time confirmed newer.');
 }

 function renderComparison(){
  const a=rows[left],b=rows[right];
  compare.innerHTML=`<p class="compare-note" role="status">${esc(difference(a,b))}</p>
   <div class="readings">${a?column(left,'Earlier'):''}${column(right,'Latest selected')}</div>
   ${a?evidence(a,'Earlier'):''}${evidence(b,'Latest selected')}`;
  timeline.querySelectorAll('button').forEach((btn,i)=>btn.setAttribute('aria-pressed',i===right));
 }

 function renderRows(){
  timeline.innerHTML=rows.map((r,i)=>`
   <button class="point" data-index="${i}">
   <span>${synthetic(r)}${badge(r)}</span>
   <span class="mono">${fmt(r.observed_at)}</span>
   ${r.solana_rpc?.conflicts?.length?'<span class="small gold">RPC mismatch</span>':''}
   <span class="small muted">${r.status==='error'?'No report':r.refused?'Score withheld':esc(r.risk_score)+'/100 · '+esc(readable(r.verdict))}</span>
   ${r.changed_fields.length?`<span class="small">Changed · ${esc(r.changed_fields.map(k=>fields[k]).join(', '))}</span>`:''}
   </button>`).join('');
  more.hidden=cursor==null;
  renderComparison();
 }

 function pick(index){
  right=index;
  const prior=rows.findIndex(r=>r.window===rows[index].previous_window);
  left=prior>=0?prior:index+1;
  if(left>=rows.length&&rows.length>1){left=index;right=index-1}
 }

 async function readHistory(mint,append=false,target=null){
  const version=++epoch;
  selected=mint;
  historyPanel.hidden=!mint;
  if(!mint)return;
  if(!append){
   rows=[];
   body.hidden=true;
   $('#history-mint').textContent=mint;
   $('#timeline-title').textContent=model.items.some(i=>i.mint===mint)?'Patrol history':'History · outside the current list';
   $('#history-link').href=query(mint);
   list.querySelectorAll('[data-pick]').forEach(el=>el.setAttribute('aria-pressed',model.items[el.dataset.pick].mint===mint));
  }
  more.disabled=true;
  state.textContent='Reading observations…';
  try{
   const data=await request(query(mint)+(append?'&before='+cursor:target?'&before='+(target+1):''));
   if(version!==epoch)return;
   if(data.mint!==mint||!Array.isArray(data.observations))throw new Error('The history did not match this mint.');
   rows=rows.concat(data.observations);
   cursor=data.next_before;
   if(!rows.length){
    state.textContent='No observations for this mint. Adding it does not run a patrol.';
    return;
   }
   if(!append)pick(0);
   state.textContent='Newest first. Each change is measured against the previous successful report. Select any two records to compare.';
   if(target&&rows[0]?.window!==target)state.textContent='Requested window unavailable. Showing earlier history.';
   renderRows();
   body.hidden=false;
   if(target)historyPanel.scrollIntoView();
  }catch(e){
   if(version===epoch)state.textContent='History unavailable. '+e.message;
  }finally{if(version===epoch)more.disabled=false}
 }

 async function refresh(prefer='',success='',target=null){
  controls(true);
  ++epoch;
  heartbeat.textContent='Reading the latest patrol…';
  notice('');
  try{
   model=await request(watchURL);
   renderList();
   const mint=prefer&&validMint(prefer)?prefer:model.items[0]?.mint;
   readHistory(mint||'',false,target);
   notice(success);
  }catch(e){
   $('#patrol-time').className='gold';
   $('#patrol-time').textContent='Patrol · unknown';
   $('#patrol-roster').textContent='Watchlist · unknown';
   model=null;$('#wallet-cap').textContent='Capacity unavailable. Refresh patrol records.';list.replaceChildren();historyPanel.hidden=true;
   $('#watch-count').textContent='';
   heartbeat.textContent='Watchlist unavailable. Refresh records to try again.';
   notice((success?'Write acknowledged. List could not be verified. ':'')+e.message,true);
  }finally{controls(false)}
 }

 async function edit(mint,item=null){
  if(working||!model?.writable)return;
  controls(true);
  notice(item?'Removing mint…':'Adding mint…');
  try{
   const response=item?await request(watchURL+'?mint='+key(mint)+'&added_at='+key(item.added_at),{method:'DELETE'}):
    await request(watchURL,{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({mint})});
   if(response.mint!==mint)throw new Error('Unexpected response. Refresh to verify the list.');
   if(!item)input.value='';
   await refresh(item?(selected===mint?'':selected):mint,item?(response.removed?'Removed from the shared list.':'Already removed.'):
    (response.added?'Added to the shared list.':'Already on the shared list.'));
   if(model&&model.items.some(i=>i.mint===mint)===!!item)notice('Membership changed again. Review the latest list.',true);
   if(model)input.focus({preventScroll:true});
  }catch(e){controls(false);notice(e.message,true);input.focus({preventScroll:true})}
 }

 form.onsubmit=e=>{
  e.preventDefault();
  const mint=input.value.trim();
  if(!validMint(mint)){notice('Use a full base58 Solana mint. Tickers cannot be watched.',true);input.focus();return}
  edit(mint);
 };
 $('#watch-refresh').onclick=()=>refresh(selected);
 $('#watch-example').onclick=()=>{input.value=bonk;input.focus()};
 document.addEventListener('click',e=>{
  const report=e.target.closest('#watch-report');
  if(!report)return;
  const mint=report.dataset.mint;
  input.value=mint;
  if(model)readHistory(mint);
  jump('#patrol');
  if(model?.writable)input.focus({preventScroll:true});
 });
 list.onclick=e=>{
  const button=e.target.closest('button');
  if(!button||working)return;
  if(button.hasAttribute('data-remove')){
   removing=model.items[button.dataset.remove];
   $('#remove-mint').textContent=removing.mint;
   remove.returnValue='cancel';
   remove.showModal();
  }else{
   readHistory(model.items[button.dataset.pick].mint);
   $('#timeline-title').focus({preventScroll:true});
   historyPanel.scrollIntoView({block:'nearest'});
  }
 };
 remove.onclose=()=>{if(remove.returnValue==='remove')edit(removing.mint,removing)};
 more.onclick=()=>readHistory(selected,true);
 timeline.onclick=e=>{
  const btn=e.target.closest('[data-index]');
  if(!btn)return;
  pick(Number(btn.dataset.index));renderComparison();
  if(matchMedia('(max-width: 760px)').matches)compare.scrollIntoView();
 };
 compare.onchange=e=>{
  const select=e.target.closest('[data-side]');
  if(!select)return;
  const side=select.dataset.side, index=Number(select.value);
  if(side==='Earlier'){if(index===right)right=left;left=index}
  else{if(index===left)left=right;right=index}
  if(left<right)[left,right]=[right,left];
  renderComparison();
  compare.querySelector('[data-side="'+(left===index?'Earlier':'Latest selected')+'"]').focus({preventScroll:true});
 };
 const enroll=$('#wallet-enroll'),wallet=$('#wallet-address'),result=$('#enrollment');
 wallet.addEventListener('input',()=>{result.replaceChildren()});
 enroll.onclick=async()=>{
  if(working||!model?.writable)return;
  if(busy){result.textContent='Finish or cancel the current check before importing.';return}
  const address=wallet.value.trim();
  if(!validMint(address)){result.textContent='Enter a full Solana wallet address above.';wallet.focus();return}
  controls(true);
  result.textContent='Reading balances and adding eligible mints to the public list…';
  try{
   const data=await request(watchURL+'/wallet',{method:'POST',headers:{'Content-Type':'application/json'},
    body:JSON.stringify({address})},25000);
   const {added,already_watched:existing,truncated}=data;
   const group=(title,mints)=>mints.length?`<details><summary>${title} · ${mints.length}</summary>
    <div>${mints.map(m=>`<div class="mono">${esc(m)}</div>`).join('')}</div></details>`:'';
   if(wallet.value.trim()===address)result.innerHTML=`
    <div class="row"><b>${added.length} added · ${existing.length} already watched ·
    <span class="${truncated.length?'gold':''}">${truncated.length} truncated</span> · ${esc(data.limit)} slots total</b>
    <a href="#patrol">View patrol ↓</a></div>
    <p class="muted">${esc(data.scanned)} rows scanned · ${esc(data.excluded_rows)} excluded · ${esc(data.duplicates)} duplicates ·
    ${esc(data.unscanned_count??'Unknown')} rows unscanned. ${data.cached?'Cached balances':'Balances'} · ${fmt(data.as_of)}</p>
    <p>One-time import. New members wait for the next scheduled worker (${esc(data.interval_minutes)} min windows).</p>
    ${group('Added',added)}${group('Already watched',existing)}${group('Outside capacity',truncated)}`;
   await refresh(added[0]||existing[0]);
  }catch(e){
   controls(false);
   if(wallet.value.trim()===address)result.textContent=e.message;
  }
 };
 let alertCursor,reading=false;
 const alertRows=$('#alert-rows'),alertState=$('#alert-status'),earlier=$('#alert-more'),reload=$('#alert-refresh');
 async function readAlerts(append=false){
  if(reading)return;
  reading=reload.disabled=earlier.disabled=true;
  alertState.textContent='Reading recorded changes and errors…';
  try{
   const data=await request('/api/alerts?limit=10'+(append?'&before='+key(alertCursor):''));
   if(!Array.isArray(data.items))throw Error('Feed data unavailable.');
   const html=data.items.map(row=>`<div class="alert-row">
    <b class="${row.status==='error'?'down':'gold'}">${row.status==='error'?'Error':'Changed'}</b>
    <a href="/?watch=${key(row.mint)}&amp;window=${key(row.window)}#patrol">${esc(row.summary)} ↗
    <span class="mono muted">${esc(row.mint)}</span></a>
    <span class="muted small">${fmt(row.date_published)}</span></div>`).join('');
   if(!append){
    alertRows.replaceChildren();
    $('#patrol-alerts').textContent=Number.isSafeInteger(data.total)&&data.total>=data.items.length?
     data.total+(data.total===1?' alert':' alerts'):'Alerts · unknown';
   }
   alertRows.insertAdjacentHTML('beforeend',html);
   alertCursor=data.next_before;
   earlier.hidden=!alertCursor;
   alertState.textContent=alertRows.children.length?'Newest first · '+alertRows.children.length+' alerts shown.':'No recorded alerts. Baselines, unchanged results and examples stay in patrol history.';
  }catch(e){$('#patrol-alerts').textContent='Alerts · unknown';alertState.textContent='Inbox unavailable. '+e.message+(alertRows.children.length?' Earlier results retained.':'')}
  finally{reading=reload.disabled=earlier.disabled=false}
 }
 reload.onclick=()=>readAlerts();
 earlier.onclick=()=>readAlerts(true);
 readAlerts();
 const target=Number(p.get('window'));
 refresh(p.get('watch'),'',p.get('watch')&&Number.isSafeInteger(target)&&target>0?target:null);
})();
