"use strict";
window.Approvals=(()=>{
  let data=null,revision=0,detailRevision=0,reference="",part="detail",detailData=null,detailTask="",signature="",focusReturn=null;
  let query=null,pendingQuery=null,loading="",loadError="",renderedReadOnly=null;
  const call=(path,body={})=>api("/approvals/"+path,body),parts={detail:"案件明細",orders:"醫囑",attachments:"附件索引",pacs:"PACS 索引"},drawer=$("#approvalDetail");
  const results=$("#approvalCases"),batchSize=40;
  const columns=["申請日期／案件","病人／病歷號","醫師／科別","醫囑名稱（OrderName）","審查結果","處理狀態","最近核對","操作"];
  const loadStatus=node("div",undefined,"actions"),loadMessage=node("span",undefined,"caption"),retry=btn("重試載入",loadMore,"quiet");
  loadMessage.setAttribute("role","status");
  loadStatus.append(loadMessage,retry);
  const fallback={ApplyFinishFlag:{F:"上傳完成"},ApplyStatus:{Y:"完成",T:"暫存"},VerifyCode:{0:"審查中",1:"同意備查",2:"不予同意",3:"部分同意",4:"補件",5:"退件",7:"改核"}};
  const resultStyles=new Map([["0","pending"],["1","approved"],["2","denied"],["3","partial"]]);
  function label(key,value){
    const saved=data?.options?.options?.[key]?.find(o=>o.Value===value)?.Text;
    if(saved)return saved;
    if(fallback[key]&&Object.hasOwn(fallback[key],value))return fallback[key][value];
    return value?(/[\u3400-\u9fff]/.test(value)?value:`待辨識（${value}）`):"未提供";
  }
  function reset(){revision++;detailRevision++;data=query=pendingQuery=detailData=focusReturn=null;loading=loadError=reference=detailTask=signature="";if(drawer.open)drawer.close();for(const id of ["approvalText","approvalOrderName","approvalStart","approvalEnd","approvalMrn"])$("#"+id).value="";$("#approvalMode").value="all";$("#approvalDecision").value="";$("#approvalSort").value="date_desc";results.replaceChildren();$("#approvalTasks").replaceChildren();}
  function badge(counts,enabled=true){if(!counts)return;const n=$("#approvalBadge");n.textContent=enabled&&counts.unread?counts.unread+" 新結果":"";n.className=n.textContent?"badge":"";}
  const filters=()=>({mode:$("#approvalMode").value,q:$("#approvalText").value,order_name:$("#approvalOrderName").value,mrn:$("#approvalMrn").value,start:$("#approvalStart").value,end:$("#approvalEnd").value,decision:$("#approvalDecision").value,sort:$("#approvalSort").value});
  const readCases=(filter,offset)=>call("cases",{...filter,summary:1,limit:batchSize,offset,include_list_revision:true});
  const open=()=>refreshCases(pendingQuery||query||filters(),!!pendingQuery||!query);
  const search=()=>refreshCases(filters(),true);

  async function readWindow(filter,count,current,first){
    const rows=[...first.rows];
    while(rows.length<Math.min(count,first.total)){
      const next=await readCases(filter,rows.length);
      if(current!==revision||next.list_revision!==first.list_revision||!next.rows.length)return null;
      rows.push(...next.rows);
    }
    return {...first,rows};
  }

  async function refreshCases(filter,resetScroll){
    const current=++revision,count=resetScroll?batchSize:data.rows.length;
    loading="refresh";
    if(resetScroll){
      pendingQuery=filter;
      loadError="";
    }
    renderLoadStatus();
    let finished=false;
    try{
      const first=await readCases(filter,0);
      if(current!==revision)return false;
      const changed=resetScroll||first.list_revision!==data.list_revision;
      const value=changed?await readWindow(filter,count,current,first):{...first,rows:data.rows};
      if(current!==revision||!value)return false;
      data=value;
      query=filter;
      if(changed||data.rows.length>=data.total)loadError="";
      renderMetadata();
      if(changed||renderedReadOnly!==root.read_only)renderWindow(resetScroll);
      finished=true;
      return true;
    }catch(error){
      if(current===revision)throw error;
      return false;
    }finally{
      endLoad(current,finished);
    }
  }

  async function loadMore(){
    if(loading||drawer.open||$("#approvalsPage").hidden||!data||data.rows.length>=data.total)return;
    const current=++revision,offset=data.rows.length,filter=query;
    loading="more";
    loadError="";
    renderLoadStatus();
    let finished=false;
    try{
      const next=await readCases(filter,offset);
      if(current!==revision)return;
      if(next.list_revision===data.list_revision&&next.rows.length){
        data.rows.push(...next.rows);
        const rows=caseTable([],next.rows).querySelector("tbody");
        results.querySelector("tbody").append(...rows.children);
        renderSummary();
      }else{
        // A sync can reorder cases while scrolling. Rebuild the loaded range from one ordering.
        const first=await readCases(filter,0);
        if(current!==revision)return;
        const value=await readWindow(filter,offset+batchSize,current,first);
        if(current!==revision)return;
        if(!value)throw new Error("案件清單正在更新，請重試。");
        data=value;
        renderMetadata();
        renderWindow(false);
      }
      finished=true;
    }catch(error){
      if(current===revision&&error.name!=="AbortError")loadError=error.message||"載入更多案件失敗。";
    }finally{
      endLoad(current,finished);
    }
  }

  function renderLoadStatus(){
    loadStatus.hidden=loading!=="more"&&!loadError;
    loadMessage.textContent=loadError||(loading==="more"?"正在載入更多案件…":"");
    retry.hidden=!loadError;
  }

  function endLoad(current,finished){
    if(current!==revision)return;
    loading="";
    pendingQuery=null;
    renderLoadStatus();
    if(finished)checkBottom();
  }

  function checkBottom(){
    const scroller=results.querySelector(".table-wrap");
    if(loadError||!scroller?.clientHeight)return;
    if(scroller.scrollHeight-scroller.scrollTop-scroller.clientHeight<=24)void loadMore();
  }

  async function enter(){await call("enter");await open();}
  function taskCard(t){const box=node("div",undefined,"task-row"),desc=node("div"),controls=node("div",undefined,"actions");box.dataset.transient=String(t.status==="completed");desc.append(node("strong",(t.automatic?"自動同步":t.name||"審查同步")+" · "+(labels[t.status]||t.status)),JobProgress.create(t));if(!root.read_only){if(inProgress.has(t.status))controls.append(btn("暫停",async()=>{await api("/tasks/stop",{id:t.id});await open();}));else if(["paused","partial","failed"].includes(t.status))controls.append(btn("續跑",async()=>{await api("/tasks/start",{resume:t.id});await open();}));}box.append(desc,controls);return box;}
  function orderCell(row){if(!row.orders_fetched)return node("span","待取得","caption");if(!row.order_names?.length)return node("span","未提供","caption");const box=node("div",undefined,"approval-order-cell");box.append(...row.order_names.slice(0,2).map(name=>node("div",name)));if(row.order_names.length>2){const more=node("details"),list=node("ul");list.append(...row.order_names.slice(2).map(name=>node("li",name)));more.append(node("summary",`另 ${row.order_names.length-2} 項`),list);box.append(more);}return box;}
  function renderSummary(){
    const c=data.counts;
    const loaded=data.rows.length<data.total?`（已載入 ${data.rows.length} 件）`:"";
    $("#approvalSummary").textContent=`${data.total} 件${loaded} · 醫囑已取得 ${data.orders_fetched}/${data.total} · 未結案 ${c.pending} · 已結案 ${c.closed} · 有更新 ${c.unread}`;
  }

  function renderMetadata(){
    Choices.sync();
    const c=data.counts,m=data.preferences;badge(c,m.enabled!==false);renderSummary();
    const last=data.runs[0],monitoring=m.enabled&&m.automatic;$("#approvalSchedule").textContent=(monitoring?(data.monitor_started?"持續監控中":"首次進入後開始監控")+` · 每 ${m.interval_value||m.hours} ${m.interval_unit==="days"?"天":"小時"}同步`:"自動監控已關閉")+(last?" · 最近 "+time(last.fetched_at||last.started_at)+" · "+(labels[last.status]||last.status):" · 尚未同步")+(monitoring&&data.monitor_started?" · "+(root.read_only?"唯讀檢閱":!work.online?"登入後繼續監控":"下次 "+(m.next_check?time(m.next_check):"即將同步")):"");
    $("#approvalSync").disabled=root.read_only||!work.online||data.tasks.some(t=>["approval_sync","approval_refresh"].includes(t.kind)&&inProgress.has(t.status));$("#approvalSettings").disabled=root.read_only;$("#approvalSeen").disabled=root.read_only||!c.unread;
    const previous=$("#approvalDecision").value;$("#approvalDecision").replaceChildren(new Option("全部結果",""),...Object.keys(fallback.VerifyCode).map(k=>new Option(label("VerifyCode",k),k)));$("#approvalDecision").value=previous;
    $("#approvalTasks").replaceChildren(...data.tasks.filter(JobProgress.visible).map(taskCard));
  }

  function mrnBadge(value,announce=say){
    const mrn=String(value??"").trim();
    return mrn?window.ClinicalUI.mrnBadge(mrn,announce):node("span","病歷號未提供","muted");
  }

  function resultBadge(code,needsAttention){
    const value=String(code??"").trim();
    const text=value?label("VerifyCode",value):"未提供";
    const style=text==="未提供"?"pending":resultStyles.get(value)||"other";
    const badge=node("span",text,`approval-result approval-result--${style}`);
    if(text!=="未提供"&&needsAttention)badge.title="需確認";
    return badge;
  }

  function caseTable(headers,rows){
    const wrapper=table(headers,rows.map(r=>{
      const c=r.case,id=node("span"),patient=node("div",undefined,"approval-patient-cell"),provider=node("div",undefined,"approval-provider");
      const status=node("div",undefined,"approval-result-cell"),controls=node("div",undefined,"actions");
      id.append(node("span",c.application_date||"未註明",c.application_date?"approval-application-date":"muted"),node("span",r.id,"mrn"));
      patient.append(node("strong",window.ClinicalUI.patientName(c.patient_name)||"姓名未提供"),mrnBadge(c.mrn));
      provider.append(node("span",label("VSDrID",c.doctor_card)),node("span",label("InsuSectNo",c.department)));
      status.append(resultBadge(c.verify_code,r.needs_attention));
      if(r.unread)status.append(node("span","更新","badge"));
      const review=btn("檢閱",()=>detail(r.id));
      review.dataset.caseRef=r.id;
      controls.append(review);
      if(r.unread&&!root.read_only)controls.append(btn("已讀",async()=>{await call("tracking/change",{ids:[r.id],action:"seen"});await open();},"quiet"));
      return [id,patient,provider,orderCell(r),status,label("ApplyFinishFlag",c.processing_status),time(r.checked_at),controls];
    }));
    Array.from(wrapper.querySelector("tbody").children).forEach((element,index)=>element.dataset.approvalRow=rows[index].id);
    return wrapper;
  }

  function renderWindow(resetScroll){
    renderedReadOnly=root.read_only;
    if(!data.rows.length){
      results.replaceChildren(empty("沒有符合的本機案件。可調整篩選，或按「立即同步」取得院內完整清單。"));
      return;
    }
    const previous=resetScroll?null:results.querySelector(".table-wrap");
    const focus=document.activeElement;
    const scroller=caseTable(columns,data.rows);
    scroller.tabIndex=0;
    scroller.setAttribute("role","region");
    scroller.setAttribute("aria-label","審查案件清單");
    scroller.addEventListener("scroll",checkBottom,{passive:true});
    const scrollLeft=previous?.scrollLeft||0;
    const position=previous?.scrollTop?scrollPosition(previous):null;
    results.replaceChildren(scroller,loadStatus);
    if(previous){
      scroller.scrollLeft=scrollLeft;
      if(position){
        const row=Array.from(scroller.querySelectorAll("[data-approval-row]")).find(element=>element.dataset.approvalRow===position.id);
        scroller.scrollTop=row?row.getBoundingClientRect().top-scroller.getBoundingClientRect().top-position.offset:position.top;
      }
      if(focus===previous)scroller.focus({preventScroll:true});
      else if(previous.contains(focus)){
        const selector=focus.dataset.caseRef?"[data-case-ref]":focus.classList.contains("patient-mrn-copy")?".patient-mrn-copy":"";
        if(selector){
          const id=focus.closest("[data-approval-row]").dataset.approvalRow;
          const row=Array.from(scroller.querySelectorAll("[data-approval-row]")).find(element=>element.dataset.approvalRow===id);
          (row?.querySelector(selector)||scroller).focus({preventScroll:true});
        }
      }
    }
  }

  function scrollPosition(scroller){
    const top=scroller.getBoundingClientRect().top;
    const headerHeight=scroller.querySelector("thead").offsetHeight;
    const row=Array.from(scroller.querySelectorAll("[data-approval-row]")).find(element=>element.getBoundingClientRect().bottom>top+headerHeight);
    return {id:row?.dataset.approvalRow,offset:row?row.getBoundingClientRect().top-top:0,top:scroller.scrollTop};
  }
  async function sync(){const pending=JobProgress.pending("#approvalTasks","審查案件","正在送出同步任務…");try{await api("/tasks/start",{kind:"approval_sync"});await open();}finally{pending?.remove();}}
  function settings(){const m=data.preferences,form=node("form"),enabled=node("input"),checkLabel=node("label",undefined,"check");enabled.type="checkbox";enabled.checked=m.enabled&&m.automatic;checkLabel.append(enabled,node("span","開啟持續監控"));const frequency=window.MonitorUI.fields(m),save=node("button","保存","primary");save.type="submit";form.append(checkLabel,frequency.element,node("p","每次開啟程式後，首次進入此帳號的審查查詢系統才開始監控；之後離開頁面仍持續同步，需保持程式開啟及帳號登入。","caption"),save,btn("重新載入院內選項",async()=>{await api("/tasks/start",{kind:"approval_options",force:true});$("#dataDialog").close();signature="";}));form.addEventListener("submit",e=>{e.preventDefault();act(async()=>{await call("tracking/preferences",{enabled:enabled.checked,automatic:enabled.checked,...frequency.value()});$("#dataDialog").close();await open();});});$("#dataTitle").textContent="審查監控設定";$("#dataContent").replaceChildren(form);dialog("dataDialog");}
  async function history(){const value=await call("sync-history");$("#dataTitle").textContent="審查同步紀錄";$("#dataContent").replaceChildren(table(["抓取時間","狀態","新增","變更","未變更","醫囑補查","醫囑失敗","說明"],value.runs.map(r=>[time(r.started_at),labels[r.status]||r.status,r.new,r.changed,r.unchanged,r.orders_fetched??"—",r.orders_failed??"—",r.error||r.options_warning||""])));dialog("dataDialog");}
  async function detail(id){const n=++detailRevision;reference=id;part="detail";detailTask="";focusReturn=document.activeElement;$("#approvalDetailTitle").textContent="案件 "+id;$("#approvalDetailMeta").replaceChildren();$("#approvalPartContent").replaceChildren(empty("讀取本機資料…"));if(!drawer.open)drawer.showModal();const value=await call("detail",{apply_seq:id});if(n!==detailRevision||!drawer.open)return;detailData=value;renderPart();}
  function keyValues(values){return table(["欄位","內容"],Object.entries(values||{}).filter(([k])=>k!=="UniqueID").map(([k,v])=>[k,typeof v==="object"?JSON.stringify(v):String(v??"—")]));}
  function renderDetailHeading(c){
    const name=window.ClinicalUI.patientName(c.patient_name)||c.mrn||"姓名未提供";
    $("#approvalDetailTitle").textContent=name+" · 案件 "+reference;
    const feedback=node("span",undefined,"approval-copy-feedback");
    feedback.setAttribute("role","status");
    const status=node("span",` · 處理：${label("ApplyFinishFlag",c.processing_status)} · 送件：${label("ApplyStatus",c.application_status)}`);
    $("#approvalDetailMeta").replaceChildren(mrnBadge(c.mrn,message=>{feedback.textContent=message;}),node("span"," · "),
      resultBadge(c.verify_code,detailData.tracking?.needs_attention),status,feedback);
  }
  function renderPart(){const c=detailData.case;renderDetailHeading(c);$("#approvalObservations").replaceChildren(...(detailData.observations||[]).map(r=>{const entry=node("details"),summary=node("summary",time(r.checked_at)+" · "+label("VerifyCode",r.case.verify_code)+(r.closed_correction?" · 已結案資料更正":""));entry.append(summary);if(r.changes?.length)entry.append(table(["欄位","原值","新值"],r.changes.map(d=>[d.field,String(d.before??"—"),String(d.after??"—")])));else entry.append(keyValues(r.case.fields));return entry;}));const container=$("#approvalPartContent"),saved=detailData.parts?.[part];container.replaceChildren();for(const b of $$("[data-approval-part]"))b.classList.toggle("primary",b.dataset.approvalPart===part);if(part==="detail"){container.append(keyValues(c.fields));if(!saved)container.append(btn("取得案件完整明細",()=>loadPart("detail",true)));}else if(saved){const rows=saved.payload.rows||[],cols=[...new Set(rows.flatMap(r=>Object.keys(r)))];container.append(table(cols,rows.map(r=>cols.map(k=>typeof r[k]==="object"?JSON.stringify(r[k]):r[k]))));if(!rows.length)container.append(empty("院方沒有此類資料。"));}else container.append(empty("尚未取得"+parts[part]+"。"));if(saved)container.prepend(node("p","取得時間 "+time(saved.fetched_at),"caption"));$("#approvalRefreshPart").disabled=root.read_only||!work.online;}
  async function loadPart(value,force=false){if(!detailData)return;part=value;renderPart();if(!force&&detailData.parts?.[part])return;if(root.read_only||!work.online){$("#approvalDetailStatus").textContent="離線檢閱；尚未保存的資料需登入後取得。";return;}const n=++detailRevision,id=reference;JobProgress.pending("#approvalDetailStatus","審查明細","正在送出"+parts[part]+"查詢…");try{const result=await api("/tasks/start",{kind:"approval_case",apply_seq:id,parts:[part],force});if(n===detailRevision&&drawer.open){detailTask=result.task_id;$("#approvalDetailStatus").textContent="正在取得"+parts[part]+"…";}}catch(error){if(n===detailRevision)$("#approvalDetailStatus").replaceChildren();throw error;}}
  async function poll(){const s=JSON.stringify(work.tasks.filter(t=>t.kind.startsWith("approval_")).map(t=>[t.id,t.status,t.revision??t.updated_at]));if(s!==signature&&loading!=="refresh"&&await open())signature=s;if(detailTask&&drawer.open){const id=detailTask,n=detailRevision,t=await api("/tasks/detail?summary=1&id="+id);if(id!==detailTask||n!==detailRevision)return;JobProgress.show("#approvalDetailStatus",t);if(!inProgress.has(t.status)){detailTask="";const result=await call("detail",{apply_seq:reference});if(n!==detailRevision||!drawer.open)return;detailData=result;renderPart();if(t.status!=="completed")$("#approvalDetailStatus").append(node("p",t.message,"error"));}}}
  $("#approvalForm").addEventListener("submit",e=>{e.preventDefault();return act(search);});for(const id of ["approvalMode","approvalDecision","approvalSort"])$("#"+id).addEventListener("change",()=>act(search));
  $("#approvalSync").addEventListener("click",()=>act(sync));$("#approvalSettings").addEventListener("click",settings);$("#approvalHistory").addEventListener("click",()=>act(history));$("#approvalSeen").addEventListener("click",()=>act(async()=>{const rows=(await call("tracking",{mode:"changed"})).rows;for(let n=0;n<rows.length;n+=2000)await call("tracking/change",{ids:rows.slice(n,n+2000).map(r=>r.id),action:"seen"});await open();}));
  $("#approvalCloseDetail").addEventListener("click",()=>drawer.close());drawer.addEventListener("close",()=>{const selectedRef=reference;detailRevision++;reference=detailTask="";detailData=null;$("#approvalDetailMeta").replaceChildren();$("#approvalDetailStatus").replaceChildren();const control=$$("[data-case-ref]").find(b=>b.dataset.caseRef===selectedRef)||focusReturn;focusReturn=null;if(control?.isConnected)control.focus({preventScroll:true});checkBottom();});for(const b of $$("[data-approval-part]"))b.addEventListener("click",()=>act(()=>loadPart(b.dataset.approvalPart)));$("#approvalRefreshPart").addEventListener("click",()=>act(()=>loadPart(part,true)));
  return {open,enter,reset,poll,badge,detail};
})();
