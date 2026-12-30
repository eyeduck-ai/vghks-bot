"use strict";

window.ReviewHistoryUI=(()=>{
 const titles={numeric:"歷年數值類報告",orders:"歷年醫囑清單",visits:"歷次就診紀錄",
  case_numeric:"該次數值類報告",case_orders:"該次醫囑清單",order_report:"醫囑報告內容",visit_soap:"歷史 SOAP"};
 let context=null,stack=[],taskId="",sequence=0,signature="",renderSignature="",polling=null,loadingStarted=0,orderQuery="",orderSort="name",orderDirection="ascending",orderCategory="all",orderPage=0,visitPage=0,frame=null,orderView=null,reportView=null;
 const panel=()=>$("#dataContent"),modal=()=>$("#dataDialog"),back=()=>$("#dataDialogBack");
 const scans=new Set(["scans","case_scans"]);
 const orderLists=new Set(["orders","case_orders"]);
 const PACS_BATCH_LIMIT=20;
 const orderSelections=new Map();
 const openScans=next=>window.ScanBrowser.open({...next,account,archive:true,
  patient_name:window.ClinicalUI?.patientName?.(reviewPatientIdentity(next.mrn,next.review_task_id).name)??reviewPatientIdentity(next.mrn,next.review_task_id).name,
  request:api,allowFetch:()=>!!work?.online&&!root.read_only});
 const same=(a,b)=>a&&b&&a.review_task_id===b.review_task_id&&a.cohort_id===b.cohort_id&&a.mrn===b.mrn&&a.resource===b.resource&&a.reference===b.reference;
 function clearView(){orderView?.dispose();reportView?.gallery.dispose();frame?.navigation.remove();frame=orderView=reportView=null;}
 function reset(){clearView();back().hidden=true;modal().classList.remove("report-view-dialog");modal().classList.remove("order-list-dialog");context=null;stack=[];orderSelections.clear();taskId="";signature=renderSignature="";loadingStarted=0;sequence++;}
 function active(){return modal().open&&modal().dataset.view==="history"&&context;}
 function assetUrl(asset){return window.LocalSession.resourceURL("/api/accounts/"+encodeURIComponent(account)+"/analysis/asset?id="+encodeURIComponent(asset.digest));}
 function action(label,callback){const button=btn(label,callback,"quiet");button.classList.add("history-action");return button;}
 function showError(error){
  const content=panel();content.querySelector(".clinical-loading")?.remove();
  const message=error.message||"報告讀取失敗，請稍後再試。",previous=content.querySelector(".history-load-error");
  if(previous)previous.textContent=message;else content.append(node("p",message,"error history-load-error"));
 }
 async function load(next,{push=false,force=false}={}){
  if(push&&context)stack.push(context);
  const retaining=same(context,next)&&frame;
  if(!same(context,next)){clearView();orderQuery="";orderSort="name";orderDirection="ascending";orderCategory=next.resource==="orders"?"ophthalmic":"all";orderPage=visitPage=0;}
  context=next;taskId="";signature=renderSignature="";loadingStarted=Date.now();const request=++sequence;
  extensionTask="";
  window.FileCompare?.context(account,next.mrn,window.ClinicalUI?.patientName?.(reviewPatientIdentity(next.mrn,next.review_task_id).name)??reviewPatientIdentity(next.mrn,next.review_task_id).name);
  dialog("dataDialog");modal().dataset.view="history";$("#dataTitle").textContent=titles[next.resource];
  modal().classList.toggle("report-view-dialog",next.resource==="order_report");window.UtilityDock?.sync();
  modal().classList.toggle("order-list-dialog",orderLists.has(next.resource));
  back().hidden=!stack.length||next.resource!=="order_report"&&!orderLists.has(next.resource);
  setPatientDialogContext("dataDialog",next.mrn,"",next.review_task_id);
  if(!retaining)panel().replaceChildren(ClinicalUI.loading("正在讀取已存報告…",{startedAt:loadingStarted}));
  try{
   const result=await api("/reviews/history/read",next);
   if(request!==sequence||!active())return;
   const fetching=(force||!result.complete)&&work?.online&&!root.read_only;
   render(result,{loading:fetching});
   if(fetching){
    const status=node("div");
    panel().prepend(status);
    JobProgress.pending(status,titles[next.resource],"正在送出歷史資料查詢…");
    let started;
    try{started=await api("/tasks/start",{kind:"history",...next,force});}
    finally{status.remove();}
    if(request!==sequence||!active())return;
    taskId=started.task_id;await poll();
   }
  }catch(error){
   if(request===sequence&&active())showError(error);
   throw error;
  }
 }
 function open(resource,mrn,reference=""){stack=[];const next={review_task_id:currentReview,mrn,resource,reference};if(!same(context,next))orderSelections.clear();return scans.has(resource)?openScans(next):load(next);}
 function openCurrent(resource,mrn,records){
  const available=(records||[]).filter(record=>record.id);
  if(!available.length){say("本次檢閱沒有可查詢的門診 SOAP。",true);return;}
  if(available.length===1)return open(resource,mrn,available[0].id);
  reset();dialog("dataDialog");modal().dataset.view="history";$("#dataTitle").textContent="選擇該次門診";
  setPatientDialogContext("dataDialog",mrn);
  const content=panel();content.replaceChildren(node("p","本次檢閱含多筆門診 SOAP，請選擇要查詢的就診。","caption"));
  const choices=node("div",undefined,"history-current-choices");
  for(const record of available){
   const label=[record.date,record.section||record.section_code,record.case_no].filter(Boolean).join(" · ");
   choices.append(action(label,()=>{if(scans.has(resource))modal().close();return open(resource,mrn,record.id);}));
  }
  content.append(choices);
 }
 function openTask(task){stack=[];const next={...(task.review_task_id?{review_task_id:task.review_task_id}:{cohort_id:task.cohort_id}),mrn:task.mrn,
  resource:task.resource==="scan_asset"?"scans":task.resource,reference:task.resource==="scan_asset"?"":task.reference||""};
  if(!same(context,next))orderSelections.clear();
  return scans.has(next.resource)?openScans(next):load(next);}
 function jump(resource,reference=""){const next={...context,resource,reference};return scans.has(resource)?openScans(next):load(next,{push:true});}
 function goBack(){const previous=stack.pop();if(previous)return load(previous);}
 function navigation(content,result){
  const controls=node("div",undefined,"history-controls dialog-toolbar"),isReport=context.resource==="order_report",isOrders=orderLists.has(context.resource);
  if(stack.length&&!isReport&&!isOrders)controls.append(action("← 返回清單",goBack));
  if(isReport){
   const order=result.data?.order||{},summary=[order.date,order.name,order.case_no].filter(Boolean).join(" · "),meta=node("span",summary,"history-report-meta");meta.title=summary;controls.append(meta);
  }
  const status=node("span",result.updated_at?(isOrders?"已存 ":"已存資料 · ")+time(result.updated_at):"尚無已存資料","caption");
  if(isReport){status.classList.add("history-report-state");status.title=status.textContent;}
  controls.append(status);
  if(isOrders&&context.resource==="orders"&&result.coverage?.orders_start){const range=node("span","索引自 "+result.coverage.orders_start,"caption history-index-range");range.title="更早的醫囑可由歷次就診補查";controls.append(range);}
  if(work?.online&&!root.read_only){const update=action("更新資料",()=>load(context,{force:true}));if(isReport||isOrders){setIcon(update,"refresh","更新資料");update.classList.add("history-report-refresh","dialog-header-control");}controls.append(update);}
  if(!result.complete&&work?.online&&!root.read_only)controls.append(action("重試未完成",()=>load(context)));
  if(isReport&&!root.read_only){const scope={...context},sourceAccount=account;controls.append(ClinicalUI.pacsControl({
   scope:{...scope,account:sourceAccount},enabled:!!work?.online,
   current:()=>active()&&account===sourceAccount&&same(context,scope)&&!!work?.online&&!root.read_only,
   request:values=>api("/reviews/pacs/open",values)}));}
  content.append(controls);
 }
 function coverage(content,result){
  const value=result.coverage||{};
  if(context.resource==="numeric")content.append(node("p","歷年數值索引約自 "+value.numeric_start+" 起。已保存的單次眼科門診數值也會顯示在下方。","caption"));
 }
 function render(result,{loading=false}={}){
  if(!active())return;
  const next=JSON.stringify([result.updated_at,result.data_revision,result.complete,result.issues,result.data,loading,!!root.read_only,!!work?.online]);
  if(next===renderSignature)return;
  renderSignature=next;
  panel().querySelector(".history-load-error")?.remove();
  const headerNavigation=context.resource==="order_report"||orderLists.has(context.resource);
  if(!frame){const content=panel();content.replaceChildren();const area=node("div",undefined,"history-frame");frame={navigation:node("div",undefined,"history-navigation"),coverage:node("div"),issues:node("p",undefined,"error history-index-issues"),body:node("div",undefined,"history-report-content"),waiting:node("div")};area.append(frame.coverage,frame.issues,frame.body,frame.waiting);if(!headerNavigation)area.prepend(frame.navigation);content.append(area);}
  if(headerNavigation&&frame.navigation.parentElement!==$("#dataDialogActions"))$("#dataDialogActions").append(frame.navigation);
  frame.navigation.replaceChildren();navigation(frame.navigation,result);frame.coverage.replaceChildren();coverage(frame.coverage,result);
  frame.issues.textContent=result.issues?.length?`已顯示可確認的資料；另有 ${result.issues.length} 項未能確認，可按「重試未完成」重試。`:"";frame.issues.hidden=!result.issues?.length;
  const content=frame.body;
  const data=result.data;
  if(data===null){
   if(!reportView){content.replaceChildren();if(!loading)content.append(empty(result.complete?"沒有可顯示的資料。":root.eye_offline?"離線包未收錄此項資料。":root.read_only?"沒有已存資料；此資料庫為唯讀。":work?.online?"尚未取得資料，可按「重試未完成」重試。":"沒有已存資料；重新連線後可查詢。"));}
   waiting(loading);return;
  }
  if(context.resource==="numeric"||context.resource==="case_numeric"){
   content.replaceChildren();
   const reports=data.case_reports||[];
   if(data.tables?.length||!reports.length)appendNumericTables(content,data.tables||[]);
   if(context.resource==="numeric"){
    if(reports.length){
     const group=node("section");group.append(node("h3","眼科門診補查"));
     for(const report of reports){
      const visit=node("details");visit.append(node("summary",[report.date,report.section].filter(Boolean).join(" · ")));
      visit.open=reports.length===1;appendNumericTables(visit,report.tables);group.append(visit);
     }
     content.append(group);
    }
    content.append(action("從歷次就診選擇單次數值報告",()=>jump("visits")));
   }
  }else if(context.resource==="orders"||context.resource==="case_orders"){
   if(!orderView||orderView.readOnly!==!!root.read_only){orderView?.dispose();content.replaceChildren();orderView=renderOrders(content);}
   orderView.update(data);
  }else if(context.resource==="visits"){content.replaceChildren();renderVisits(content,data);}
  else if(context.resource==="visit_soap"){
   content.replaceChildren();
   content.append(node("p",[data.date,data.section,data.case_no].filter(Boolean).join(" · "),"caption"),SOAPView.create(data));
  }else renderOrderReport(content,data);
  waiting(loading);
 }
 function waiting(loading){
  if(!loading){frame.waiting.replaceChildren();return;}
  if(!frame.waiting.querySelector(".clinical-loading")){const value=ClinicalUI.loading("正在取得其他資料，已存結果可先檢閱…",{startedAt:loadingStarted});value.classList.add("is-compact");frame.waiting.append(value);}
 }
 function renderOrders(content){
  let rows=[],exportRequest=null;
  const scope={...context},sourceAccount=account,selectionKey=JSON.stringify([sourceAccount,scope.review_task_id,scope.cohort_id,scope.mrn,scope.resource,scope.reference]);
  const selected=orderSelections.get(selectionKey)||new Set(),checks=new Map();
  orderSelections.set(selectionKey,selected);
  let pacsSelection=selected.size?JSON.stringify([...selected]):"";
  const pacsCurrent=()=>active()&&account===sourceAccount&&same(context,scope)&&!!work?.online&&!root.read_only;
  const canOpenPacs=()=>selected.size>0&&selected.size<=PACS_BATCH_LIMIT&&!!work?.online&&!root.read_only&&!exportRequest;
  const controls=node("div",undefined,"history-order-toolbar"),categories=node("div",undefined,"history-order-classification"),search=node("input"),results=node("div",undefined,"history-orders-scroll"),pager=node("div"),footer=node("div",undefined,"history-orders-footer");
  const archive=node("div",undefined,"review-archive-toolbar history-order-bulk"),count=node("span",undefined,"caption"),status=node("span",undefined,"caption review-archive-status");
  const download=node("button","下載附件","history-action history-order-download primary"),clear=node("button","清除選取","history-action quiet");
  const pacs=root.read_only?null:ClinicalUI.pacsControl({scope:{...scope,account:sourceAccount},compact:true,batch:true,enabled:canOpenPacs(),
   current:pacsCurrent,request:values=>api("/reviews/pacs/open",{...values,order_keys:[...selected]})});
  const selectPage=node("input"),selectHeader=node("th",undefined,"history-order-select");
  selectPage.type="checkbox";selectPage.setAttribute("aria-label","全選本頁醫囑");
  selectHeader.setAttribute("scope","col");selectHeader.append(selectPage);
  download.type=clear.type="button";status.setAttribute("role","status");count.setAttribute("aria-live","polite");
  archive.append(download);
  if(pacs)archive.append(pacs);
  archive.append(clear,count,status);
  search.type="search";search.placeholder="搜尋醫囑名稱或日期";search.setAttribute("aria-label","搜尋醫囑名稱或日期");search.value=orderQuery;
  results.setAttribute("role","region");results.setAttribute("aria-label","醫囑清單");results.tabIndex=0;
  const grid=node("table",undefined,"history-order-table"),head=node("thead"),heading=node("tr"),body=node("tbody"),sortHeaders=new Map(),emptyState=empty("沒有符合的醫囑。");
  grid.append(node("caption","醫囑清單","sr-only"));heading.append(selectHeader);head.append(heading);grid.append(head,body);results.append(grid,emptyState);
  for(const [key,label] of [["name","醫囑名稱"],["order_date","開單時間"],["execution_date","執行時間"],["case_no","就診案例"],["actions","檢閱"]]){
   const cell=node("th");cell.setAttribute("scope","col");
   if(key==="name"||key==="order_date"||key==="execution_date"){
    const choose=action(label,()=>{orderDirection=orderSort===key?(orderDirection==="ascending"?"descending":"ascending"):key==="name"?"ascending":"descending";orderSort=key;orderPage=0;draw(true);}),indicator=node("span");indicator.setAttribute("aria-hidden","true");choose.append(indicator);choose.classList.add("history-sort");cell.append(choose);sortHeaders.set(key,{cell,choose,indicator});
   }else cell.textContent=label;
   heading.append(cell);
  }
  function announce(text,error=false){status.textContent=text;status.classList.toggle("error",error);}
  function syncSelection(){
   let picked=0;
   for(const [id,checkbox] of checks){checkbox.checked=selected.has(id);checkbox.disabled=!!exportRequest;if(checkbox.checked)picked++;}
   selectPage.checked=!!checks.size&&picked===checks.size;
   selectPage.indeterminate=picked>0&&picked<checks.size;
   selectPage.disabled=!checks.size||!!exportRequest;
   download.disabled=clear.disabled=!selected.size||!!exportRequest;
   if(exportRequest)download.setAttribute("aria-busy","true");else download.removeAttribute("aria-busy");
   const limitHint=pacs&&work?.online&&!root.read_only&&selected.size>PACS_BATCH_LIMIT?`（PACS 每次最多 ${PACS_BATCH_LIMIT} 筆）`:"";
   count.textContent=`已選 ${selected.size} 筆${limitHint}`;
   const nextPacsSelection=JSON.stringify([...selected]);
   pacs?.refresh?.({enabled:canOpenPacs(),reset:nextPacsSelection!==pacsSelection});
   pacsSelection=nextPacsSelection;
  }
  function setSelected(ids,checked){
   if(exportRequest)return;
   if(checked&&selected.size+ids.filter(id=>!selected.has(id)).length>window.ReviewArchive.limit){
    announce(`一次最多可選取 ${window.ReviewArchive.limit} 筆。`,true);
   }else{
    for(const id of ids)if(checked)selected.add(id);else selected.delete(id);
    announce("");
   }
   syncSelection();
  }
  selectPage.addEventListener("change",()=>setSelected([...checks.keys()],selectPage.checked));
  clear.addEventListener("click",()=>setSelected([...selected],false));
  download.addEventListener("click",async()=>{
   if(!selected.size||exportRequest)return;
   const request=exportRequest=new AbortController(),ids=[...selected];
   const current=()=>!request.signal.aborted&&active()&&account===sourceAccount&&same(context,scope)&&orderView===view;
   syncSelection();
   try{
    for(const [index,id] of ids.entries()){
     if(!current())return;
     if(!work?.online||root.read_only)break;
     announce(`正在準備醫囑 ${index+1}／${ids.length}…`);
     const values={...scope,resource:"order_report",reference:id};
     try{
      const result=await api("/reviews/history/read",values,{signal:request.signal});
      if(current()&&!result.complete)await window.ScanBrowser.runResource(api,values,current,job=>JobProgress.publish(job));
     }catch(_){
      // The ZIP manifest reports unavailable originals while other selections can finish.
     }
    }
    if(!current())return;
    announce("正在打包原檔…");
    const result=await window.ReviewArchive.download({request:api,scope,ids,current,signal:request.signal});
    if(result&&current())announce(result.missing?`已下載 ${result.files} 個原檔。${result.missing} 筆有缺漏，請查看 ZIP 內的缺漏清單。`:`已下載 ${result.files} 個原檔。`,!!result.missing);
   }catch(error){if(current()&&error.name!=="AbortError")announce(error.message||"未能下載原檔 ZIP。",true);}
   finally{exportRequest=null;if(current())syncSelection();}
  });
  function compareValue(a,b,direction=1){
   const left=String(a||""),right=String(b||"");
   if(!left||!right){if(left!==right)return left?-1:1;}
   return left.localeCompare(right,"zh-Hant",{numeric:true,sensitivity:"base"})*direction;
  }
  function compare(a,b){
   return compareValue(a[orderSort],b[orderSort],orderDirection==="ascending"?1:-1)||compareValue(a.order_date,b.order_date,-1)||compareValue(a.name,b.name)||String(a.id).localeCompare(String(b.id));
  }
  function draw(resetScroll=false){
   categories.replaceChildren();
   for(const [key,label] of [["all","全部"],["ophthalmic","眼科檢查"],["other","其他"]]){const count=rows.filter(row=>key==="all"||!!row.ophthalmic===(key==="ophthalmic")).length,choose=action(`${label}（${count}）`,()=>{orderCategory=key;orderPage=0;draw(true);});choose.setAttribute("aria-pressed",String(orderCategory===key));categories.append(choose);}
   const visible=rows.filter(row=>(orderCategory==="all"||!!row.ophthalmic===(orderCategory==="ophthalmic"))&&(!orderQuery||[row.name,row.date,row.order_date,row.execution_date].filter(Boolean).join(" ").toLocaleLowerCase().includes(orderQuery.toLocaleLowerCase()))).sort(compare);
   orderPage=Math.max(0,Math.min(orderPage,Math.ceil(visible.length/40)-1));
   const pageRows=visible.slice(orderPage*40,orderPage*40+40);body.replaceChildren();checks.clear();
   for(const row of pageRows){
    const line=node("tr"),actions=node("div",undefined,"history-order-actions");
    const inspect=action("查看內容",()=>jump("order_report",row.id));inspect.classList.add("attachment-control");actions.append(inspect);
    if(!root.read_only)actions.append(ClinicalUI.pacsControl({scope:{...scope,resource:"order_report",reference:row.id,account:sourceAccount},buttonText:"本地 PACS",compact:true,enabled:!!work?.online,
     current:pacsCurrent,
     request:values=>api("/reviews/pacs/open",values)}));
    const select=node("td",undefined,"history-order-select"),checkbox=node("input");
    checkbox.type="checkbox";checkbox.setAttribute("aria-label",["選取",row.name||"未命名醫囑",row.order_date,row.case_no].filter(Boolean).join(" "));
    checkbox.addEventListener("change",()=>setSelected([row.id],checkbox.checked));checks.set(row.id,checkbox);select.append(checkbox);line.append(select);
    for(const [index,value] of [row.name||"未命名醫囑",row.order_date||"—",row.execution_date||"—",row.case_no||"—",actions].entries()){
     const cell=node("td");if(index===4)cell.append(value);else{cell.textContent=value;if(index===1||index===2)cell.className="history-order-time";}line.append(cell);
    }
    body.append(line);
   }
   syncSelection();
   grid.hidden=!pageRows.length;emptyState.hidden=!!pageRows.length;
   for(const [key,{cell,choose,indicator}] of sortHeaders){const selected=key===orderSort;if(selected)cell.setAttribute("aria-sort",orderDirection);else cell.removeAttribute("aria-sort");indicator.textContent=selected?(orderDirection==="ascending"?" ↑":" ↓"):" ↕";choose.title=selected?(orderDirection==="ascending"?"由小到大；按一下反向排序":"由大到小；按一下反向排序")+(key==="name"?"；同名檢查依開單時間由新到舊":""):"依"+({name:"醫囑名稱",order_date:"開單時間",execution_date:"執行時間"}[key])+"排序";}
   paginate(pager,orderPage,visible.length,index=>{orderPage=index;draw(true);modal().scrollTop=0;panel().scrollTop=0;});
   pager.hidden=visible.length<=40;
   if(resetScroll)results.scrollTop=0;
  }
  search.addEventListener("input",()=>{orderQuery=search.value;orderPage=0;draw(true);});
  controls.append(search,categories);footer.append(pager);
  content.append(controls,archive,results,footer);
  const view={readOnly:!!root.read_only,update(next){
   if(root.eye_offline&&!rows.length&&orderCategory==="ophthalmic"&&next.length&&!next.some(row=>row.ophthalmic))orderCategory="other";
   rows=next;const currentIds=new Set(rows.map(row=>row.id));
   for(const id of selected)if(!currentIds.has(id))selected.delete(id);
   draw();
  },dispose(){exportRequest?.abort();}};
  return view;
 }
 function renderVisits(content,rows){
  const results=node("div"),pager=node("div");
  function draw(){
   results.replaceChildren(table(["日期","類型／科別","案例號","醫師","檢閱"],rows.slice(visitPage*40,visitPage*40+40).map(row=>{
    const actions=node("div",undefined,"history-visit-actions");
    if(row.soap_available)actions.append(action("SOAP",()=>jump("visit_soap",row.id)));
    if(row.numeric_available??row.soap_available)actions.append(action("數值",()=>jump("case_numeric",row.id)));
    if(row.orders_available??row.soap_available)actions.append(action("醫囑",()=>jump("case_orders",row.id)));
    if(row.scans_available??row.soap_available)actions.append(action("掃描",()=>jump("case_scans",row.id)));
    if(!actions.childElementCount)actions.append(node("span",root.eye_offline?"僅就診資料":"此處無法開啟 SOAP","caption"));
    return [row.date||"日期未提供",[row.case_type==="O"?"門診":["A","I"].includes(row.case_type)?"住院":row.case_type==="E"?"急診":row.case_type||"未分類",row.section].filter(Boolean).join(" · "),row.case_no||"—",row.doctor||"—",actions];
   })));
   if(!rows.length)results.replaceChildren(empty("沒有可顯示的就診紀錄。"));
   paginate(pager,visitPage,rows.length,index=>{visitPage=index;draw();modal().scrollTop=0;panel().scrollTop=0;});
  }
  const hint=root.eye_offline?"只顯示已收錄的門診資料。住院相關 PDF 可在「歷年掃描病歷」查看。":"門診可按需查看該次 SOAP、數值與醫囑";
  content.append(node("p",rows.length+" 筆歷次就診 · "+hint,"caption"),results,pager);draw();
 }
 function renderOrderReport(content,data){
  const order=data.order||{};
  if(!reportView){
   content.replaceChildren();
   const notes=node("div",undefined,"history-report-notes"),texts=node("details",undefined,"history-report-texts"),textBody=node("div"),details=node("details",undefined,"history-report-details"),detailBody=node("div"),issues=node("p",undefined,"error"),blank=empty("此醫囑沒有可顯示的報告內容。");
   texts.append(node("summary","文字報告"),textBody);texts.open=false;
   details.append(node("summary","醫囑明細"),detailBody);details.open=false;notes.append(texts,details);
   const gallery=window.ReportGallery.create({urlFor:assetUrl,identity:{account,mrn:context.mrn}});
   reportView={notes,texts,textBody,details,detailBody,issues,blank,gallery,textSignature:"",detailSignature:""};content.append(notes,gallery.element,issues,blank);
  }
  const hasAttachments=!!(data.assets?.length||data.attachment_items?.length);
  const destination=hasAttachments?reportView.gallery.sidebar:content;
  if(reportView.notes.parentElement!==destination)destination.prepend(reportView.notes);
  reportView.notes.hidden=!data.texts?.length&&!data.details?.length;
  reportView.texts.hidden=!data.texts?.length;
  const textSignature=JSON.stringify([order,data.texts,data.details]);
  if(textSignature!==reportView.textSignature){
   reportView.textSignature=textSignature;const text=reportView.textBody;text.replaceChildren();
   if(data.texts?.length)text.append(ClinicalUI.textDownload(data,[order.date,order.name||"醫囑報告"].filter(Boolean).join(" ")));
   for(const report of data.texts||[]){if(report.text)text.append(node("pre",report.text,"history-report-text"));if(Object.keys(report.fields||{}).length)text.append(table(["欄位","內容"],Object.entries(report.fields).map(([key,value])=>[key,String(value??"")])));}
  }
  const detailSignature=JSON.stringify([data.details||[],!!data.texts?.length]);reportView.details.hidden=!data.details?.length;
  if(detailSignature!==reportView.detailSignature){reportView.detailSignature=detailSignature;reportView.detailBody.replaceChildren();if(data.details?.length&&!data.texts?.length)reportView.detailBody.append(ClinicalUI.textDownload(data,[order.date,order.name||"醫囑報告"].filter(Boolean).join(" ")));for(const detail of data.details||[])if(Object.keys(detail.fields||{}).length)reportView.detailBody.append(table(["欄位","內容"],Object.entries(detail.fields).map(([key,value])=>[key,String(value??"")])));}
  reportView.issues.textContent=(data.issues||[]).map(issue=>issue.branch+"："+issue.message).join("；");reportView.issues.hidden=!data.issues?.length;
  reportView.blank.hidden=hasAttachments||!reportView.notes.hidden;
  reportView.gallery.update(data);
 }
 function poll(){
  if(polling?.sequence===sequence)return polling.promise;
  const current=sequence,promise=pollOnce();polling={sequence:current,promise};
  return promise.finally(()=>{if(polling?.promise===promise)polling=null;});
 }
 async function pollOnce(){
  if(!taskId||!active())return;
  const id=taskId,request=sequence;
  try{
   const task=await api("/tasks/detail?summary=1&id="+encodeURIComponent(id));
   if(request!==sequence||id!==taskId||!active())return;
   JobProgress.publish(task);
   const current=JSON.stringify([task.status,task.revision??task.updated_at]);
   if(current===signature)return;
   const result=await api("/reviews/history/read",context);
   if(request!==sequence||id!==taskId||!active())return;
   signature=current;
   render(result,{loading:inProgress.has(task.status)});
   if(!inProgress.has(task.status)){
    taskId="";
    if(["failed","paused","partial"].includes(task.status))panel().append(node("p",task.message||"部分資料未取得，可稍後再試。","error"));
   }
  }catch(error){
   if(request===sequence&&id===taskId&&active()){renderSignature="";showError(error);}
   throw error;
  }
 }
 back().addEventListener("click",()=>act(goBack,back()));
 modal().addEventListener("close",reset);
 return {open,openCurrent,openTask,poll,reset,dismiss:reset};
})();
