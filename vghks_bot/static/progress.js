"use strict";
window.JobProgress = (() => {
  const tasks=new Map(),recentFinishes=new Map(),activeStatuses=new Set(["queued","running","cancelling"]);
  const scopedAccount=new URLSearchParams(location.search).get("account");
  const embedded=parent!==window&&/^[a-f0-9]{32}$/.test(scopedAccount||"");
  let workspaceVisible=true;
  const visibilityWaiters=new Set();
  function resumeVisible(){
    if(document.hidden||!workspaceVisible)return;
    for(const resolve of visibilityWaiters)resolve();
    visibilityWaiters.clear();
  }
  function ready(){return document.hidden||!workspaceVisible?new Promise(resolve=>visibilityWaiters.add(resolve)):Promise.resolve();}
  async function wait(){await new Promise(resolve=>setTimeout(resolve,2000));await ready();}
  document.addEventListener("visibilitychange",resumeVisible);
  window.addEventListener("message",event=>{
    if(!embedded||event.origin!==location.origin||event.source!==parent||event.data?.account!==scopedAccount||event.data.type!=="bot:workspace-visibility")return;
    workspaceVisible=!!event.data.visible;resumeVisible();
  });
  let owner=scopedAccount||"local",card=null,cardSignature="",minimized=true,expanded=false,serial=0,readOnly=false;
  const dialogStack=[];
  const taskNames={list:"門診清單",review:"病歷檢閱",eye_export:"眼科資料打包",resolve:"病人基本資料",profile:"病人基本資料",history:"歷史資料",analysis:"進階工具",surgery_schedule:"手術排程",approval_sync:"審查同步",approval_case:"審查明細",earnings_capture:"薪資業績",earnings_options:"薪資期別"};
  function publish(run,account=owner){
    if(!run?.id||!account)return;
    prune();
    const key=account+":"+run.id,old=tasks.get(key);
    const terminal=!activeStatuses.has(run.status);
    const previous=old||recentFinishes.get(key);
    const newer=Number.isInteger(run.revision)&&(!Number.isInteger(previous?.revision)||run.revision>previous.revision);
    if(Number.isInteger(run.revision)&&Number.isInteger(previous?.revision)&&run.revision<previous.revision)return;
    if(!terminal&&previous&&!activeStatuses.has(previous.status)&&!newer)return;
    if(terminal&&!run._pending){
      // Keep a small watermark after the card disappears so a late poll cannot revive it.
      recentFinishes.delete(key);
      recentFinishes.set(key,{status:run.status,revision:run.revision??previous?.revision});
      if(recentFinishes.size>128)recentFinishes.delete(recentFinishes.keys().next().value);
    }else if(!terminal)recentFinishes.delete(key);
    let ended=0;
    if(terminal){
      const finish=Date.parse(run.finished_at||"");
      const updated=Date.parse(run.updated_at||"");
      if(Number.isFinite(finish))ended=finish;
      else if(old?.status===run.status)ended=old._ended;
      else if(Number.isFinite(updated))ended=updated;
      else if(old)ended=Date.now();
    }
    const started=Date.parse(run.created_at||"");
    const next={...old,_owner:account,_ended:ended,_clockStart:old?._clockStart??(Number.isFinite(started)?started:Date.now())};
    for(const field of ["id","name","kind","status","source","message","created_at","finished_at","updated_at","revision","read_only","_pending","_claimed"])
      if(field in run)next[field]=run[field];
    if(run.progress)next.progress={done:run.progress.done,total:run.progress.total,failed:run.progress.failed,unit:run.progress.unit,stage:run.progress.stage};
    if(run.counts){next.counts={};for(const field of ["days_done","days_total","days_failed","patients_done","patients_total","errors"])next.counts[field]=run.counts[field];}
    if(!run.progress&&run.counts)delete next.progress;
    if(terminal&&run.message&&next.progress&&!run.progress)next.progress={...next.progress,stage:run.message};
    const retained=live(next);
    if(retained)tasks.set(key,next);else tasks.delete(key);
    if(embedded){
      if(retained||old||(terminal&&(!previous||newer)))parent.postMessage({type:"bot:progress",account,runs:[next]},location.origin);
      return;
    }
    renderCard();
  }
  function watchedRuns(account=owner){
    return [...tasks.values()].filter(run=>run._owner===account&&run.source==="run"
      &&activeStatuses.has(run.status)&&/^[a-f0-9]{32}$/.test(run.id)).map(run=>run.id);
  }
  function pendingRun(name,stage,account=owner){
    const run={id:"pending-"+(++serial)+"-"+Date.now(),name,status:"queued",created_at:new Date().toISOString(),_pending:true,progress:{done:0,total:null,unit:"項",stage}};
    publish(run,account);return run;
  }
  function context(account,readonly=false){owner=account;readOnly=readonly;minimized=true;expanded=false;window.UtilityDock?.context(account);renderCard();}
  function live(run){return activeStatuses.has(run.status)||Date.now()-(run._ended||0)<(run.status==="completed"?5000:15000);}
  function prune(){for(const [key,run] of tasks)if(!live(run))tasks.delete(key);}
  function element(tag,text,cls){const node=document.createElement(tag);if(text!==undefined)node.textContent=text;if(cls)node.className=cls;return node;}
  function control(label,callback){const button=element("button",label);button.type="button";button.addEventListener("click",callback);return button;}
  function mountCard(){
    if(embedded||!document.body)return;
    if(!card){card=element("aside",undefined,"floating-job-progress");card.id="floatingJobProgress";card.hidden=true;card.setAttribute("aria-label","資料抓取進度");}
    if(window.UtilityDock){window.UtilityDock.attach("progress",card,10);return;}
    let dialog=dialogStack.filter(item=>item.open&&item.isConnected).at(-1)||[...document.querySelectorAll("dialog[open]")].at(-1);
    if(!dialog)for(const frame of document.querySelectorAll("#moduleFrame,#cataractFrame")){
      if(frame.hidden||!frame.getClientRects().length||frame.dataset.account!==owner)continue;
      try{dialog=[...frame.contentDocument.querySelectorAll("dialog[open]")].at(-1);}catch(_){}
      if(dialog)break;
    }
    const host=dialog||document.body;if(card.parentElement!==host)host.append(card);
    const heading=dialog?.querySelector(".dialog-heading,.file-compare-heading,.scan-browser-head,.drawer-header,h2")||document.querySelector(".topbar");
    const box=heading?.getBoundingClientRect();
    card.style.top=Math.max(8,box&&box.height&&box.bottom<140?box.bottom+5:8)+"px";
  }
  function renderCard(){
    prune();if(embedded)return;
    const rows=[...tasks.values()].filter(run=>run._owner===owner&&live(run)).sort((a,b)=>Number(activeStatuses.has(b.status))-Number(activeStatuses.has(a.status)));
    const signature=JSON.stringify([owner,minimized,expanded,readOnly,rows.map(run=>[run.id,run.name,run.kind,run.status,run._pending,run.read_only,run.progress,run.counts,run.message])]);
    if(card&&cardSignature===signature){window.UtilityDock?.sync();return;}
    mountCard();if(!card)return;cardSignature=signature;
    card.hidden=!rows.length;if(!rows.length){for(const clock of card.querySelectorAll(".clinical-loading-elapsed"))clock.dispose?.();card.replaceChildren();window.UtilityDock?.sync();return;}
    const focused=card.ownerDocument.activeElement;
    const focus=card.contains(focused)?focused.dataset.action:null;
    for(const clock of card.querySelectorAll(".clinical-loading-elapsed"))clock.dispose?.();
    card.replaceChildren();card.classList.toggle("minimized",minimized);
    const head=element("div",undefined,"floating-job-head");
    const title=control((rows[0].name||taskNames[rows[0].kind]||"資料抓取")+(rows.length>1?` · ${rows.length} 項`:""),()=>{minimized=!minimized;expanded=!minimized;renderCard();});
    title.dataset.action="expand";title.setAttribute("aria-expanded",String(!minimized));
    head.append(title);
    if(activeStatuses.has(rows[0].status)){
      const icon=element("span",undefined,"clinical-loading-icon");icon.setAttribute("aria-hidden","true");head.append(icon);
      if(window.ClinicalUI?.elapsed)head.append(window.ClinicalUI.elapsed({startedAt:rows[0]._clockStart}));
    }else head.append(element("small",({completed:"完成",partial:"部分完成",failed:"失敗",paused:"已暫停"})[rows[0].status]||rows[0].status));
    const toggle=control(minimized?"＋":"−",()=>{minimized=!minimized;expanded=!minimized;renderCard();});toggle.dataset.action="minimize";toggle.setAttribute("aria-label",minimized?"展開抓取進度":"縮小抓取進度");head.append(toggle);card.append(head);
    if(!minimized)for(const run of (expanded?rows:rows.slice(0,1))){
      const row=element("div",undefined,"floating-job-row");row.dataset.taskId=run.id;
      if(expanded)row.append(element("strong",run.name||taskNames[run.kind]||"資料抓取"));
      row.append(create(run));
      const status=element("small",({queued:"排隊中",running:"執行中",cancelling:"暫停中",completed:"完成",partial:"部分完成",failed:"失敗",paused:"待續跑",interrupted:"待續跑",cancelled:"已暫停"})[run.status]||run.status);
      const actions=element("div",undefined,"floating-job-actions");actions.append(status);
      const action=(label,type)=>{const button=control(label,()=>window.dispatchEvent(new CustomEvent("jobprogressaction",{detail:{action:type,run}})));button.dataset.action=type+run.id;actions.append(button);};
      if(!run._pending&&!readOnly&&!run.read_only){if(activeStatuses.has(run.status))action("暫停","stop");else if(run.status!=="completed"&&run.kind!=="list")action("續跑","resume");}
      if(!run._pending)action("爬蟲紀錄","debug");row.append(actions);card.append(row);
    }
    if(focus)[...card.querySelectorAll("button")].find(button=>button.dataset.action===focus)?.focus({preventScroll:true});
    window.UtilityDock?.sync();
  }
  function remaining(run) {const end=Date.parse(run.finished_at||"");return Number.isFinite(end)?Math.max(0,5000-(Date.now()-end)):0;}
  const visible=run=>run.status!=="completed"||remaining(run)>0;
  function value(run) {
    if(run.progress)return run.progress;
    const c=run.counts||{},days=run.kind==="list"||run.stage==="registrations";
    return {done:days?(c.days_done||0):(c.patients_done||0),total:days?c.days_total:c.patients_total,failed:c.errors||c.days_failed||0,unit:days?"天":"位病人",stage:run.message||""};
  }
  function create(run) {
    const p=value(run),box=document.createElement("div");box.className="job-progress";box.dataset.status=run.status||"";
    if(!visible(run)){box.hidden=true;return box;}
    const bar=document.createElement("progress"),line=document.createElement("div"),stage=document.createElement("small"),text=document.createElement("span");bar.setAttribute("aria-label",(run.name||"資料抓取")+"進度");line.className="job-progress-line";
    if(p.total!=null){bar.max=Math.max(1,p.total);bar.value=p.total?Math.min(p.done,p.total):(run.status==="completed"?1:0);}
    else if(!["queued","running","cancelling"].includes(run.status)){bar.max=1;bar.value=0;}
    text.textContent=(p.total==null?`已處理 ${p.done||0} ${p.unit||"項"} · 確認總量中`:`${p.done} / ${p.total} ${p.unit||"項"}`)+(p.failed?` · ${p.failed} 項未完成`:"");
    stage.textContent=p.stage||run.name||"資料抓取";stage.title=stage.textContent;line.append(stage,text);box.append(line,bar);
    if(run.status==="completed")setTimeout(()=>{const card=box.closest('[data-transient="true"]');if(card)card.hidden=true;else box.remove();},remaining(run));
    return box;
  }
  function show(target,run){publish(run);if(typeof target==="string")target=document.querySelector(target);if(target)target.replaceChildren();}
  function pending(target,name,stage="正在送出查詢…"){
    if(typeof target==="string")target=document.querySelector(target);
    const account=owner,run=pendingRun(name,stage),box=create(run);
    if(target)target.replaceChildren();
    box.remove=()=>{const key=account+":"+run.id;if(tasks.get(key)?.status==="queued")removePending(run.id,account);renderCard();};
    return box;
  }
  // Observe only local task APIs. Pending state appears before network dispatch;
  // task snapshots reuse the application's existing polling and account gates.
  const originalFetch=window.fetch.bind(window);
  window.fetch=async(input,options)=>{
    const url=new URL(typeof input==="string"?input:input.url,location.href);
    const match=url.pathname.match(/^\/api\/accounts\/([a-f0-9]{32})(\/.*)$/);
    const account=match?.[1]||scopedAccount||"local",path=match?.[2]||url.pathname.replace(/^\/api/,"");
    const local=url.origin===location.origin&&url.pathname.startsWith("/api/");
    const watchedAtDispatch=new Map();
    if(local&&path==="/status"){
      for(const id of (url.searchParams.get("run")||"").split(",").slice(0,20)){
        const key=account+":"+id,run=tasks.get(key);
        if(run?.source==="run"&&activeStatuses.has(run.status))watchedAtDispatch.set(key,run);
      }
    }
    let placeholder=null,kind="",name="";
    if(local&&["/tasks/start","/analysis/start","/start","/lists/browse","/fetch"].includes(path)){
      let values={};try{values=JSON.parse(options?.body||"{}");}catch(_){}
      kind=values.kind||(path==="/analysis/start"?"analysis":path==="/lists/browse"||path==="/start"?"list":"review");name=taskNames[kind]||"資料抓取";
      const old=[...tasks.values()].reverse().find(run=>run._owner===account&&run._pending&&run.status==="queued"&&!run._claimed);
      placeholder=old||pendingRun(name,"正在送出查詢…",account);placeholder._claimed=true;const stored=tasks.get(account+":"+placeholder.id);if(stored)stored._claimed=true;
    }
    try{
      const response=await originalFetch(input,options);
      if(local&&(placeholder||["/history","/workbench","/status","/analysis/cohorts"].includes(path)||path==="/tasks/detail")){
        const data=await response.clone().json();
        if(placeholder){
          if(response.ok){
            removePending(placeholder.id,account);
            const ids=data.run_ids||[data.task_id||data.id].filter(Boolean);
            for(const id of ids){
              if(tasks.has(account+":"+id))continue;
              publish({id,kind,name,status:"queued",created_at:placeholder.created_at,source:path==="/tasks/start"?"bot":"run",progress:{done:0,total:null,unit:"項",stage:"任務已送出"}},account);
            }
          }else publish({...placeholder,status:"failed",finished_at:new Date().toISOString(),progress:{done:0,total:null,stage:data.error||"操作未完成"}},account);
        }
        if(response.ok){
          for(const run of data.runs||[])if(run.kind!=="bot")publish({...run,source:"run"},account);
          for(const run of data.tasks||[])publish({...run,source:"bot"},account);
          if(path==="/tasks/detail")publish({...data,source:"bot"},account);
          if(path==="/status"&&data.missing_run_ids?.length){
            for(const id of data.missing_run_ids){
              const key=account+":"+id;
              if(watchedAtDispatch.has(key)&&tasks.get(key)===watchedAtDispatch.get(key))tasks.delete(key);
            }
            renderCard();
          }
        }
      }
      return response;
    }catch(error){if(placeholder)publish({...placeholder,status:"failed",finished_at:new Date().toISOString(),progress:{done:0,total:null,stage:error.message||"連線未完成"}},account);throw error;}
  };
  function removePending(id,account=owner){tasks.delete(account+":"+id);if(embedded)parent.postMessage({type:"bot:progress-remove",account,id},location.origin);renderCard();}
  function receive(event,frames,account,readOnly=false){
    if(event.origin!==location.origin||!frames.some(frame=>frame?.contentWindow===event.source)||event.data?.account!==account)return;
    if(event.data.type==="bot:progress")for(const run of event.data.runs||[])publish({...run,read_only:readOnly},account);
    if(event.data.type==="bot:progress-remove")removePending(event.data.id,account);
    if(event.data.type==="bot:progress-dialog"){window.UtilityDock?.sync();renderCard();}
  }
  document.addEventListener("DOMContentLoaded",()=>{
    mountCard();
    const observer=new MutationObserver(records=>{
      for(const {target} of records)if(target.tagName==="DIALOG"){
        const index=dialogStack.indexOf(target);if(index>=0)dialogStack.splice(index,1);if(target.open)dialogStack.push(target);
      }
      if(embedded)parent.postMessage({type:"bot:progress-dialog",account:owner},location.origin);else mountCard();
    });
    observer.observe(document.body,{attributes:true,subtree:true,attributeFilter:["open"]});setInterval(renderCard,1000);
    window.addEventListener("resize",mountCard);
  });
  return {create,show,visible,pending,context,publish,receive,prune,ready,wait,watchedRuns,size:()=>tasks.size};
})();
