"use strict";
const $ = selector => document.querySelector(selector);
const $$ = (selector, parent=document) => [...parent.querySelectorAll(selector)];
const node = (tag, text, cls) => {const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n;};
const iconPaths={search:["M21 21l-5-5","M10 3a7 7 0 1 0 0 14 7 7 0 0 0 0-14"],folder:["M3 7V4h6l2 3h10v13H3Z","M3 10h18"],patients:["M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2","M9 3a4 4 0 1 0 0 8 4 4 0 0 0 0-8","M17 4a4 4 0 0 1 0 7M22 21v-2a4 4 0 0 0-3-4"],settings:["M4 7h16M4 17h16","M9 4v6M15 14v6"],close:["M6 6l12 12M6 18 18 6"],plus:["M12 5v14M5 12h14"],refresh:["M20 8a8 8 0 1 0 0 8","M20 3v5h-5"],left:["M15 5l-7 7 7 7"],right:["M9 5l7 7-7 7"],calendar:["M4 5h16v16H4ZM4 10h16M8 3v4M16 3v4"],tag:["M3 3h8l10 10-8 8L3 11ZM7 7h.01"],chart:["M4 3v17h17M8 14l4-5 4 3 5-7"],diagnostic:["M14 2H4v20h16V8ZM14 2v6h6M8 12h8M8 16h5"],trash:["M3 6h18M9 6V3h6v3M5 6l1 15h12l1-15M10 10v7M14 10v7"]};
iconPaths.help=["M12 17h.01","M9.5 9a2.5 2.5 0 1 1 4.1 1.9c-.9.7-1.6 1.2-1.6 2.6","M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20"];
iconPaths.panelClose=["M3 4.5h18v15H3z","M9 4.5v15","M16 9l-3 3 3 3"];
iconPaths.panelOpen=["M3 4.5h18v15H3z","M9 4.5v15","M13 9l3 3-3 3"];
iconPaths.orders=["M5 3h14v18H5z","M8 8h8M8 12h8M8 16h5"];
iconPaths.history=["M12 3a9 9 0 1 1-8.5 6","M3 3v6h6","M12 7v5l3 2"];
iconPaths.info=["M12 11v6M12 7h.01","M12 2a10 10 0 1 0 0 20 10 10 0 0 0 0-20"];
iconPaths.download=["M12 3v12m-4-4 4 4 4-4","M5 16v4h14v-4"];
const reviewIconFiles={reportCurrent:"review-report-current.svg",reportHistory:"review-report-history.svg",ordersCurrent:"review-orders-current.svg",ordersHistory:"review-orders-history.svg",scanCurrent:"review-scan-current.svg",scanHistory:"review-scan-current.svg",visitsHistory:"review-visits-history.svg",registrationRecords:"review-registration-records.svg",tagAdd:"review-tag-add.svg",noteAdd:"review-note-add.svg"};
const reviewIconImages=new Map();
function reviewIconImage(name){
 const src="/"+reviewIconFiles[name]+(root?.version?"?v="+encodeURIComponent(root.version):"");
 if(!reviewIconImages.has(src)){
  const image=document.createElement("img");image.alt="";image.width=36;image.height=36;image.draggable=false;image.className="icon review-icon";image.setAttribute("aria-hidden","true");image.src=src;
  reviewIconImages.set(src,image);
  void image.decode().catch(()=>{});
 }
 return reviewIconImages.get(src);
}
function setIcon(button,name,label,only=true){
 let icon;
 if(reviewIconFiles[name]){const image=reviewIconImage(name),existing=button.firstElementChild;icon=existing?.tagName==="IMG"&&existing.getAttribute("src")===image.getAttribute("src")?existing:image.cloneNode();}
 else{const svg=document.createElementNS("http://www.w3.org/2000/svg","svg");svg.setAttribute("viewBox","0 0 24 24");svg.setAttribute("fill","none");svg.setAttribute("stroke","currentColor");svg.setAttribute("stroke-width","1.7");svg.setAttribute("stroke-linecap","round");svg.setAttribute("stroke-linejoin","round");svg.setAttribute("aria-hidden","true");svg.classList.add("icon");for(const value of iconPaths[name]||iconPaths.settings){const path=document.createElementNS(svg.namespaceURI,"path");path.setAttribute("d",value);svg.append(path);}icon=svg;}
 button.replaceChildren(icon,node("span",label,only?"sr-only":""));if(name==="scanHistory")button.append(node("span","◷","scan-clock"));button.title=label;button.setAttribute("aria-label",label);button.classList.toggle("icon-button",only);button.classList.toggle("icon-text",!only);button.classList.toggle("review-icon-button",!!reviewIconFiles[name]);if(name==="scanHistory")button.classList.add("scan-history-button");return button;
}
const actionIcons={"上一位":"left","下一位":"right","掛號紀錄":"registrationRecords","加入／移除 tag":"tagAdd","DEBUG 資訊":"help","該次數值類報告":"reportCurrent","歷年數值類報告":"reportHistory","該次醫囑清單":"ordersCurrent","歷年醫囑清單":"ordersHistory","該次掃描病歷":"scanCurrent","歷年掃描病歷":"scanHistory","歷次就診":"visitsHistory","重試":"refresh","移除":"trash"};
const btn = (text, callback, cls) => {const n=node("button",text,cls);n.type="button";if(actionIcons[text])setIcon(n,actionIcons[text],text);n.addEventListener("click",()=>act(callback,n));if(root?.read_only&&/^(續跑|暫停|改名|移除|使用工具|加入|更新|刪除|保存)/.test(text))n.disabled=true;return n;};
function patientChip(patient,remove){
 const name=(window.ClinicalUI?.patientName?.(patient.name)??patient.name)||"姓名未提供",button=btn("",remove,"patient-chip"),close=node("span","×","patient-chip-remove");
 close.setAttribute("aria-hidden","true");button.append(node("span",name,"patient-chip-name"),node("span",patient.mrn,"patient-chip-mrn"),close);
 button.setAttribute("aria-label","移除病人 "+name+"，病歷號 "+patient.mrn);button.title="點擊移除 "+name+"（"+patient.mrn+"）";return button;
}
const labels={queued:"排隊中",running:"執行中",completed:"完成",partial:"部分完成",paused:"待續跑",cancelled:"已暫停",interrupted:"待續跑",failed:"失敗",cancelling:"暫停中",ready:"已取得",pending:"待處理",no_visit:"查無就診",unknown:"需確認",missing:"SOAP 尚無內容",error:"未取得",future:"尚未到診",deleted:"已刪除",no_source:"未指定來源"};
const inProgress=new Set(["queued","running","cancelling"]);
labels.forbidden="權限不足";
let root, account="", epoch=0, work, listing, selected=new Set(), manual=[], listTab="own", page="patients";
let activeListRun="", listIntent=null, selectedSet=null, currentReview="", reviewData=null, reviewPatient="", reviewSignature="";
let libraryData, libraryPage=0, librarySelected=new Set(), tagPage=0, extensionTask="", extensionContext=null;
let libraryRecordSequence=0, libraryReturnFocus=null;
let toastTimer, draftTimer, pollBusy=false, searchSequence=0, stopped=false;
let manualSave=null;
let collapsedDays=new Set();
let suppressCompletedReview=false,reconnectTask="",reconnectTarget="";
const reconnectAttempts=new Map(),recoverySeen=new Map(),resumedTasks=new Set();
let recoveringConnection=false;
let accountTransition=false,restoringAccountView=false,reconnectRevision=0;
const accountViews=new Map();
let catalogRevision="",activityRevision="",pollTimer=0;
window.WorkspacePoll=(()=>{
 let latest=null,owner="",busy=false;
 const watched=new Map();
 const frames=()=>["moduleFrame","cataractFrame"].map(id=>document.getElementById(id)).filter(Boolean);
 function visible(frame){return !document.hidden&&!frame.hidden&&frame.getClientRects().length>0;}
 function broadcast(){for(const frame of frames())if(frame.dataset.account===owner){
  frame.contentWindow?.postMessage({type:"bot:workspace-visibility",account:owner,visible:visible(frame)},location.origin);
  if(latest&&visible(frame))frame.contentWindow?.postMessage({type:"bot:workspace-status",account:owner,status:latest},location.origin);
 }}
 window.addEventListener("message",event=>{
  if(event.origin!==location.origin||event.data?.account!==account||!frames().some(frame=>frame.contentWindow===event.source&&frame.dataset.account===account))return;
  if(event.data.type==="bot:workspace-watch"&&Array.isArray(event.data.ids))watched.set(event.source,event.data.ids.filter(id=>/^[a-f0-9]{32}$/.test(id)).slice(0,8));
 });
 return {publish(value,key){if(owner!==key)watched.clear();owner=key;latest=value;busy=!!value.active_count;broadcast();},
  visibility:broadcast,active:()=>busy,watched:()=>[...new Set([...watched.values()].flat())].slice(0,16)};
})();
let reviewHeaderTask="",reviewSetupExpanded=false,reviewHasResults=false;
let cataractScroll=null;

// One short-lived lease per browser window, shared by the shell and its tool frames.
window.WorkspaceFocus=(()=>{
 const pages=new Set($$("[data-page]").map(button=>button.dataset.page));
 const tools=new Set($$("[data-tool]").map(button=>button.dataset.tool));
 let client="",sequence=0,owner="",active="",timer,away=false;
 function current(){
  if(pages.has(page))return page;
  if(page==="review")return "review";
  if(page!=="tool"&&page!=="module")return "";
  const kind=window.ToolWorkspace?.currentKind();
  if(!tools.has(kind))return "";
  return kind==="surgery"?"sheetSync":kind;
 }
 function send(tool){
  client ||= crypto.randomUUID();
  // A missed update must never block navigation. Leases expire on the server.
  void api("/tools/focus",{tool,client,sequence:++sequence},{keepalive:!tool}).catch(()=>{});
 }
 function leave(){
  clearTimeout(timer);
  if(active&&owner===account)send("");
  active=owner="";
 }
 function sync(renew=false){
  if(away||stopped||restoringAccountView||!account||!work?.online||root?.read_only||document.hidden||!document.hasFocus())return leave();
  const tool=current();
  if(!tool)return leave();
  if(!renew&&owner===account&&active===tool)return;
  owner=account;active=tool;send(tool);
  clearTimeout(timer);timer=setTimeout(()=>sync(true),15000);
 }
 // A click into a child frame also blurs the shell. Wait for focus to settle.
 function watch(target){
  target.addEventListener("focus",()=>sync());
  target.addEventListener("blur",()=>setTimeout(()=>sync(),0));
 }
 watch(window);
 for(const frame of $$("#moduleFrame,#cataractFrame"))frame.addEventListener("load",()=>{
  if(frame.contentDocument)watch(frame.contentWindow);
 });
 document.addEventListener("visibilitychange",()=>sync());
 window.addEventListener("pagehide",()=>{away=true;leave();});
 window.addEventListener("pageshow",()=>{away=false;sync();});
 return {sync,leave};
})();

function say(message,error=false){
 if(account&&$("#entry").hidden&&window.UtilityDock?.notify){
  window.UtilityDock.notify(message,{issue:error});
  if(!error)return;
 }
 const n=$(error?"#notice":"#toast");
 n.textContent=message;n.hidden=false;clearTimeout(toastTimer);
 toastTimer=setTimeout(()=>n.hidden=true,error?9000:3500);
}
function applyReadonly(){window.SheetManagement?.readonly();window.DatabaseUI?.readonly();window.ReviewHandoff?.renderSelection();}
async function act(callback,source=document.activeElement){$("#notice").hidden=true;const revision=epoch,control=source?.tagName==="BUTTON"?source:null;if(control?.dataset.busy)return;const wasDisabled=control?.disabled;if(control){control.dataset.busy="true";control.setAttribute("aria-busy","true");control.disabled=true;}try{return await callback();}catch(e){if(e.name!=="AbortError")say(e.message||"操作未完成",true);}finally{if(control){delete control.dataset.busy;control.removeAttribute("aria-busy");if(control.isConnected&&revision===epoch)control.disabled=!!wasDisabled;}}}
async function request(path, body, scoped=true, options={}){
  const key=account, revision=epoch;
  if(scoped&&!key)throw new Error("請先選擇帳號。");
  const url=scoped?"/api/accounts/"+key+path:"/api"+path;
  const response=await fetch(url,{method:body===undefined?"GET":"POST",credentials:"omit",cache:"no-store",redirect:"error",signal:options.signal,keepalive:!!options.keepalive,headers:{...window.LocalSession.headers(),...(body===undefined?{}:{"Content-Type":options.zip?"application/zip":"application/json","X-CSRF-Token":root?.csrf||"","X-Database-Context":root?.context||""})},body:body===undefined||options.zip?body:JSON.stringify(body)});
  const data=options.raw&&response.ok?response:await response.json();
  if(scoped&&(key!==account||revision!==epoch))throw new DOMException("帳號已切換","AbortError");
  if(!response.ok)throw new Error(data.error||"操作未完成。");
  return data;
}
const api=(path,body,options)=>request(path,body,true,options), ra=(path,body)=>request(path,body,false);
const time=value=>(value||"").slice(0,19).replace("T"," ");
const info=()=>root.accounts.find(a=>a.id===account);
function updateAccountHeader(){window.AccountSwitcher?.render(root,account);}
function fillSelect(select,items,placeholder="全部",selectedValue=select.value){select.replaceChildren(new Option(placeholder,""),...items.map(i=>new Option(i.name||i.label||i.id,i.id)));if(items.some(i=>i.id===selectedValue))select.value=selectedValue;}
function badges(tags,manualTag=false){const wrap=node("span");for(const tag of tags||[])wrap.append(node("span",(manualTag?"手動 · ":"")+(tag.name||tag.category_name),"badge"+(manualTag?" manual":"")));return wrap;}
function categoryOptions(){const cats=work?.categories||[];for(const id of ["reviewTag","libraryTag","tagFilter"])fillSelect($("#"+id),cats,"全部 tag");}
function empty(text){return node("p",text,"empty");}
function table(headers,rows){const wrap=node("div",undefined,"table-wrap"),table=node("table",undefined,"patient-table"),head=node("thead"),tr=node("tr"),body=node("tbody");for(const h of headers){const th=node("th",h);th.scope="col";tr.append(th);}head.append(tr);for(const cells of rows){const r=node("tr");for(const value of cells){const c=node("td");c.append(value instanceof Node?value:node("span",value??"—"));r.append(c);}body.append(r);}table.append(head,body);wrap.append(table);return wrap;}
function patientName(p){const n=node("span");n.append(node("strong",(window.ClinicalUI?.patientName?.(p.name)??p.name)||"姓名未提供"),node("span",p.mrn,"mrn"));return n;}
function check(label,checked,change){const n=node("input");n.type="checkbox";n.checked=checked;n.setAttribute("aria-label",label);n.addEventListener("change",()=>change(n.checked));return n;}
function paginate(container,index,total,change){container.replaceChildren();const max=Math.max(1,Math.ceil(total/40));const before=btn("上一頁",()=>change(index-1)),after=btn("下一頁",()=>change(index+1));before.disabled=index===0;after.disabled=index+1>=max;container.append(before,node("span",`第 ${index+1} / ${max} 頁`),after);}
function reviewPatientIdentity(mrn,taskId=currentReview){
 const patient=(taskId===currentReview&&window.ReviewPaging?.patient()?.mrn===mrn?window.ReviewPaging.patient():null)
  ||(reviewData?.task.id===taskId?reviewData.patients.find(row=>row.mrn===mrn):null)
  ||work?.sets?.flatMap(group=>group.members||[]).find(row=>row.mrn===mrn)
  ||manual.find(row=>row.mrn===mrn);
 return {name:patient?.name||"姓名未提供",mrn};
}
window.reviewPatientIdentity=reviewPatientIdentity;
function setPatientDialogContext(id,mrn,name="",taskId=currentReview){
 const dialogElement=$("#"+id),context=$(id==="dataDialog"?"#dataPatient":"#tagPatient");
 if(!mrn){context.textContent="";context.removeAttribute("title");context.hidden=true;dialogElement.removeAttribute("aria-describedby");return;}
 const patient=reviewPatientIdentity(mrn,taskId);
 context.textContent=(window.ClinicalUI?.patientName?.(name||patient.name)??(name||patient.name))+" · 病歷號 "+mrn;context.title=context.textContent;
 context.hidden=false;dialogElement.setAttribute("aria-describedby",context.id);
}
function dialog(id){Choices.sync();if(id==="dataDialog"){extensionTask="";extensionContext=null;$("#dataDialogActions")?.replaceChildren();$("#dataDialog").dataset.view="general";setPatientDialogContext(id,"");}if(!$("#"+id).open)$("#"+id).showModal();}
function confirmDelete(text,{title="確認刪除",label="刪除"}={}){$("#confirmText").textContent=text;const d=$("#confirmDialog");d.querySelector("h2").textContent=title;d.querySelector('button[value="delete"]').textContent=label;d.returnValue="";d.showModal();return new Promise(resolve=>d.addEventListener("close",()=>resolve(d.returnValue==="delete"),{once:true}));}

function renderAccounts(){
 if(!root.accounts.some(a=>a.id===$("#loginAccount").value))$("#loginAccount").value="";
 updateAccountHeader();
}
function loginFields(key="",reveal=true){
 const a=root.accounts.find(a=>a.id===key);$("#loginAccount").value=key;$("#loginUsername").value=a?.username||"";$("#loginUsername").readOnly=!!a;
 $("#loginLabel").value=a?.label||"";const campus=a?.campus||"高榮",campusField=$("#loginCampus");campusField.querySelector("option[data-legacy]")?.remove();if(![...campusField.options].some(option=>option.value===campus)){const legacy=new Option(campus+"（既有院區）",campus);legacy.dataset.legacy="true";campusField.add(legacy);}campusField.value=campus;$("#loginPassword").value="";$("#loginPassword").placeholder=a?.remembered?"已保存；留白使用保存的密碼":"請輸入院內密碼";
 $("#rememberLogin").checked=a?!!a.remembered:true;$("#offlineButton").disabled=!a;$("#forgetPassword").disabled=!a?.remembered;$("#loginError").hidden=true;
 $("#loginFields").hidden=!reveal;$("#loginFieldsTitle").textContent=a?"登入選項 · "+(a.label||a.username):"新增帳號";
 renderAccounts();
}
function showEntry(key="",reveal=true){
 window.WorkspaceFocus?.leave();
 window.CaptureProgress?.reset();
 window.AccountSwitcher?.close(false);
 window.TaskActivityUI?.reset();
 window.Approvals?.reset();
 window.Earnings?.reset();
 window.JobProgress?.context("");window.LibraryDataUI?.reset();
 cataractScroll=null;
 clearTimeout(draftTimer);manualLookup.reset();manualErrors.clear();window.ReviewPaging?.reset();window.ToolWorkspace?.reset();window.SurgerySystem?.reset();window.SheetManagement?.reset();window.ReviewNotesUI?.reset();window.ReviewHandoff?.reset();epoch++;account="";$("#moduleFrame").removeAttribute("src");$("#cataractFrame").removeAttribute("src");for(const d of $$("dialog[open]"))d.close();$("#shell").hidden=true;$("#entry").hidden=false;$("#skipToContent").href="#entry";loginFields(key,reveal);
 window.FileCompare?.context("", "");window.CataractExpanded?.clear();
}
async function login(key, automatic=false){
 if(accountTransition||root.read_only)return;
 const revision=epoch,context=root.context;
 accountTransition=true;window.AccountSwitcher?.busy(key||"__new","正在登入…");
 const control=$("#loginSubmit");control.disabled=true;control.textContent="正在登入…";$("#loginError").hidden=true;
 try {
  const body=automatic?{id:key}:{id:key||undefined,username:$("#loginUsername").value,password:$("#loginPassword").value,label:$("#loginLabel").value,campus:$("#loginCampus").value,remember:$("#rememberLogin").checked};
  const value=await ra("/accounts/login",body);if(revision!==epoch||context!==root.context)return;reconnectAttempts.delete(value.account.id);$("#loginPassword").value="";const next=await ra("/bootstrap");if(revision!==epoch||context!==next.context)return;root=next;renderAccounts();await enter(value.account.id);
 }catch(e){if(context!==root.context)return;if($("#entry").hidden)say("帳號已登入，畫面載入未完成："+(e.message||"請稍後重試"),true);else{const selected=root.accounts.find(value=>value.id===key);if(selected)selected.online=false;loginFields(key);$("#loginError").textContent=e.message;$("#loginError").hidden=false;}}
 finally{accountTransition=false;window.AccountSwitcher?.busy();control.disabled=!!root.read_only;control.textContent="登入";applyReadonly();}
}
function openReconnect(taskId="",target=account,reason=""){
 if(!target||root.read_only)return;
 window.AccountSwitcher?.close(false);reconnectRevision++;
 const selected=root.accounts.find(a=>a.id===target);
 $("#reconnectTitle").textContent=target===account?"重新連線院內系統":"連線至 "+(selected?.label||selected?.username||"所選帳號");
 reconnectTask=taskId;reconnectTarget=target;$("#reconnectReason").textContent=reason||`${selected?.label||selected?.username||"此帳號"}：`+(taskId?"院內連線已中斷；重新連線後會從已保存的任務進度續跑。":"重新連線後會保留目前畫面與已取得的資料。");
 $("#reconnectPassword").value="";$("#reconnectPassword").placeholder=selected?.remembered?"已保存密碼可留白":"請輸入院內密碼";
 $("#reconnectRemember").checked=!!selected?.remembered;$("#reconnectError").hidden=true;
 dialog("reconnectDialog");$("#reconnectPassword").focus();
}
function rememberAccountView(){
 if(!account||restoringAccountView)return;
 const tool=["tool","review","module"].includes(page)?(page==="review"?"review":window.ToolWorkspace?.currentKind?.()):"";
 if(tool)accountViews.set(JSON.stringify([root.context,account]),{tool});
 else if($$("[data-page]").some(button=>button.dataset.page===page))accountViews.set(JSON.stringify([root.context,account]),{page});
}
async function enter(key){
 const destination=accountViews.get(JSON.stringify([root.context,key]));
 restoringAccountView=true;
 try{
  await loadAccount(key);
  if(account!==key)return;
  const revision=epoch;
  try{
   if(destination?.tool)await window.ToolWorkspace.navigate(destination.tool);
   else if(destination?.page&&destination.page!=="patients")await navigate(destination.page);
   else if(root.eye_offline)await resumeReview();
  }catch(error){
   if(account!==key||revision!==epoch||error.name==="AbortError")return;
   showPage("patients");say("已切換帳號，上次功能無法開啟，已返回病人清單："+(error.message||"請稍後重試"),true);
  }
 }finally{restoringAccountView=false;rememberAccountView();window.WorkspaceFocus?.sync();}
}
async function prepareAccountLeave(){
 if(!account)return;
 const source=account,revision=epoch;
 if(!await window.ReviewNotesUI.flushAll())throw new Error("有備註尚未儲存，請重試後再切換帳號。");
 await flushCataractReviews("切換帳號");
 if(source!==account||revision!==epoch)throw new DOMException("帳號已切換","AbortError");
 clearTimeout(draftTimer);
 if(!root.read_only)await api("/draft/save",draftValue());
 if(source!==account||revision!==epoch)throw new DOMException("帳號已切換","AbortError");
 rememberAccountView();
}
async function activateAccount(key){
 if(accountTransition)return;
 if(key===account){window.AccountSwitcher.close();return;}
 const revision=epoch,context=root.context;
 accountTransition=true;window.AccountSwitcher.busy(key,"正在切換帳號…");
 try{
  await prepareAccountLeave();if(revision!==epoch||context!==root.context)return;
  const result=await ra("/accounts/activate",{id:key});if(revision!==epoch||context!==root.context)return;
  if(result.online||result.status==="offline"){
   const next=await ra("/bootstrap");if(revision!==epoch||context!==next.context)return;root=next;
   window.AccountSwitcher.close(false);await enter(key);renderAccounts();
   say(result.online?"已切換帳號，原帳號的連線仍保留。":"已切換至離線檢閱。");
  }else{
   const target=root.accounts.find(value=>value.id===key);if(target)target.online=false;renderAccounts();
   if(result.status==="needs_password")openReconnect("",key,"此帳號需要密碼才能連線。"+(result.message||""));
   else throw new Error("目標帳號暫時無法連線，請稍後重試。"+(result.message||""));
  }
 }finally{accountTransition=false;window.AccountSwitcher.busy();applyReadonly();}
}
async function offlineAccount(key){
 if(accountTransition)return;
 accountTransition=true;window.AccountSwitcher.busy(key,"正在開啟離線資料…");
 const revision=epoch,context=root.context;
 try{await prepareAccountLeave();if(revision!==epoch)return;await ra("/accounts/offline",{id:key});if(revision!==epoch||context!==root.context)return;await enter(key);}
 finally{accountTransition=false;window.AccountSwitcher.busy();applyReadonly();}
}
async function addWorkspaceAccount(){
 if(accountTransition||root.read_only)return;
 accountTransition=true;window.AccountSwitcher.busy("__new","正在保存目前工作區…");
 try{await prepareAccountLeave();showEntry();}
 finally{accountTransition=false;window.AccountSwitcher.busy();}
 $("#loginUsername").focus();
}
function selectSavedLogin(key){
 if(accountTransition)return;
 if(root.read_only)return offlineAccount(key);
 const selected=root.accounts.find(value=>value.id===key);
 loginFields(key,!selected?.remembered&&!selected?.online);
 if(selected?.remembered||selected?.online)return login(key,true);
 $("#loginPassword").focus();
}
async function loadAccount(key){
 window.WorkspaceFocus?.leave();
 window.CaptureProgress?.reset();
 window.JobProgress?.context(key,!!root?.read_only);window.LibraryDataUI?.reset();
 cataractScroll=null;
 collapsedDays.clear();manualLookup.reset();manualErrors.clear();
 window.ReviewHistoryUI?.reset();window.ReviewNotesUI?.reset();window.ReviewHandoff?.reset();window.TaskActivityUI?.reset();reconnectTask="";reconnectTarget="";
 window.ReviewPaging?.reset();epoch++;account=key;window.FileCompare?.context(key, "");window.Approvals?.reset();window.ToolWorkspace?.reset();window.Earnings?.reset();window.SurgerySystem?.reset();window.SheetManagement?.reset();work=null;listing=null;listIntent=null;selected=new Set();manual=[];libraryPage=tagPage=0;listTab="own";selectedSet=null;currentReview="";reviewData=null;reviewPatient="";reviewSignature="";extensionTask=activeListRun="";librarySelected.clear();
 $("#moduleFrame").removeAttribute("src");$("#cataractFrame").removeAttribute("src");for(const d of $$("dialog[open]"))d.close();
 for(const id of ["reviewQuery","listQuery","libraryQuery","libraryStart","libraryEnd","tagQuery"])$("#"+id).value="";
 for(const id of ["libraryTag","tagFilter","reviewTag","libraryTask"])$("#"+id).value="";
 $("#entry").hidden=true;$("#shell").hidden=false;$("#skipToContent").href="#content";updateAccountHeader();$("#startDate").value=$("#endDate").value=root.today;$("#dateMode").value="single";dateMode();
 for(const id of ["taskList","libraryRecords","tagPatients","reviewPatients","reviewDetail","dataContent","librarySoapContent","savedSets"])$("#"+id)?.replaceChildren();
 $("#listJob").textContent="";$("#connectionStatus").textContent="載入中";showPage("patients");renderList();renderSets();
 const revision=epoch;
 await refresh();if(revision!==epoch||key!==account||listIntent)return;
 const draft=work.draft;
 if(draft){$("#startDate").value=draft.start||root.today;$("#endDate").value=draft.end||root.today;$("#dateMode").value=draft.mode||"single";dateMode();selected=new Set(draft.selected||[]);manual=draft.manual||[];listTab=draft.tab||"own";}
 const intent=startListIntent();
 if(await readList(intent)&&currentListIntent(intent)){renderSets();applyReadonly();}
}
function updateReviewLayout(){document.body.classList.toggle("review-result-compact",page==="review"&&!!reviewData&&!reviewSetupExpanded);}
function showPage(name){
 if(page!==name)window.UtilityDock?.close();
 if(page==="module"&&name!=="module")captureCataractScroll();
 page=name;
 document.body.classList.toggle("module-workspace",name==="module");
 window.AccountSwitcher?.close();
 Choices.sync();
 window.ToolWorkspace?.visibility(name);
 window.SurgerySystem?.visibility(name);
 window.SheetManagement?.visibility(name);
 for(const section of $$("main>.page"))section.hidden=section.id!==name+"Page";
 for(const button of $$("[data-page]")){
  const active=button.dataset.page===name;
  button.classList.toggle("active",active);
  if(active)button.setAttribute("aria-current","page");
  else button.removeAttribute("aria-current");
 }
 updateReviewLayout();
 window.FileCompare?.visibility(name);
 window.WorkspacePoll?.visibility();
 window.WorkspaceFocus?.sync();
 window.ReviewPaging?.visibility();
 rememberAccountView();
}
function toggleReviewPatients(){const hidden=!$("#reviewPatientPanel").hidden;$("#reviewPatientPanel").hidden=hidden;$("#reviewPatients").hidden=hidden;$("#reviewPager").hidden=hidden;$("#reviewLayout").classList.toggle("patients-collapsed",hidden);const toggle=$("#reviewPatientsToggle");toggle.setAttribute("aria-expanded",String(!hidden));toggle.title=hidden?"展開病人清單":"收合病人清單";toggle.setAttribute("aria-label",toggle.title);}
async function navigate(name){if(page==="review"&&name!=="review"&&!await window.ReviewNotesUI?.flushAll())throw new Error("有備註尚未儲存，請重試後再切換頁面。");showPage(name);if(name==="library")await loadLibrary();if(name==="tags")await loadTags();if(name==="tasks")await refresh();if(name==="approvals"){await window.Approvals.enter();}if(name==="earnings")await window.Earnings.open();if(name==="surgery")await window.SurgerySystem.open();if(name==="sheetManagement")await window.SheetManagement.open();}
const draftValue=()=>({start:$("#startDate").value,end:$("#endDate").value,mode:$("#dateMode").value,selected:[...selected],manual,tab:listTab});
function draftSave(){if(root.read_only)return;clearTimeout(draftTimer);const key=account;draftTimer=setTimeout(()=>{if(key!==account)return;act(()=>api("/draft/save",draftValue()));},250);}
function dateMode(){Choices.sync();const single=$("#dateMode").value==="single",end=$("#endDate");$("#endDateField").hidden=single;end.required=!single;if(single)end.value=$("#startDate").value;end.min=$("#startDate").value;}
function moveDay(day){const d=new Date(day+"T12:00:00Z");return d.toISOString().slice(0,10);}
function relativeDay(base,offset){const d=new Date(base+"T12:00:00Z");d.setUTCDate(d.getUTCDate()+offset);return moveDay(d.toISOString().slice(0,10));}
const ranges=()=>({start:$("#startDate").value,end:$("#dateMode").value==="single"?$("#startDate").value:$("#endDate").value});
function startListIntent(){activeListRun="";return listIntent={account,epoch,...ranges()};}
function currentListIntent(intent){
 if(!intent||intent!==listIntent||intent.account!==account||intent.epoch!==epoch)return false;
 const {start,end}=ranges();return start===intent.start&&end===intent.end;
}
function own(r){return r.ownership==="DEDICATED";}
const allRows=()=>listing?.days.flatMap(d=>d.rows)||[];
function visibleRows(){const q=$("#listQuery").value.trim().toLocaleLowerCase();return allRows().filter(r=>(listTab==="own"?own(r):!own(r))&&(!q||(r.mrn+" "+r.name+" "+(window.ClinicalUI?.patientName?.(r.name)??r.name)+" "+(r.sequence_no||"")).toLocaleLowerCase().includes(q)));}
function selectedPatients(){const patients=new Map();for(const row of allRows())if(selected.has(row.id)&&row.mrn&&!patients.has(row.mrn))patients.set(row.mrn,{mrn:row.mrn,name:row.name});for(const patient of manual)if(!patients.has(patient.mrn)||!patients.get(patient.mrn).name)patients.set(patient.mrn,patient);return [...patients.values()];}
function selectedMRNs(){return selectedPatients().map(patient=>patient.mrn);}
async function browse(force=false){
 dateMode();if(!$("#dateForm").reportValidity())return;
 const sameRange=!!listing&&currentListIntent(listIntent);
 const intent=startListIntent(),range={start:intent.start,end:intent.end};
 if(!sameRange){selected.clear();manual=[];listing=null;collapsedDays.clear();renderList();}
 const pending=JobProgress.pending("#listJob","門診清單","正在準備門診清單查詢…");
 try{
  if(!await readList(intent,{selectNew:true})||!currentListIntent(intent))return;
  draftSave();
  if(work?.online&&!root.read_only){
   const value=await api("/lists/browse",{account_ids:[intent.account],ranges:{[intent.account]:range},force});
   if(currentListIntent(intent))activeListRun=value.run_ids[0]||"";
  }else say("離線顯示已保存的門診清單。");
 }catch(error){if(currentListIntent(intent))throw error;}
 finally{pending?.remove();}
}
async function readList(intent,{selectNew=false}={}){
 if(!currentListIntent(intent))return false;
 let value;
 try{value=await api("/lists",{account_id:intent.account,start:intent.start,end:intent.end});}
 catch(error){if(currentListIntent(intent))throw error;return false;}
 if(!currentListIntent(intent))return false;
 if(selectNew){
  const known=new Set(allRows().filter(own).map(row=>row.id));
  for(const row of value.days.flatMap(day=>day.rows))if(own(row)&&row.mrn&&!known.has(row.id))selected.add(row.id);
 }
 listing=value;renderList();return true;
}
function renderList(){
 const rows=visibleRows(),mine=allRows().filter(own).length;$("#ownTab").textContent=`我的門診（${mine}）`;$("#sharedTab").textContent=`其他／共用門診（${allRows().length-mine}）`;
 $("#ownTab").setAttribute("aria-selected",listTab==="own");$("#sharedTab").setAttribute("aria-selected",listTab!=="own");
 const chosen=rows.filter(r=>selected.has(r.id)).length;$("#selectAll").checked=!!rows.length&&chosen===rows.length;$("#selectAll").indeterminate=chosen>0&&chosen<rows.length;$("#selectAll").disabled=!rows.length;
 $("#listSummary").textContent=`${rows.length} 筆掛號 · 已選 ${chosen} 筆`;
 const content=$("#registrationGroups");content.replaceChildren();const groups=new Map();
 for(const row of rows){if(!groups.has(row.day))groups.set(row.day,[]);groups.get(row.day).push(row);}
 for(const [day,items] of groups){
  const detail=node("details",undefined,"registration-day"),groupKey=listTab+day;detail.open=!collapsedDays.has(groupKey);detail.addEventListener("toggle",()=>{if(detail.isConnected){if(detail.open)collapsedDays.delete(groupKey);else collapsedDays.add(groupKey);}});const summary=node("summary",day);const allDay=rows.filter(r=>r.day===day);summary.append(node("span",`${allDay.length} 筆 · 已選 ${allDay.filter(r=>selected.has(r.id)).length}`,"day-count"));detail.append(summary);
  const selectLine=node("div",undefined,"date-selection"),label=node("label",undefined,"check");label.append(check("選取 "+day+" 全日病人",allDay.every(r=>selected.has(r.id)),v=>{for(const r of allDay){if(v)selected.add(r.id);else selected.delete(r.id);}renderList();draftSave();}),node("span","選取此日期"));selectLine.append(label);detail.append(selectLine);
  detail.append(table(["選取","掛號序號","病人／病歷號","性別／年齡","科別／診間","狀態"],items.map(r=>[
   check("選取 "+r.mrn+" "+r.day+" 掛號序號 "+(r.sequence_no||"未提供"),selected.has(r.id),v=>{if(v)selected.add(r.id);else selected.delete(r.id);renderList();draftSave();}),r.sequence_no||"—",patientName(r),(r.sex||"—")+" · "+(r.age||"—"),(r.section_code||"未註明")+" / "+(r.room||"—"),
   own(r)?(r.day>root.today?"未來掛號":r.status):r.doctor_card?"其他醫師 · "+r.doctor_card:r.doctor_label_present?"共用門診":"歸屬未確認"
  ])));content.append(detail);
 }
 if(!rows.length)content.append(empty(listing?.days.some(d=>d.cached)?"此範圍沒有符合的掛號。":"選擇日期查看門診清單，或手動加入病人。"));
 $("#manualMembersSection").hidden=!manual.length;$("#manualCount").textContent=manual.length+" 位";
 $("#manualMembers").replaceChildren(table(["選取","病人／病歷號","性別／生日"],manual.map(p=>[check("選取手動加入病人 "+p.mrn,true,v=>{if(!v){manualLookup.forget(p.mrn);manual=manual.filter(m=>m.mrn!==p.mrn);renderList();draftSave();}}),patientName(p),(p.sex||"—")+" · "+(p.birthday||p.age||"—")])));
 updateCounts();
}
function updateCounts(){
 const n=selectedMRNs().length,state=manualLookup.state(),errors=manualErrors.count(),saving=manualSave?.account===account&&manualSave?.epoch===epoch,blocked=state.blocked||saving;
 $("#selectionCount").textContent=`已選 ${n} 位病人`+(state.pendingCount?` · ${state.pendingCount} 筆查核中`:"")+(errors?` · ${errors} 筆查核失敗`:"")+(state.draft.trim()?" · 輸入尚未查核":"");
 const hint=window.PatientTokens.lookupHint(state,errors,n);
 $("#manualLookupHint").hidden=!hint;if($("#manualLookupHint").textContent!==hint)$("#manualLookupHint").textContent=hint;
 for(const id of ["saveCollection","useTools"])$("#"+id).disabled=!n||blocked;
 for(const button of $$("[data-use-tool]"))button.disabled=!n||blocked;
 $("#selectedTags").disabled=!n;$("#identifiers").disabled=saving||!!root?.read_only;
}
function requireManualChecked(){
 if(manualLookup.hasBlockers())throw new Error("尚有識別號碼未完成查核，請先完成輸入並等候查核結果。");
 if(!selectedMRNs().length)throw new Error("請先選擇病人。");
}
async function saveCurrentSet(){
 requireManualChecked();
 if(manualSave?.account===account&&manualSave?.epoch===epoch)throw new Error("正在保存病人集合，請稍候。");
 const context={account,epoch};manualSave=context;updateCounts();
 try{
  const result=await api("/sets/save",{registrations:allRows().filter(r=>selected.has(r.id)).map(r=>({day:r.day,id:r.id})),mrns:manual.map(p=>p.mrn).join("\n"),source_range:ranges()});
  if(context.account!==account||context.epoch!==epoch)throw new DOMException("帳號已切換。","AbortError");
  requireManualChecked();return result;
 }finally{if(manualSave===context){manualSave=null;updateCounts();}}
}
function renderSets(){const container=$("#savedSets");container.replaceChildren();for(const group of work?.sets||[]){const r=node("div",undefined,"saved-row"),text=node("div");text.append(node("strong",group.name),node("span",`${(group.member_count??group.members?.length??0)} 位 · ${time(group.updated_at)}`,"caption"));const actions=node("div",undefined,"actions");actions.append(btn("使用工具",()=>openTools(group)),btn("改名",()=>renameSet(group),"quiet"),btn("移除",async()=>{if(await confirmDelete("移除此病人集合？病歷資料會保留。")){await api("/sets/delete",{id:group.id});await refresh();}},"quiet"));r.append(text,actions);container.append(r);}if(!work?.sets.length)container.append(empty("尚無保存的病人集合。"));}
function renameSet(group){$("#dataTitle").textContent="集合名稱";const form=node("form"),input=node("input"),save=node("button","保存","primary");input.value=group.name;input.required=true;input.maxLength=100;input.setAttribute("aria-label","集合名稱");save.type="submit";form.append(input,save);form.addEventListener("submit",event=>{event.preventDefault();act(async()=>{await api("/sets/save",{id:group.id,name:input.value});$("#dataDialog").close();await refresh();});});$("#dataContent").replaceChildren(form);dialog("dataDialog");}
async function openTools(group){return window.ToolWorkspace.open("review",group);}
function toolOptions(){
 const registration=$("#soapMode").value==="registration";
 $("#soapModeHelp").textContent=(registration?"依選取的掛號日期與科別取得該次門診 SOAP；未來掛號尚未到診。":"取得病人最新符合條件的門診 SOAP；若較新紀錄無內容，會往前補找。")+"就診日期以今天為上限；科別名稱或代碼包含任一關鍵字即符合，以逗號或頓號分隔。";
 $("#reviewRefreshHelp").textContent=$("#forceReview").checked?"本次重新查詢清單內全部病人的就診紀錄並下載 SOAP；舊版本保留。":"同一天、相同條件的完整檢閱結果直接沿用，優先查詢新增病人；跨日或條件改變時重新檢查。";Choices.sync();
}
function captureCataractScroll(){
 const frame=$("#cataractFrame");
 if(frame.hidden||!frame.hasAttribute("src"))return;
 try{
  const doc=frame.contentDocument,regions={};
  for(const selector of ["#analysisResults",".cataract-numeric",".cataract-orders",".cataract-report-preview"])
   regions[selector]=doc.querySelector(selector)?.scrollTop||0;
  const exams=[...doc.querySelectorAll(".cataract-numeric-group")].map(group=>
   [group.dataset.exam,group.querySelector(".cataract-numeric-table-wrap")?.scrollTop||0]);
  cataractScroll={account:frame.dataset.account,cohort:frame.dataset.cohort,
   x:frame.contentWindow.scrollX,y:frame.contentWindow.scrollY,
   parentX:window.scrollX,parentY:window.scrollY,regions,exams};
 }catch(_){cataractScroll=null;}
}
function resumeCataractFrame(frame,recheck=true){
 const scroll=cataractScroll?.account===account&&cataractScroll?.cohort===frame.dataset.cohort?cataractScroll:null;
 cataractScroll=null;
 frame.contentWindow?.postMessage({type:"bot:workspace-resumed",scroll,account,cohort:frame.dataset.cohort,
   recheck:recheck&&!!work?.online&&!root.read_only},location.origin);
 if(scroll)requestAnimationFrame(()=>window.scrollTo(scroll.parentX,scroll.parentY));
}
function activeModuleFrame(){return $("#cataractFrame").hidden?$("#moduleFrame"):$("#cataractFrame");}
async function flushCataractReviews(operation){
 const saved=await $("#cataractFrame")?.contentWindow?.CataractBiometry?.flushAll();
 if(saved===false)throw new Error(`白內障核對內容尚未儲存，請重試後再${operation}。`);
}
async function restoreCataract(){
 const frame=$("#cataractFrame");
 if(!account||!frame.hasAttribute("src")||frame.dataset.account!==account||!frame.dataset.cohort)return false;
 window.ToolWorkspace?.activate("cataract");$("#moduleTitle").textContent="白內障術前分析";
 if(await window.ToolWorkspace?.adoptModule(frame.dataset.cohort)===false)return false;
 frame.hidden=false;$("#moduleFrame").hidden=true;$("#modulePage").classList.add("cataract-active");showPage("module");
 resumeCataractFrame(frame);
 return true;
}
async function openModule(cohort,module="retina",{focusMrn="",taskId=""}={}){
 const frame=module==="cataract"?$("#cataractFrame"):$("#moduleFrame");
 if(module==="cataract"&&frame.hasAttribute("src")&&(frame.dataset.account!==account||frame.dataset.cohort!==cohort))
   await flushCataractReviews("切換病人清單");
 window.ToolWorkspace?.activate(module);if(await window.ToolWorkspace?.adoptModule(cohort)===false)return;
 $("#moduleTitle").textContent={retina:"IVI 分析",glaucoma:"青光眼分析",eyeExport:"眼科資料打包",cataract:"白內障術前分析",surgery:"刀表更新"}[module]||"檢查比較";
 if(module!=="cataract")captureCataractScroll();
 $("#modulePage").classList.toggle("cataract-active",module==="cataract");
 $("#cataractFrame").hidden=module!=="cataract";$("#moduleFrame").hidden=module==="cataract";
 if(module==="cataract"&&frame.dataset.account===account&&frame.dataset.cohort===cohort&&frame.hasAttribute("src")){
   showPage("module");resumeCataractFrame(frame,!focusMrn);
   if(focusMrn)frame.contentWindow?.postMessage({type:"bot:tool-focus",account,cohort,mrn:focusMrn},location.origin);
   return;
 }
 if(module==="cataract")cataractScroll=null;
 frame.dataset.account=account;frame.dataset.cohort=cohort;
 const query=new URLSearchParams({account,cohort,module});
 if(module==="eyeExport"){
   if(taskId)query.set("task",taskId);
 }else if(focusMrn)query.set("focus",focusMrn);
 frame.src="/tools?"+query;
 showPage("module");
}
function renderTasks(history){
 window.TaskActivityUI.render(history);
}
async function openLookupDiagnostics(taskId=""){
 if($("#manualDialog").open)$("#manualDialog").close();
 await navigate("tasks");
 if(!taskId)return;
 await window.TaskActivityUI.reveal(taskId);
 const row=$$("#taskList .task-row").find(item=>item.dataset.taskId===taskId);
 if(row){row.tabIndex=-1;row.focus({preventScroll:true});row.scrollIntoView({block:"center"});}
 await showDiagnostics({task_id:taskId});
}
async function showTaskSummary(id){const task=await api("/tasks/detail?id="+encodeURIComponent(id));$("#dataTitle").textContent=task.name||"抓取任務";const content=$("#dataContent");content.replaceChildren(table(["欄位","內容"],[["狀態",labels[task.status]||task.status],["開始",time(task.created_at)],["完成",time(task.finished_at)||"—"],["進度",`${task.done??0} / ${task.total??"—"}`],["說明",task.message||"—"]]));const all=task.items||[],items=all.slice(0,200);if(items.length){content.append(node("h3","處理項目"),table(["項目","狀態","說明／錯誤代碼"],items.map(item=>[item.mrn||item.apply_seq||[item.kind,item.period].filter(Boolean).join(" · ")||item.part||"—",labels[item.status]||item.status||"—",[item.message,item.code].filter(Boolean).join(" · ")||"—"])));if(all.length>items.length)content.append(node("p",`只顯示前 ${items.length} / ${all.length} 項。`,"caption"));}dialog("dataDialog");}
async function refresh({light=false}={}){
 if(!account)return;
 const watchedListRun=activeListRun,watchedListIntent=listIntent;
 const watch=[currentReview,extensionTask,...(window.ToolWorkspace?.watched()||[])].filter(Boolean);
 const trackedRuns=[watchedListRun,...(window.JobProgress?.watchedRuns(account)||[]),...(window.WorkspacePoll?.watched()||[])];
 const runs=[...new Set(trackedRuns.filter(Boolean))].slice(0,20);
 const {local_capture,...value}=await api("/status?"+new URLSearchParams({watch:watch.join(","),run:runs.join(","),capture:"1"}));
 if(local_capture)window.CaptureProgress?.update(local_capture,root.context);
 window.WorkspacePoll?.publish(value,account);
 if(!work||!light||catalogRevision!==value.catalog_revision){
  work=await api("/workbench?compact=1");catalogRevision=value.catalog_revision;categoryOptions();renderSets();
 }else{
  const tasks=new Map(work.tasks.map(task=>[task.id,task]));
  for(const task of value.tasks)tasks.set(task.id,{...tasks.get(task.id),...task});
  work.tasks=[...tasks.values()].sort((a,b)=>(b.updated_at||"").localeCompare(a.updated_at||""));
 }
 Object.assign(work,{revisions:value.revisions,online:value.online,offline_mode:value.offline_mode,recovery_count:value.recovery_count,connection_error_code:value.connection_error_code,connection_issue:value.connection_issue,password_status:value.password_status,approval_counts:value.approval_counts,approval_monitor_enabled:value.approval_monitor_enabled});
 window.WorkspaceFocus?.sync();
 window.Approvals?.badge(value.approval_counts,value.approval_monitor_enabled);
 $("#taskCount").textContent=value.active_count||"";
 const activity=JSON.stringify([value.revisions.task,value.revisions.review_note,value.revisions.sdk_event,value.runs]);
 if(activity!==activityRevision){activityRevision=activity;window.TaskActivityUI?.invalidate();}
 if(page==="tasks")await window.TaskActivityUI.load({force:!light});
 const history={runs:value.runs};
 const password=work.password_status,connectionLabels={network:"網路問題",credentials:"登入被拒絕",password_change:"需變更密碼",login:"尚未登入"};
 $("#connectionStatus").textContent=work.online?"已登入"+(password?.status==="EXPIRING"?(Number.isInteger(password.remaining_days)?` · 密碼剩 ${password.remaining_days} 日`:" · 密碼即將到期"):""):work.eye_offline?"離線測試":work.offline_mode?"離線檢閱":connectionLabels[work.connection_issue?.action]||"連線中斷";$("#connectionStatus").classList.toggle("offline",!work.online);
 window.AccountSwitcher?.syncConnection?.();
 const previous=recoverySeen.get(account);recoverySeen.set(account,work.recovery_count||0);if(previous!==undefined&&work.recovery_count>previous)say("院內連線已自動恢復，查詢已繼續。");
 if(watchedListRun&&activeListRun===watchedListRun&&listIntent===watchedListIntent){
  const run=history.runs.find(r=>r.id===watchedListRun);
  if(run&&currentListIntent(watchedListIntent))JobProgress.show("#listJob",run);
  if((run&&!inProgress.has(run.status))||value.missing_run_ids?.includes(watchedListRun)){
   activeListRun="";
   if(await readList(watchedListIntent,{selectNew:true})&&currentListIntent(watchedListIntent))draftSave();
  }
 }
 await window.ToolWorkspace?.poll();
 await window.SheetSyncUI?.poll();
 if(extensionTask&&$("#dataDialog").open)await showExtensionTask(extensionTask,extensionContext?.kind,false);
 await window.ReviewHistoryUI?.poll();
 if(currentReview&&page==="review"){const task=work.tasks.find(t=>t.id===currentReview);if(task)await window.ReviewPaging.poll(task,value.revisions);}
}
function addManualPatient(patient){
 if(!patient.mrn)return;
 const profiles=new Map(manual.map(value=>[value.mrn,value]));
 profiles.set(patient.mrn,{mrn:patient.mrn,name:patient.name,sex:patient.sex,birthday:patient.birthday,age:patient.age});
 manual=[...profiles.values()];renderList();draftSave();
}
async function openReview(id){if(currentReview&&currentReview!==id&&!await window.ReviewNotesUI.flushAll())throw new Error("有備註尚未儲存，請重試後再切換任務。");suppressCompletedReview=work.tasks.some(t=>t.id===id&&t.status==="completed");window.ToolWorkspace?.activate("review");currentReview=id;window.ReviewPaging?.reset();window.ReviewHandoff?.renderSelection();reviewData=null;reviewSignature="";reviewPatient="";$("#reviewQuery").value="";$("#reviewTag").value="";showPage("review");await loadReview();}
async function resumeReview(){
 const task=(work?.tasks||[]).find(t=>t.id===currentReview&&t.kind==="review")||(work?.tasks||[]).find(t=>t.kind==="review");
 if(!task)return window.ToolWorkspace.open("review");
 if(task.id!==currentReview)return openReview(task.id);
 window.ToolWorkspace.activate("review");showPage("review");
 if(!reviewData||reviewSignature!==window.ReviewPaging.taskSignature(task))await loadReview();
 else{window.ToolWorkspace.adoptReview(reviewData.task);renderReviewHeader(reviewData);}
}
function interruptedTask(){
 return (work?.tasks||[]).filter(task=>task.status==="paused"&&/^(AUTH_|PORTAL_|NETWORK_|TLS_|HTTP_)/.test(task.error_code||"")&&!resumedTasks.has(account+task.id)&&Date.now()-Date.parse(task.finished_at||"")<300000).sort((a,b)=>(b.finished_at||"").localeCompare(a.finished_at||""))[0];
}
async function maybeRecoverConnection(){
 if(window.AccountSwitcher?.isBusy()||!account||!work||root.read_only||work.online||work.offline_mode||recoveringConnection||work.tasks?.some(task=>inProgress.has(task.status)))return;
 const key=account,state=reconnectAttempts.get(key)||{blocked:false};
 if(state.blocked)return;
 state.blocked=true;reconnectAttempts.set(key,state);
 const issue=work.connection_issue,code=work.connection_error_code||"",taskId=interruptedTask()?.id||"";
 // Safe reads and one session recovery already ran inside the SDK. Polling is
 // informational and never starts another password POST or resumes a write.
 if(issue?.action==="network"||/^(NETWORK_|TLS_)/.test(code)){say("院內網路或連線設定有問題，任務已暫停；恢復連線後可重新連線及續跑。",true);return;}
 if(issue?.action==="password_change"||code==="PORTAL_PASSWORD_CHANGE_REQUIRED"){openReconnect(taskId,key,"院方要求變更密碼。請先至院方入口變更，再以新密碼重新連線；已保存資料保留。");return;}
 if(issue?.action==="credentials"||["AUTH_LOGIN_REJECTED","PORTAL_LOGIN_REJECTED","PORTAL_LOGIN_HTTP_DENIED"].includes(code)){openReconnect(taskId,key,"院方未接受此次登入，請確認登入資料或院方限制後重新連線。");return;}
 openReconnect(taskId,key,"院內登入狀態未能恢復或確認；請重新連線後續跑，已保存資料保留。");
}
const reviewFilters=()=>({q:$("#reviewQuery").value,search_mode:$("#reviewSearchMode").value,tag:$("#reviewTag").value});
function reviewConditionSummary(task){if(work?.eye_offline)return "眼科 ZIP · 歷次門診 SOAP · 僅限離線測試";const department=task.department_keywords?.length?"科別含任一：「"+task.department_keywords.join("」、「")+"」":task.department_keyword?"科別含「"+task.department_keyword+"」":task.department_filter==="all"?"不限科別":"同科別";return [task.mode==="registration"?"該次門診的 SOAP":"最新 SOAP",department,"截至 "+task.cutoff,task.refresh_mrn?"重新抓取 "+task.refresh_mrn:task.force?"重新抓取全部病人":task.refresh?"檢查新紀錄":"重用已存病歷"].join(" · ");}
function renderReviewHeader(value){
 const task=value.task;
 if(reviewHeaderTask!==task.id){reviewHeaderTask=task.id;reviewSetupExpanded=false;reviewHasResults=false;}
 reviewHasResults ||= value.has_results||value.patients.some(patient=>patient.record_count||patient.records?.length);
 const finished=["completed","partial"].includes(task.status)&&reviewHasResults;
 $("#toolWorkspaceTitle").title=[task.name||"病人集合",reviewConditionSummary(task)].join(" · ");
 updateReviewLayout();
 if(finished||suppressCompletedReview&&task.status==="completed")$("#reviewProgress").replaceChildren();else JobProgress.show("#reviewProgress",task);
}
async function loadReview(options){return window.ReviewPaging.load(options);}
function renderReviewPatients(values,viewport=null){
 const patients=$("#reviewPatients"),scroll=viewport?.scrollTop??patients.scrollTop,focused=document.activeElement;
 const focusMrn=focused?.dataset?.mrn||focused?.closest?.(".review-patient-row")?.dataset.mrn,focusSelector=focused?.classList?.contains("review-handoff-check")?".review-handoff-check":focused?.classList?.contains("review-patient-tags-more")?".review-patient-tags-more":".patient-select";
 const existing=new Map([...patients.children].filter(row=>row.dataset.mrn).map(row=>[row.dataset.mrn,row])),rows=[];
 patients.classList.toggle("is-virtual",!!viewport);
 window.ReviewHandoff?.updatePatients(values);
 if(!reviewPatient&&!viewport)reviewPatient=values[0]?.mrn||"";
 for(const p of values){
  const sequenceNo=p.sequence_no!==undefined?p.sequence_no:window.ReviewNotesUI.sequence(p.mrn),dates=p.dates||[...new Set((p.records||[]).map(record=>record.date))];
  const tags=p.auto_tags||[...new Map((p.records||[]).flatMap(record=>record.matches||[]).map(tag=>[tag.category,tag])).values()];
  const attention=p.processing?"載入中":["ready","completed"].includes(p.status)?"":labels[p.status]||p.status||"";
  const signature=JSON.stringify([p.mrn,p.name,p.status,attention,sequenceNo,dates,tags,p.manual_tags,root.read_only,!!viewport]);
  let row=existing.get(p.mrn);
  if(!row||row.dataset.reviewSignature!==signature){
   row=node("div",undefined,"review-patient-row");row.dataset.mrn=p.mrn;row.dataset.reviewSignature=signature;
   const control=node("label",undefined,"review-patient-check"),checkbox=check(`勾選 ${(window.ClinicalUI?.patientName?.(p.name)??p.name)||p.mrn}（${p.mrn}）`,!!window.ReviewHandoff?.has(p.mrn),checked=>window.ReviewHandoff?.toggle(p,checked));
   checkbox.className="review-handoff-check";checkbox.dataset.mrn=p.mrn;checkbox.disabled=!!root.read_only;control.append(checkbox);
   const button=btn("",()=>selectReviewPatient(p.mrn),"patient-select"),heading=node("span",undefined,"review-patient-top"),badge=node("span",sequenceNo||"未提供","review-sequence");
   const displayName=(window.ClinicalUI?.patientName?.(p.name)??p.name)||p.mrn;
   button.dataset.mrn=p.mrn;button.title=[displayName,p.mrn,"掛號序號："+(sequenceNo||"未提供"),attention,...dates,...tags.map(tag=>tag.category_name||tag.category),...(p.manual_tags||[]).map(tag=>tag.name||tag.category_name||tag.category||tag)].filter(Boolean).join(" · ");button.setAttribute("aria-label",button.title);badge.title="掛號序號："+(sequenceNo||"未提供");const name=node("strong",displayName);name.title=displayName;heading.append(name,badge);
   button.append(heading,node("span",[p.mrn,attention].filter(Boolean).join(" · "),"caption review-patient-id"+(["error","failed","partial"].includes(p.status)?" is-error":"")));
   if(dates.length){const datesLabel=node("span",dates.join("、"),"caption review-patient-dates");datesLabel.title=dates.join("、");button.append(datesLabel);}
   if(!viewport)button.append(badges(tags),badges(p.manual_tags,true));
   row.append(control,button);
   if(viewport){
    const tagLine=node("div",undefined,"review-patient-tags"),allTags=[...badges(tags).children,...badges(p.manual_tags,true).children];
    if(allTags.length){
     const title="全部 TAG（"+allTags.length+"）\n"+allTags.map(tag=>tag.textContent).join("\n");
     const more=btn("",()=>{
      $("#dataTitle").textContent="病人 TAG";
      const content=node("div",undefined,"review-patient-all-tags");content.append(badges(tags),badges(p.manual_tags,true));
      $("#dataContent").replaceChildren(content);dialog("dataDialog");$("#dataDialog").dataset.view="review-tags";setPatientDialogContext("dataDialog",p.mrn);
     },"review-patient-tags-more");
     more.title=title;more.setAttribute("aria-haspopup","dialog");more.hidden=true;
     tagLine.title=title;tagLine.append(...allTags,more);row.append(tagLine);
    }
   }
  }
  row.querySelector(".patient-select").classList.toggle("active",p.mrn===reviewPatient);
  row.classList.toggle("is-selected",p.mrn===reviewPatient);
  const checkbox=row.querySelector(".review-handoff-check");checkbox.checked=!!window.ReviewHandoff?.has(p.mrn);checkbox.disabled=!!root.read_only;
  if(viewport){const index=viewport.positions[p.mrn];row.dataset.reviewIndex=String(index);row.style.position="";row.style.top="";row.setAttribute("role","listitem");row.setAttribute("aria-posinset",String(index+1));row.setAttribute("aria-setsize",String(viewport.total));}
  rows.push(row);
 }
 if(viewport){
  const positionRows=new Map(rows.map(row=>[Number(row.dataset.reviewIndex),row])),slots=[];
  const spacer=(kind,height)=>{let value=patients.querySelector(".review-spacer-"+kind);if(!value){value=node("div",undefined,"review-list-spacer review-spacer-"+kind);value.setAttribute("aria-hidden","true");}value.style.height=Math.max(0,height)+"px";return value;};
  slots.push(spacer("before",viewport.before));
  for(let index=viewport.start;index<viewport.end;index++){
   let row=positionRows.get(index);
   if(!row){row=node("div","載入本機病人資料…","review-patient-placeholder caption");row.style.height=viewport.heightAt(index)+"px";row.setAttribute("aria-hidden","true");}
   slots.push(row);
  }
  slots.push(spacer("after",viewport.after));
  if(viewport.pin&&existing.has(viewport.pin.mrn)){const pinned=existing.get(viewport.pin.mrn);pinned.style.position="absolute";pinned.style.top=viewport.pin.top+"px";slots.push(pinned);}
  rows.splice(0,rows.length,...slots);
 }
 for(const child of [...patients.children])if(!rows.includes(child))child.remove();
 for(const [index,row] of rows.entries())if(patients.children[index]!==row){const anchor=patients.children[index]||null;if(patients.moveBefore&&row.isConnected)patients.moveBefore(row,anchor);else patients.insertBefore(row,anchor);}
 if(!values.length&&(!viewport||!viewport.total))patients.append(empty("沒有符合的病人。"));patients.scrollTop=scroll;
 if(viewport)fitReviewPatientTags(patients);
 if(focusMrn&&!patients.contains(focused)){const row=rows.find(row=>row.dataset.mrn===focusMrn),target=row?.querySelector(focusSelector);(target&&!target.hidden?target:row?.querySelector(".patient-select"))?.focus({preventScroll:true});}
}
function fitReviewPatientTags(rail){
 for(const line of rail.querySelectorAll(".review-patient-tags")){
  const width=line.clientWidth;if(!width||line.dataset.fittedWidth===String(width))continue;
  const tags=[...line.querySelectorAll(".badge")],more=line.querySelector(".review-patient-tags-more");
  // Measure real wrapped rows, including the space needed by the overflow button.
  const wasFocused=document.activeElement===more;
  for(const tag of tags)tag.hidden=false;more.hidden=true;
  const first=tags[0].offsetTop,second=tags.find(tag=>tag.offsetTop>first+1)?.offsetTop;
  let count=second===undefined?tags.length:tags.findIndex(tag=>tag.offsetTop>second+1);
  if(count<0)count=tags.length;
  if(count<tags.length){
   for(const tag of tags.slice(count))tag.hidden=true;more.hidden=false;
   do{
    more.textContent="+"+(tags.length-count);more.setAttribute("aria-label","另有 "+(tags.length-count)+" 個 TAG，查看全部 "+tags.length+" 個 TAG");
    if(more.offsetTop<=second+1||!count)break;
    tags[--count].hidden=true;
   }while(true);
  }
  line.dataset.fittedWidth=String(width);
  if(wasFocused)(more.hidden?line.closest(".review-patient-row").querySelector(".patient-select"):more).focus({preventScroll:true});
 }
}
function soapNode(record){return SOAPView.create(record);}
async function selectReviewPatient(mrn){return window.ReviewPaging.select(mrn);}
function patientContactRows(patient){
 const ap=patient.ap_phones||{},seen=new Set();
 const key=raw=>String(raw||"").trim().replace(/[ ()-]/g,"");
 const rows=[[ap.mobile?"手機（A+P）":"手機",reviewMobile(patient)]];
 if(patient.basic_phone_kind!=="landline")rows.push(ap.landline?["市話（A+P）",ap.landline]:["住家電話",patient.home_phone]);
 // The compact lookup may repeat its mobile or home number in the generic field.
 const replaced=ap.mobile&&key(patient.phone)===key(patient.mobile_phone)||ap.landline&&key(patient.phone)===key(patient.home_phone);
 if(!replaced)rows.push(["電話",patient.phone]);
 return rows.flatMap(([label,raw])=>{
  const value=String(raw||"").trim(),number=key(value);if(!number||seen.has(number))return [];seen.add(number);return [[label,value]];
 });
}
function reviewMobile(patient){
 return patient.basic_phone_kind==="mobile"?patient.phone:patient.ap_phones?.mobile||patient.mobile_phone;
}
function patientClipboardRow(patient){
 return [patient.mrn,window.ClinicalUI?.patientName?.(patient.name)??patient.name,reviewMobile(patient)]
  .map(value=>String(value??"").replace(/[\t\r\n]+/g," ").trim()).join("\t");
}
function reviewDataInfo(patient){
 const records=patient.records||[],checked=patient.checked_at,index=patient.index_checked_at;
 const info=node("details",undefined,"review-data-info"),summary=node("summary");
 const label=patient.reused?patient.reuse_label||"沿用已存結果":"已保存 "+records.length+" 份 SOAP";
 summary.append(node("span",label,"review-data-summary"),node("span","資料資訊","review-data-label"));
 const rows=[],sameTime=(a,b)=>a===b||!!a&&!!b&&Number.isFinite(Date.parse(a))&&Date.parse(a)===Date.parse(b);
 if(checked&&index&&sameTime(checked,index))rows.push(["檢閱／就診索引核對",time(checked)]);
 else{if(checked)rows.push(["檢閱核對",time(checked)]);if(index)rows.push(["就診索引核對",time(index)]);}
 for(const record of records){
  const title=["SOAP",record.date,record.section,record.case_no].filter(Boolean).join(" · ");
  if(record.updated_at)rows.push([title+" · 內容取得",time(record.updated_at)+(record.cached?" · 沿用本機版本":"")]);
  else if(record.cached)rows.push([title,"沿用本機版本"]);
  if(record.first_saved&&!sameTime(record.first_saved,record.updated_at))rows.push([title+" · 首次保存",time(record.first_saved)]);
  if(record.saved_at&&!sameTime(record.saved_at,record.first_saved)&&!sameTime(record.saved_at,record.updated_at))rows.push([title+" · 版本保存",time(record.saved_at)]);
 }
 if(!rows.length)return node("p",label,"review-data-summary");
 const values=node("dl",undefined,"review-data-values");
 for(const [name,value] of rows)values.append(node("dt",name),node("dd",value));
 info.append(summary,values);return info;
}
function reviewSurgeryLabel(tag){
 const {procedure,laterality,date_iso,scheduled_time}=tag.surgery;
 // Keep short procedure names outside the sheet vocabulary visible in review only.
 const header=String(tag.header||"").slice(tag.keyword.length).normalize("NFKC").replace(/^[\s:]+/,"");
 const title=header.match(/^([\p{L}][\p{L} +\/-]{0,23}?)(?=\s+(?:OD|OS|OU|on)\b|\s+\d{3}|\s*\(|$)/iu)?.[1]?.trim();
 const name=title&&!/^(?:OD|OS|OU|on|TEL|IOL)\b/i.test(title)?title:procedure;
 return [name,laterality,date_iso||"刀日待核對",scheduled_time].filter(Boolean).join(" ");
}
function renderReviewDetail(){
 const previousInfoOpen=$("#reviewDetail").querySelector(".review-data-info")?.open, panel=$("#reviewDetail"),icons=new Map(),previousRecords=new Map([...$("#reviewDetail").querySelectorAll(".soap-record")].map(section=>[section.dataset.recordId,section]));
 for(const image of panel.querySelectorAll(".review-controls .review-icon")){
  const src=image.getAttribute("src");if(!icons.has(src))icons.set(src,[]);icons.get(src).push(image);
 }
 panel.replaceChildren();
 const p=window.ReviewPaging?.patient()||reviewData?.patients.find(patient=>patient.mrn===reviewPatient);
 if(!p){panel.append(empty("選擇左側病人檢閱 SOAP。"));return;}
 window.FileCompare?.context(account,p.mrn,window.ClinicalUI?.patientName?.(p.name)??p.name);
 const autoTags=new Map(),searchTargets=[],recordSections=[];
 for(const record of p.records||[]){
  const signature=JSON.stringify(record),previous=previousRecords.get(record.id);
  const reusable=previous?._reviewRecord?.signature===signature;
  const section=reusable?previous:node("section",undefined,"soap-record"),soap=reusable?previous._reviewRecord.soap:soapNode(record);
  if(!reusable){section.dataset.recordId=record.id;section._reviewRecord={signature,soap};}
  const marks=new Map(),categories=new Map();
  for(const target of soap.querySelectorAll("[data-tag-categories]")){
   for(const index of JSON.parse(target.dataset.tagMatches||"[]"))if(!marks.has(index))marks.set(index,target);
   for(const category of JSON.parse(target.dataset.tagCategories))if(!categories.has(category))categories.set(category,target);
  }
  for(const [index,tag] of (record.matches||[]).entries()){
   // Each OP has its own timing and evidence, even in a single note.
   const plan=tag.surgery?.scheduled_time!==undefined;
   const key=plan?tag:tag.category;
   const target=marks.get(index)||(!plan&&categories.get(tag.category));
   if(!autoTags.has(key)||(!autoTags.get(key).target&&target))autoTags.set(key,{tag,target,plan});
  }
  if(!reusable)section.append(node("h3",record.date+" · "+record.section),node("p",[record.doctor,record.case_no,record.cached?"沿用本機版本":"已保存"].filter(Boolean).join(" · "),"caption"));
  for(const mark of soap.querySelectorAll(".soap-original mark[data-search-hit], .soap-view > .soap mark[data-search-hit]")){
   searchTargets.push({mark,date:record.date,hit:mark.textContent.trim().replace(/\s+/g," ").slice(0,24)||"命中內容"});
  }
  if(!reusable)section.append(soap);recordSections.push(section);
 }
 const name=node("div",undefined,"detail-meta review-identity-line"),demographics=node("div",undefined,"review-demographics");
 const mrn=ClinicalUI.mrnBadge(p.mrn,message=>say(message));
 demographics.append(mrn,ClinicalUI.ageBadge(p,{highlightBelow:55}),node("span","性別 "+(p.sex||"未提供"),"muted review-sex"));
 const noteControl=window.ReviewNotesUI.control(p);
 const displayName=(window.ClinicalUI?.patientName?.(p.name)??p.name)||"姓名未提供";
 const copyName=ClinicalUI.copyButton(patientClipboardRow(p),{label:"刀表資料",text:displayName,className:"review-name-copy",announce:message=>say(message)});
 copyName.title="點擊複製病歷號、姓名與手機（Tab 分隔）";
 copyName.setAttribute("aria-label","複製刀表資料："+displayName);
 const heading=node("h2");heading.append(copyName);name.append(heading,demographics);panel.append(name);
 const contactRows=[...(p.national_id?[["身分證",p.national_id]]:[]),...patientContactRows(p)];
 if(contactRows.length){
  const contacts=node("div",undefined,"review-contact-info");
  for(const [label,value] of contactRows){
   const badge=ClinicalUI.copyButton(value,{label,text:label+" "+value,announce:message=>say(message)});
   badge.setAttribute("aria-label","複製"+label+" "+value);contacts.append(badge);
  }
  name.append(contacts);
 }
 const dataInfo=reviewDataInfo(p);if(previousInfoOpen&&dataInfo.tagName.toLowerCase()==="details")dataInfo.open=true;panel.append(dataInfo);if(window.ReviewPaging?.active())panel.append(window.ReviewPaging.positionNotice());
 const controls=node("div",undefined,"review-controls"),shortcuts=node("div",undefined,"detail-shortcuts");
 shortcuts.append(btn("該次數值類報告",()=>window.ReviewHistoryUI.openCurrent("case_numeric",p.mrn,p.records)),
  btn("歷年數值類報告",()=>window.ReviewHistoryUI.open("numeric",p.mrn)),
  btn("該次醫囑清單",()=>window.ReviewHistoryUI.openCurrent("case_orders",p.mrn,p.records)),
  btn("歷年醫囑清單",()=>window.ReviewHistoryUI.open("orders",p.mrn)),
  btn("該次掃描病歷",()=>window.ReviewHistoryUI.openCurrent("case_scans",p.mrn,p.records)),
  btn("歷年掃描病歷",()=>window.ReviewHistoryUI.open("scans",p.mrn)),
  btn("歷次就診",()=>window.ReviewHistoryUI.open("visits",p.mrn)),
  btn("掛號紀錄",()=>extension("registrations",p.mrn)),btn("加入／移除 tag",()=>openPatientTags([p.mrn])),
  noteControl.button);
 const send=btn("送至進階工具",()=>window.ReviewHandoff.open(p));send.disabled=!!root.read_only;
 const profile=btn("病人基本資料",()=>extension("profile",p.mrn));
 profile.title="查看已保存的基本資料；尚未查詢時，連線取得身分證、電話與聯絡人。";
 shortcuts.append(profile,send);
 const divider=node("span",undefined,"review-control-divider");divider.setAttribute("role","separator");divider.setAttribute("aria-orientation","vertical");
 const index=reviewData.patients.indexOf(p),nav=node("div",undefined,"detail-actions");
 for(const [label,d] of [["上一位",-1],["下一位",1]]){const paged=window.ReviewPaging?.active(),next=reviewData.patients[index+d],button=btn(label,()=>paged?window.ReviewPaging.move(d):selectReviewPatient(next.mrn));button.dataset.reviewMove=String(d);button.disabled=paged?!window.ReviewPaging.nav(d):!next;nav.append(button);}
 const reload=btn("重新抓取此病人",()=>window.ToolWorkspace.refreshPatient(p.mrn));
 reload.disabled=root.read_only||!work?.online||!["completed","partial"].includes(reviewData.task.status);
 reload.title="維持此份檢閱的科別、SOAP 模式與截至日，只更新此病人的就診索引及 SOAP。";
 controls.append(shortcuts,divider,nav,reload);
 // Keep loaded image nodes while rebuilding patient-specific action handlers.
 for(const image of controls.querySelectorAll(".review-icon")){
  const previous=icons.get(image.getAttribute("src"))?.shift();if(previous)image.replaceWith(previous);
 }
 panel.append(controls,noteControl.panel);
 const summary=node("div",undefined,"review-tag-summary");
 if(autoTags.size){
  const group=node("div",undefined,"review-tag-group review-tag-section"),items=node("span",undefined,"review-tag-items");group.append(node("strong","自動 TAG"),items);
  for(const {tag,target,plan} of autoTags.values()){
   const badge=btn("",()=>SOAPView.reveal(target),"badge tag-evidence");
   badge.append(node("span",tag.category_name||tag.category),node("small",tag.keyword,"tag-keyword"));
   let info="";
   if(plan){
    info=reviewSurgeryLabel(tag);
    badge.append(node("span",info,"tag-surgery-time"));
   }
   badge.setAttribute("aria-label",`${tag.category_name||tag.category}：定位到 ${tag.keyword}${info?" "+info:""} 的 SOAP 依據`);
   badge.title=target?"跳到 SOAP 依據":"此 TAG 的依據尚無法定位";badge.disabled=!target;items.append(badge);
  }
  summary.append(group);
 }
 if(p.manual_tags?.length){const group=node("div",undefined,"review-tag-group review-tag-section"),items=badges(p.manual_tags);items.className="review-tag-items";group.append(node("strong","手動 TAG"),items);summary.append(group);}
 if(searchTargets.length){
  const group=node("div",undefined,"review-tag-group review-search-group");group.append(node("strong","搜尋命中"));
  const choices=node("span",undefined,"review-search-choices"),moreChoices=node("span",undefined,"review-search-choices");
  searchTargets.forEach(({mark,date,hit},index)=>{
   const label=`${date} · 第 ${index+1} 處 · ${hit}`,badge=btn(hit,()=>SOAPView.reveal(mark),"badge search-evidence");
   badge.title="跳到 "+label;badge.setAttribute("aria-label","跳到搜尋命中："+label);
   (index<6?choices:moreChoices).append(badge);
  });
  group.append(choices);
  if(searchTargets.length>6){const more=node("details",undefined,"review-search-more");more.append(node("summary",`顯示其餘 ${searchTargets.length-6} 處`),moreChoices);group.append(more);}
  summary.append(group);
 }
 if(summary.childElementCount)panel.append(summary);
 if(!work?.eye_offline&&["error","partial","forbidden"].includes(p.status)&&!inProgress.has(reviewData.task.status))panel.append(btn("重試此病人",async()=>{await api("/tasks/start",{resume:currentReview,retry_only:[p.mrn]});await loadReview();}));
 if(p.message)panel.append(node("p",p.message,"attempts"));
 if(p.attempts?.some(a=>a.status!=="ready")){const d=node("details",undefined,"attempts"),list=node("ul");d.append(node("summary","較新紀錄／未取得項目"));for(const a of p.attempts.filter(a=>a.status!=="ready"))list.append(node("li",`${a.date} · ${a.case_no} · ${a.status==="empty"?"SOAP 空白":labels[a.status]||a.status} ${a.message||""}`));d.append(list);panel.append(d);}
 panel.append(...recordSections);
 if(!recordSections.length)panel.append(empty(labels[p.status]||"尚未取得 SOAP"));
}
async function showDiagnostics(values){
 const result=await api("/reviews/diagnostics",values);
 if(result.task&&!inProgress.has(result.task.status)&&Number.isFinite(Date.parse(result.task.finished_at)))JobProgress.publish(result.task,account);
 $("#dataTitle").textContent="DEBUG 資訊"+(result.task?.analysis_name?" · "+result.task.analysis_name:"");
 const content=$("#dataContent"),text=JSON.stringify(result,null,2);content.replaceChildren(node("p","SDK 互動與解析失敗證據保存在目前資料庫。新版保留失敗頁面的原始回應及醫療資料值，可用於重現 SDK 問題。","caption"));
 content.append(btn("匯出 DEBUG JSON",()=>{const url=URL.createObjectURL(new Blob([text],{type:"application/json;charset=utf-8"})),a=node("a");a.href=url;a.download="VGHKS-debug-"+(values.mrn||values.task_id||values.session_id)+".json";document.body.append(a);a.click();a.remove();setTimeout(()=>URL.revokeObjectURL(url),1000);}));
 const bundle=node("a","下載完整 DEBUG ZIP","diagnostic-download");bundle.href=window.LocalSession.resourceURL("/api/accounts/"+account+"/reviews/diagnostics/export?"+new URLSearchParams(values));bundle.download="VGHKS-debug.zip";content.append(bundle);
 if(result.task)content.append(node("p",[result.task.analysis_name||result.task.name,labels[result.task.status]||result.task.status,result.task.message].filter(Boolean).join(" · "),"diagnostic-task"));
 const encodingRows=(result.sdk_events||[]).flatMap(event=>{
  const notice=event.assessment?.text_encoding;
  if(!notice)return [];
  const source=event.service+"."+event.method;
  const codec=[notice.decoded_with,notice.http_charset&&"HTTP "+notice.http_charset,
   notice.meta_charset&&"HTML "+notice.meta_charset].filter(Boolean).join(" · ")||"未記錄";
  const rows=(notice.private_use_characters||[]).map(char=>[source,codec,char.code_point,char.windows_cp950||"—"]);
  if(notice.replacement_character)rows.push([source,codec,"U+FFFD（替代字元）","—"]);
  return rows;
 });
 if(encodingRows.length)content.append(node("h3","文字編碼提示"),node("p","Windows CP950 欄由碼位換算。請用院方字表核對造字的正字。","caption"),
  table(["SDK 來源","解碼與宣告","Unicode 碼位","Windows CP950 對應"],encodingRows));
 if(result.failures?.length){
  content.append(node("h3",`失敗原因（${result.failures.length} 次讀取）`));
  if(result.task?.status==="completed")content.append(node("p","任務已完成；下列為保留的歷次錯誤，不表示目前仍有未完成資料。","caption"));
  else if(result.failures.every(item=>item.phase==="orders.get_order_history"))content.append(node("p","錯誤發生在歷年醫囑索引查詢；次數不代表缺少的報告或附件份數。","diagnostic-impact"));
  for(const failure of result.failures)content.append(diagnosticFailure(failure));
 }
 if(result.sdk_events?.length){const availability={AVAILABLE:"有資料",EMPTY:"合法空結果",NOT_FOUND:"查無資料",NOT_EXECUTED:"尚未執行",ATTACHMENT_ONLY:"只有附件",METADATA_ONLY:"只有索引資訊",BINARY_AVAILABLE:"已下載檔案",UNKNOWN:"未確認資料狀態"};content.append(node("h3","SDK 互動"),table(["時間","服務／動作","結果","資料狀態","錯誤"],result.sdk_events.map(event=>[time(event.occurred_at),event.service+"."+event.method,({ok:"完成",empty:"查無資料",partial:"部分解析",error:"ERROR"})[event.status]||event.status,availability[event.assessment?.availability]||"未記錄",[event.error_code,event.message].filter(Boolean).join(" · ")||event.assessment?.issues?.map(issue=>issue.code).join(" · ")||"—"])));}
 else content.append(empty("此紀錄尚無逐次 SDK 互動摘要；舊版紀錄可能只有任務與錯誤資訊。"));
 if(result.saved_attempts?.length)content.append(node("h3",result.task?.status==="completed"?"歷次未完成項目":"未完成項目"),table(["病歷號","查詢階段／範圍","錯誤碼","訊息"],result.saved_attempts.map(item=>[item.mrn||"—",item.label||item.query?.label||item.stage||"未記錄",item.code||item.status||"—",item.message||"—"])));
 if(result.items?.length){const details=node("details",undefined,"diagnostic-technical"),summary=node("summary",`完整錯誤紀錄（顯示 ${result.items.length} / ${result.total}）`);details.append(summary,node("pre",JSON.stringify(result.items,null,2)));content.append(details);}
 else if(!result.saved_attempts?.length&&!result.sdk_events?.some(event=>event.status==="error"))content.append(node("p","此紀錄沒有保存的 ERROR。","caption"));
 dialog("dataDialog");
 $("#dataDialog").dataset.view="diagnostics";
}
function diagnosticFailure(failure){
 const card=node("section",undefined,"diagnostic-failure"),heading=node("div",undefined,"diagnostic-heading");
 heading.append(node("h4",failure.label),node("code",failure.code||"未記錄錯誤碼"));
 if(failure.recovered)heading.append(node("span","已恢復","badge"));
 card.append(heading,node("p",failure.reason,"diagnostic-reason"),node("p",failure.impact,"diagnostic-impact"),node("p","處理方式："+failure.next_step));
 if(failure.detail_note)card.append(node("p",failure.detail_note,"caption"));
 const facts=[failure.mrn&&"病歷號 "+failure.mrn,time(failure.recorded_at),failure.query?.lookback_days&&"範圍：最近 "+failure.query.lookback_days+" 天",failure.sdk_version&&"SDK "+failure.sdk_version,failure.app_version&&"EXE "+failure.app_version].filter(Boolean);
 if(facts.length)card.append(node("p",facts.join(" · "),"caption"));
 const technical=node("details",undefined,"diagnostic-technical"),rows=[["SDK 動作",failure.phase||"未記錄"],["錯誤類別",({PARSE:"解析失敗",NETWORK:"連線失敗",HTTP:"HTTP 錯誤",AUTHENTICATION:"登入／授權失敗"})[failure.category]||failure.category||"未記錄"],["HTTP 狀態",failure.http_status==null?"未記錄":String(failure.http_status)],["端點",failure.endpoint_path||"未記錄"],["此請求的嘗試次序",failure.attempt==null?"未記錄":String(failure.attempt)]];
 const location=failure.location,parser=failure.parser_context;
 if(failure.root_cause?.code&&failure.root_cause.code!==failure.code)rows.push(["底層原因",failure.root_cause.code+" · "+failure.root_cause.category]);
 if(failure.error_phase)rows.push(["失敗階段",failure.error_phase]);
 rows.push(["安全重試",failure.retry_safe===true?"可重做此讀取":failure.retry_safe===false?"不可自動重送整段操作":"未確認"],["SDK 建議重試",failure.retry_recommended?"是":"否"]);
 if(location?.file)rows.push(["解析位置",`${location.file} · ${location.function} · 第 ${location.line} 行`]);
 if(parser?.variable)rows.push(["指定欄位",parser.variable+(parser.assignment_operator?" "+parser.assignment_operator:"")]);
 if(parser?.expression_shape)rows.push(["語法結構摘要",parser.expression_shape]);
 if(parser?.expression)rows.push([parser.expression_truncated?"出錯表達式（前 64 KB；完整頁面在 ZIP）":"出錯表達式（保留資料值）",parser.expression]);
 const evidence=failure.transport?.evidence;
 if(evidence?.files?.length)rows.push(["原始回應",evidence.files.map(file=>file.name+" · "+file.size_bytes+" bytes").join("；")+"（下載完整 DEBUG ZIP）"]);
 if(failure.transport?.capture_error)rows.push(["原始回應保存",failure.transport.capture_error+"；請檢查資料夾權限或磁碟空間"]);
 if(parser?.expression_sha256)rows.push(["語法來源摘要",parser.expression_sha256]);
 technical.append(node("summary","技術細節"),table(["欄位","內容"],rows));card.append(technical);
 return card;
}
async function extension(kind,mrn,recordId="",force=false){
 window.ReviewHistoryUI?.dismiss();extensionTask="";
 const context={kind,mrn,record_id:recordId,...(page==="review"&&currentReview?{review_task_id:currentReview}:{})};
 const revision=epoch,current=()=>revision===epoch&&extensionContext===context&&$("#dataDialog").open;
 $("#dataTitle").textContent={numeric:"本次數值報告",profile:"病人基本資料"}[kind]||"掛號紀錄";
 $("#dataContent").replaceChildren(ClinicalUI.loading("正在讀取已保存資料…"));dialog("dataDialog");extensionContext=context;setPatientDialogContext("dataDialog",mrn);
 if(kind==="registrations"){$("#dataDialog").dataset.view="registrations";registrationRefresh(context,true);}
 let data;
 try{({data}=await api("/extensions/read",context));}
 catch(error){if(current()&&kind==="registrations"){registrationRefresh(context);$("#dataContent").replaceChildren(empty("無法讀取已保存掛號紀錄，可按更新重試。"));}throw error;}
 if(!current())return;
 if(data)renderExtension(data,kind);
 if(kind==="profile"&&data?.basic_info_at&&!force)return;
 if(!work.online||root.read_only){
  if(!data)$("#dataContent").replaceChildren(empty(root.read_only?"沒有已保存資料；唯讀資料庫無法查詢。":"沒有已保存資料，請登入後再查詢。"));
  if(kind==="registrations")registrationRefresh(context);
  return;
 }
 if(kind==="registrations")registrationRefresh(context,true);
 if(kind==="profile"){
  const content=$("#dataContent");if(!data)content.replaceChildren();
  for(const button of content.querySelectorAll("button"))button.disabled=true;
  content.append(ClinicalUI.loading("正在取得病人基本資料…"));
 }
 try{
  const task=await api("/tasks/start",{...context,force});if(!current())return;
  extensionTask=task.task_id;await showExtensionTask(extensionTask,kind,false);
 }catch(error){
  if(current()&&kind==="registrations"){
   if(data)renderExtension(data,kind);else{$("#dataContent").replaceChildren(empty("未取得掛號紀錄，可按更新重試。"));registrationRefresh(context);}
  }
  if(current()&&kind==="profile"){
   if(data)renderExtension(data,kind);else $("#dataContent").replaceChildren(empty("未取得基本資料，可關閉後重新查詢。"));
  }
  throw error;
 }
}
async function showExtensionTask(id,kind,open=true){
 if(open){
  window.ReviewHistoryUI?.dismiss();
  $("#dataTitle").textContent={numeric:"本次數值報告",profile:"病人基本資料"}[kind]||"掛號紀錄";
  $("#dataContent").replaceChildren(ClinicalUI.loading("正在讀取已保存資料…"));dialog("dataDialog");extensionTask=id;extensionContext={kind};
  if(kind==="registrations"){$("#dataDialog").dataset.view="registrations";registrationRefresh(extensionContext,true);}
 }
 const previous=extensionContext,revision=epoch;
 const current=()=>revision===epoch&&extensionTask===id&&extensionContext===previous&&$("#dataDialog").open;
 let task;
 try{
  task=await api("/tasks/detail?summary=1&id="+encodeURIComponent(id));if(!current())return;
  if(!inProgress.has(task.status))task=await api("/tasks/detail?id="+encodeURIComponent(id));
 }catch(error){if(current()&&kind==="registrations"){registrationRefresh(previous);if($("#dataContent").querySelector(".clinical-loading"))$("#dataContent").replaceChildren(empty("掛號紀錄暫時無法讀取，可按更新重試。"));}throw error;}
 if(!current())return;extensionTask=id;
 extensionContext={kind:kind||task.kind,mrn:task.mrn,record_id:task.record_id||"",...(task.review_task_id?{review_task_id:task.review_task_id}:{})};
 if(open){$("#dataTitle").textContent=task.name;setPatientDialogContext("dataDialog",task.mrn);}
 if(task.items?.length)renderExtension(task.items[0],kind||task.kind,{loading:inProgress.has(task.status)});
 else $("#dataContent").replaceChildren(inProgress.has(task.status)?ClinicalUI.loading(task.message||"正在取得資料…"):node("p",task.message||labels[task.status],"muted"));
 if((kind||task.kind)==="registrations")registrationRefresh(extensionContext,inProgress.has(task.status));
 JobProgress.publish(task);
 if(!inProgress.has(task.status)){
  extensionTask="";
  if(["registrations","profile"].includes(kind||task.kind)&&page==="review"&&currentReview){await window.ReviewNotesUI.load(currentReview,{force:true});await loadReview();}
 }
}
function registrationRefresh(context,busy=false){
 const area=$("#dataDialogActions");if(!area)return;
 const revision=epoch,button=btn("更新掛號紀錄",()=>{
  if(revision!==epoch||extensionContext!==context||!context?.mrn||!$("#dataDialog").open||root.read_only||!work?.online||busy)return;
  return extension("registrations",context.mrn,context.record_id||"",true);
 });
 setIcon(button,"refresh","更新掛號紀錄");button.classList.add("data-dialog-refresh","dialog-header-control");
 button.disabled=busy||!!root.read_only||!work?.online||!context?.mrn;
 button.setAttribute("aria-busy",String(busy));area.replaceChildren(button);
}
const eyeNumericPatterns=[/(?<![a-z0-9])va(?![a-z0-9])/i,/(?<![a-z0-9])vacc(?![a-z0-9])/i,/驗光\s*-\s*散瞳前/i,/(?<![a-z0-9])iop\s*-\s*pneumo(?![a-z0-9])/i,/(?<![a-z0-9])endothelial\s+no(?![a-z0-9])/i,/(?<![a-z0-9])km(?![a-z0-9])/i,/(?<![a-z0-9])iop\s*-\s*recheck(?![a-z0-9])/i,/驗光\s*-\s*散瞳後/i,/配鏡/,/(?<![a-z0-9])cct(?![a-z0-9])/i,/(?<![a-z0-9])acd(?![a-z0-9])/i,/(?<![a-z0-9])lt(?![a-z0-9])/i,/(?<![a-z0-9])axl(?![a-z0-9])/i,/(?<![a-z0-9])basic\s+schirmer(?![a-z0-9])/i,/(?<![a-z0-9])ishihara(?![a-z0-9])/i];
function eyeNumericRank(t){const rank=text=>eyeNumericPatterns.findIndex(pattern=>pattern.test(String(text).normalize("NFKC").replace(/[–－−]/g,"-")));const title=rank(t.title||t.name||"");if(title>=0)return title;const headers=rank([...(t.headers||[]),...(t.column_paths||[]).flat()].join(" "));return headers<0?eyeNumericPatterns.length:headers;}
function appendNumericTables(c,tables){for(const {table:t} of tables.map((table,index)=>({table,index})).sort((a,b)=>eyeNumericRank(a.table)-eyeNumericRank(b.table)||a.index-b.index)){
  const rows=t.rows||[],paths=t.column_paths||[],legacy=t.headers||[],width=Math.max(0,...rows.map(row=>row.length));
  const aligned=paths.length===width&&rows.every(row=>row.length===width);
  const oldAligned=!paths.length&&!t.header_rows?.length&&legacy.length===width&&rows.every(row=>row.length===width);
  const headers=aligned?paths.map(path=>path.filter(Boolean).join(" / ")||"—"):oldAligned?legacy:Array.from({length:width},(_,i)=>"欄 "+(i+1));
  const itemColumn=headers.findIndex(header=>/^(?:item|test|項目|檢查項目|名稱)$/i.test(String(header).trim()));
  const formatted=rows.map(row=>row.map((value,index)=>CataractNumeric.labelledText(
   aligned||oldAligned?CataractNumeric.displayValue(value,t.title||t.name||"",itemColumn>=0&&index!==itemColumn?[headers[index],row[itemColumn]].join(" / "):headers[index]):value)));
  const numericTable=table(headers,formatted);
  for(const th of numericTable.querySelectorAll("th"))th.replaceChildren(CataractNumeric.labelledText(th.textContent));
  c.append(node("h3",t.title||t.name||"數值報告"),numericTable);
  if(!aligned&&!oldAligned)c.append(node("p","表頭無法安全對應欄位，以下僅依原始欄位順序顯示。","caption"));
  if(t.header_rows?.length)c.append(node("p","來源表頭："+t.header_rows.map(parts=>parts.join(" / ")).join("；"),"caption"));
  if(t.parsing_issues?.length)c.append(node("p","來源解析提示："+t.parsing_issues.join("、"),"caption"));
 }if(!tables.length)c.append(empty("沒有可顯示的數值表。"));}
function renderExtension(data,kind,{loading=false}={}){const c=$("#dataContent");c.replaceChildren(node("p",`${data.cached?"本機資料 · ":""}最後取得 ${time(kind==="profile"?data.basic_info_at||data.updated_at:data.updated_at)}`,"caption"));$("#dataDialogActions")?.replaceChildren();if(kind==="registrations")registrationRefresh(extensionContext,loading);else{const update=btn("更新資料",()=>extension(kind,extensionContext.mrn,extensionContext.record_id,true));update.disabled=!!root.read_only||!work?.online;c.append(update);}if(data.status==="deleted"){c.append(empty("資料已刪除。"));return;}
 if(kind==="profile"){
  c.append(table(["欄位","資料"],[["姓名",(window.ClinicalUI?.patientName?.(data.name)??data.name)||"未提供"],["病歷號",data.mrn],
   ["身分證",data.national_id||(data.basic_info_at?"院方未提供":"尚未查詢")],["生日",data.birthday||"未提供"],
   ["性別",data.sex||"未提供"],...patientContactRows(data),["聯絡人",data.contact||"未提供"]]));
  if(!patientContactRows(data).length)c.append(node("p","院方未提供連絡電話。","caption"));
  c.append(node("p",data.basic_info_at?"已保存的基本資料可離線檢閱；按「更新資料」重新向院內查詢。":"目前為先前核對時取得的資料；身分證與完整基本資料需另行查詢。","caption"));
 }
 else if(kind==="numeric")appendNumericTables(c,data.payload?.tables||[]);
 else{$("#dataDialog").dataset.view="registrations";window.RegistrationHistoryUI.append(c,data,root.today);}

}
const libraryFilters=()=>({q:$("#libraryQuery").value,tag:$("#libraryTag").value,start:$("#libraryStart").value,end:$("#libraryEnd").value,task_id:$("#libraryTask").value});
async function loadLibrary(){if(window.LibraryDataUI?.mode!==undefined&&window.LibraryDataUI.mode!=="soap")return window.LibraryDataUI.load();const seq=++searchSequence;const result=await api("/library/search",{...libraryFilters(),offset:libraryPage*40,limit:40});if(seq!==searchSequence)return;libraryData=result;$("#librarySummary").textContent=`${result.patients} 位病人 · ${result.total} 筆就診`+(result.scope_issue_count?` · ${result.scope_issue_count} 份病歷的 tag 判定不完整`:"");
 fillSelect($("#libraryTask"),(work.tasks||[]).filter(t=>t.kind==="review").map(t=>({id:t.id,name:t.name+" · "+time(t.created_at)})),"所有任務");
 const c=$("#libraryRecords");c.replaceChildren(...result.records.map(libraryRow));
 if(!result.records.length)c.append(empty("沒有符合的已保存病歷。"));
 paginate($("#libraryPagination"),libraryPage,result.total,async n=>{libraryPage=n;await loadLibrary();});
}
function libraryRow(record){
 const row=node("article",undefined,"library-record"),select=node("label",undefined,"library-record-selection");
 select.append(check("選取病歷 "+record.mrn+" "+record.date,librarySelected.has(record.id),value=>{
  if(value)librarySelected.add(record.id);else librarySelected.delete(record.id);
  row.classList.toggle("is-selected",value);
 }));
 row.classList.toggle("is-selected",librarySelected.has(record.id));
 const open=node("button",undefined,"library-record-open"),heading=node("span",undefined,"library-record-heading");
 open.type="button";open.dataset.recordId=record.id;open.setAttribute("aria-haspopup","dialog");
 open.setAttribute("aria-controls","librarySoapDialog");
 const displayName=(window.ClinicalUI?.patientName?.(record.name)??record.name)||"姓名未提供";
 open.setAttribute("aria-label",`檢閱 SOAP：${displayName}，${record.mrn}，${record.date}，${record.section||record.section_code||"科別未提供"}`);
 heading.append(node("strong",displayName,"library-record-name"),node("span",record.mrn,"library-record-mrn"),node("span",record.date,"library-record-date"),node("span",record.section||record.section_code||"科別未提供","library-record-department"));
 const tags=node("span",undefined,"library-record-tags");tags.append(badges(record.matches),badges(record.manual_tags,true));
 if(record.tag_scope_issues?.length)tags.append(node("span","tag 待判定","badge"));
 heading.append(tags);open.append(heading);
 const preview=node("span",undefined,"library-record-preview");
 for(const part of record.ap_preview||[]){
  const line=node("span",undefined,"library-ap-line");
  line.append(node("strong",part.label+" "),document.createTextNode(part.empty?"（空白）":part.text.replace(/\s+/g," ")));
  preview.append(line);
 }
 if(!preview.childElementCount)preview.append(node("span","未提供可辨識的 A／P 分段","library-ap-unknown"));
 open.append(preview);open.addEventListener("click",()=>openRecord(record.id,open));
 row.append(select,open);return row;
}
async function openRecord(id,opener){
 const revision=++libraryRecordSequence,d=$("#librarySoapDialog"),c=$("#librarySoapContent");
 libraryReturnFocus={control:opener,id,epoch};$("#librarySoapTitle").textContent="SOAP";
 c.replaceChildren(node("p","正在讀取…","muted"));dialog("librarySoapDialog");
 try{
  const record=await api("/library/record",{id});
  if(revision!==libraryRecordSequence||!d.open)return;
  $("#librarySoapTitle").textContent=((window.ClinicalUI?.patientName?.(record.name)??record.name)||"姓名未提供")+" · "+record.mrn+" · "+record.date+" · "+(record.section||record.section_code||"科別未提供");
  const meta=node("div",undefined,"library-soap-meta");
  meta.append(badges(record.matches),badges(record.manual_tags,true),btn("加入／移除 tag",()=>openPatientTags([record.mrn])));
  c.replaceChildren(meta,soapNode(record));
  if(record.versions?.length>1){
   const versions=node("details");versions.append(node("summary",record.versions.length+" 個內容版本"));
   for(const version of record.versions)versions.append(node("h3",time(version.saved_at)),soapNode(version));
   c.append(versions);
  }
 }catch(error){if(error.name!=="AbortError"&&revision===libraryRecordSequence&&d.open)c.replaceChildren(node("p",error.message||"病歷讀取失敗。","error"));}
}
const librarySoapDialog=$("#librarySoapDialog");
librarySoapDialog.addEventListener("close",()=>{
 libraryRecordSequence++;$("#librarySoapContent").replaceChildren();
 const focus=libraryReturnFocus;libraryReturnFocus=null;
 if(focus?.epoch===epoch){
  const control=$$(".library-record-open").find(button=>button.dataset.recordId===focus.id)||focus.control;
  if(control?.isConnected)control.focus({preventScroll:true});
 }
});
const tagFilters=()=>({q:$("#tagQuery").value,tag:$("#tagFilter").value,source:$("#tagSource").value});
async function loadTags(){const data=await api("/patient-tags/search",{...tagFilters(),offset:tagPage*40,limit:40});$("#tagSummary").textContent=data.total+" 位病人 · 相同病歷號合併";$("#tagPatients").replaceChildren(table(["病人／病歷號","SOAP 自動 tag","手動 tag","操作"],data.patients.map(p=>[patientName(p),badges(p.auto_tags),badges(p.manual_tags,true),btn("編輯 tag",()=>openPatientTags([p.mrn]))])));paginate($("#tagPagination"),tagPage,data.total,async n=>{tagPage=n;await loadTags();});}
function openPatientTags(mrns=[]){const unique=[...new Set(mrns)];$("#tagMRNs").value=unique.join("\n");$("#newTagName").value="";$("#tagChoices").replaceChildren(...(work.categories||[]).map(t=>{const label=node("label",undefined,"check"),input=check("tag "+t.name,false,()=>{});input.value=t.id;label.append(input,node("span",t.name));return label;}));setPatientDialogContext("patientTagDialog",unique.length===1?unique[0]:"");dialog("patientTagDialog");}
function tagRuleRow(tag={id:crypto.randomUUID().replaceAll("-",""),name:"",keywords:[],parser:"none",scope:"all"}){
 const row=node("div",undefined,"rule-row");row.dataset.id=tag.id;row.dataset.parser=tag.parser||"none";
 const name=node("label","tag 名稱"),input=node("input");input.name="tag-name";input.value=tag.name;input.required=true;input.maxLength=40;name.append(input);
 const terms=node("label","自動辨識關鍵字（選填）"),area=node("textarea");area.value=tag.keywords.join("\n");area.rows=2;terms.append(area);
 const scope=node("fieldset",undefined,"choice-field tag-scope"),options=node("div",undefined,"choice-options");scope.append(node("legend","辨識範圍"));
 for(const [value,label] of [["all","全文"],["s","S"],["o","O"],["ap","A+P"],["medications","藥囑"],["orders","醫囑"]]){
  const item=node("label"),radio=node("input");radio.type="radio";radio.name="tag-scope-"+tag.id;radio.value=value;radio.checked=value===(tag.scope||"all");item.append(radio,node("span",label));options.append(item);
 }
 scope.append(options);row.append(name,terms,btn("移除",()=>row.remove(),"quiet"),scope);return row;
}
function openRules(){window.ToolWorkspace?.beginSettings();$("#ruleTags").replaceChildren(...work.categories.map(tagRuleRow));$("#tagSettingsSummary").textContent=work.categories.map(t=>t.name).join("、");dialog("rulesDialog");}


window.WorkspaceSidebar($,()=>JSON.stringify([account,epoch,page,currentReview,reviewPatient]));

$("#loginAccount").addEventListener("change",()=>loginFields($("#loginAccount").value));
window.AccountSwitcher.init({
 onSwitch:key=>act(()=>activateAccount(key),null),onLogin:key=>act(()=>selectSavedLogin(key),null),
 onOffline:key=>act(()=>offlineAccount(key),null),onNew:()=>act(addWorkspaceAccount,null),
 onOptions:key=>{if(!accountTransition){loginFields(key);$("#loginPassword").focus();}},
 onOpen:()=>act(async()=>{const revision=epoch,context=root.context,next=await ra("/bootstrap");if(revision!==epoch||accountTransition||next.context!==context)return;root=next;renderAccounts();},null),
});
$("#loginForm").addEventListener("submit",e=>{e.preventDefault();login($("#loginAccount").value);});
$("#offlineButton").addEventListener("click",()=>act(()=>offlineAccount($("#loginAccount").value),null));
$("#forgetPassword").addEventListener("click",()=>act(async()=>{const id=$("#loginAccount").value;await ra("/accounts/forget",{id});root=await ra("/bootstrap");renderAccounts();loginFields(id);say("已移除資料庫保存的密碼。");}));
for(const b of $$("[data-page]"))b.addEventListener("click",()=>act(()=>navigate(b.dataset.page)));
$("#reviewPatientsToggle").addEventListener("click",toggleReviewPatients);
for(const b of $$("[data-close]"))b.addEventListener("click",()=>$("#"+b.dataset.close).close());
$("#logout").addEventListener("click",()=>act(async()=>{
 if(accountTransition)return;accountTransition=true;window.AccountSwitcher.busy(account,"正在登出…");
 try{const key=account;await prepareAccountLeave();if(!root.read_only){await ra("/accounts/logout",{id:key});const selected=root.accounts.find(value=>value.id===key);if(selected)selected.online=false;}showEntry(key,false);}
 finally{accountTransition=false;window.AccountSwitcher.busy();applyReadonly();}
},null));
$("#reconnect").addEventListener("click",()=>openReconnect());
$("#reconnectDialog").addEventListener("close",()=>{reconnectRevision++;reconnectTask=reconnectTarget="";$("#reconnectPassword").value="";});
$("#reconnectForm").addEventListener("submit",event=>{event.preventDefault();if(accountTransition)return;const button=event.submitter;button.disabled=true;$("#reconnectError").hidden=true;const affected=reconnectTask,target=reconnectTarget||account;const password=$("#reconnectPassword").value,attempt=reconnectRevision,revision=epoch,context=root.context;
 accountTransition=true;window.AccountSwitcher.busy(target,"正在重新連線…");
 (async()=>{try{
  if(target!==account)await prepareAccountLeave();
  if(attempt!==reconnectRevision||revision!==epoch||context!==root.context)return;
  await ra("/accounts/login",{id:target,password,remember:$("#reconnectRemember").checked});
  if(attempt!==reconnectRevision||revision!==epoch||context!==root.context)return;
  const next=await ra("/bootstrap");if(attempt!==reconnectRevision||revision!==epoch||next.context!==context)return;
  reconnectAttempts.delete(target);root=next;renderAccounts();$("#reconnectDialog").close();
  if(target!==account){await enter(target);say("已切換並連線至所選帳號。");return;}
  await refresh();
  const task=work.tasks.find(item=>item.id===affected);
  if(task&&["paused","failed"].includes(task.status))await api("/tasks/start",{resume:affected});
  await refresh();say("院內系統已重新連線。已保存的畫面與任務保留。");
 }catch(error){if(attempt===reconnectRevision&&context===root.context){$("#reconnectError").textContent=error.message||"重新連線失敗。";$("#reconnectError").hidden=false;}}
 finally{accountTransition=false;window.AccountSwitcher.busy();button.disabled=false;applyReadonly();}})();
});
for(const button of [$("#exit"),$("#entryExit")])button.addEventListener("click",()=>act(async()=>{
 if(!root)return;
 if(account){
  if(!await window.ReviewNotesUI.flushAll())throw new Error("有備註尚未儲存，請重試後再結束程式。");
  await flushCataractReviews("結束程式");
  clearTimeout(draftTimer);if(!root.read_only)await api("/draft/save",draftValue());
 }
 await ra("/shutdown",{});stopped=true;document.body.replaceChildren(empty("VGHKS-bot 已結束，資料與任務進度已保留。"));
}));
$("#dateMode").addEventListener("change",dateMode);$("#startDate").addEventListener("change",dateMode);
$("#dateForm").addEventListener("submit",event=>{event.preventDefault();act(()=>browse(true),event.submitter);});
for(const b of $$("[data-day]"))b.addEventListener("click",()=>act(async()=>{$("#dateMode").value="single";$("#startDate").value=relativeDay(root.today,Number(b.dataset.day));await browse();}));
for(const [id,n] of [["previousDay",-1],["nextDay",1]])$("#"+id).addEventListener("click",()=>act(async()=>{$("#dateMode").value="single";$("#startDate").value=relativeDay($("#startDate").value,n);await browse();}));
for(const [id,tab] of [["ownTab","own"],["sharedTab","shared"]])$("#"+id).addEventListener("click",()=>{listTab=tab;renderList();draftSave();});
$("#selectAll").addEventListener("change",e=>{for(const r of visibleRows()){if(e.target.checked)selected.add(r.id);else selected.delete(r.id);}renderList();draftSave();});
$("#listQuery").addEventListener("input",renderList);
const manualErrors=window.PatientTokens.createErrors({
 container:"manualLookupErrors",onOpen:taskId=>act(()=>openLookupDiagnostics(taskId)),
 onRetry:(token,mode)=>act(()=>{if(!work?.online)throw new Error("請先重新連線，再重試此筆。");manualLookup.add([token],mode);}),
 onChange:()=>updateCounts(),
});
const manualLookup=window.PatientTokens.create({
 input:"identifiers",kind:()=>$("#identifierKind").value,request:api,
 canLookup:()=>!!account&&!!work?.online&&!root.read_only&&!(manualSave?.account===account&&manualSave?.epoch===epoch),status:"resolveStatus",
 pendingContainer:"identifiersPending",scope:()=>JSON.stringify([account,epoch]),onStateChange:()=>updateCounts(),
 onResolved:(patient,mode)=>{manualErrors.remove(mode+":"+(patient.input||patient.mrn));addManualPatient(patient);},
 onFailed:(token,message,mode,taskId)=>manualErrors.add(token,message,mode,taskId),
});
$("#manualOpen").addEventListener("click",()=>{dialog("manualDialog");manualLookup.focus();});
// Let closing the dialog blur the field. Showing lookup rows on mouse-down moves the close button before the click.
$('#manualDialog [data-close]').addEventListener("mousedown",event=>{
 if(event.button===0&&document.activeElement===$("#identifiers"))event.preventDefault();
});
$("#saveCollection").addEventListener("click",()=>act(async()=>{await saveCurrentSet();await refresh();say("病人集合已保存。");}));
$("#useTools").addEventListener("click",()=>act(async()=>{const selectedAccount=account,revision=epoch,group=await saveCurrentSet();await refresh();if(selectedAccount!==account||revision!==epoch)return;requireManualChecked();openTools(group);}));
$("#selectedTags").addEventListener("click",()=>openPatientTags(selectedMRNs()));
for(const id of ["toolKind","soapMode","forceReview"])$("#"+id).addEventListener("change",toolOptions);
function performanceExport(history,token){
 const panel=node("section","","performance-export"), controls=node("div","","toolbar");
 const period=node("select"), status=node("p","","caption"), help=node("p","","caption");
 period.id="performancePeriod";period.setAttribute("aria-label","效能紀錄匯出期間");
 for(const [days,label] of [[30,"近 30 天"],[7,"近 7 天"],[1,"今天"]])period.add(new Option(label,String(days)));
 const download=btn("匯出效能 ZIP",async()=>{
  const days=Number(period.value);
  const current=()=>token===epoch&&panel.isConnected&&$("#dataDialog").open;
  if(!current())return;
  status.textContent="正在整理效能紀錄…";
  try{
   const response=await api("/performance/export",{days},{raw:true});
   if(!current()){await response.body?.cancel().catch(()=>{});return;}
   if(response.headers.get("Content-Type")?.split(";")[0]!=="application/zip")throw new Error("未取得效能 ZIP，請重試。");
   const blob=await response.blob();
   if(!current())return;
   const safeName=response.headers.get("Content-Disposition")?.match(/VGHKS-performance-\d{4}-\d{2}-\d{2}_\d{4}-\d{2}-\d{2}\.zip/)?.[0];
   window.ClinicalUI.saveBlob(blob,safeName||"VGHKS-performance.zip");
   status.textContent="已送出下載。";
  }catch(error){if(current())status.textContent=error.message||"匯出未完成，請重試。";}
 },"primary");
 download.id="performanceExport";setIcon(download,"download","匯出效能 ZIP",false);
 const range=history?.hours?history.first.slice(0,10)+" 至 "+history.last.slice(0,10)+" · "+history.hours+" 個小時有紀錄":"尚無歷史紀錄";
 const notice=history?.readonly?"唯讀模式只匯出已保存的紀錄。":history?.unsaved?"部分統計尚未寫入，匯出會包含記憶體內的紀錄。":"自動保留近 30 天，重新開啟程式後可接續累積。";
 help.textContent=history?.unavailable?"效能歷史暫時無法讀取，請重新開啟效能分析。":notice+" ZIP 只含目前帳號的每小時彙總與設定摘要，不含帳號、病歷或網址。";
 status.setAttribute("role","status");
 download.disabled=period.disabled=!history?.hours;
 controls.append(node("strong",range),period,download);
 panel.append(controls,help,status);
 return panel;
}
async function showPerformance(){
 const token=epoch, report=await api("/performance",{});
 if(token!==epoch)return;
 const c=report.counts, n=k=>c[k]||0, total=n("network")+n("cache")+n("shared");
 const pct=v=>total?(100*v/total).toFixed(1)+"%":"—";
 const content=$("#dataContent");
 $("#dataTitle").textContent="效能分析";
 const labels={interactive_wait:"互動查詢等候",background_wait:"背景請求等候",snapshot:"主程式資料庫讀取",transaction:"主程式資料庫交易（含等待）",
  retina_read:"IVI 病歷讀取",retina_write:"IVI 病歷儲存",first_oct:"首張 OCT 可讀取",first_va:"首次 VA 可讀取",first_ivi:"首次 IVI 可讀取",
  request_elapsed:"院內 HTTP 傳輸",retina_ocr:"眼別與厚度辨識",retina_features:"地端特徵辨識",biometry:"白內障生物測量"};
 const times=Object.entries(labels).filter(([key])=>report.timings[key]).map(([key,label])=>{
   const t=report.timings[key];return [label,t.n,t.avg+" ms",t.p95+" ms"];
 });
 content.replaceChildren(performanceExport(report.history,token),node("h3","本次執行"),
  node("p","自 "+time(report.since)+" 起。院內連線含重新導向與重試，共用資料統計以成功取得的資源為單位。","caption"),
  table(["取得方式","次數","比率"],[["院內 HTTP 請求",n("http"),"—"],["其中影像與附件",n("attachment_http"),"—"],
   ["共用資料直接命中",n("cache"),pct(n("cache"))],["共用進行中請求",n("shared"),pct(n("shared"))],
   ["重新取得資源",n("network"),pct(n("network"))],["其中跨工具重用（估計）",n("cross_tool"),"—"],
   ["沿用影像辨識結果",n("inference_hits"),"—"],["背景補查成功",n("repairs"),"—"]]),
  node("h3","處理時間"),node("p","每項取最近 256 筆。IVI 從開始處理該病人算到本機資料可讀取。","caption"),
  times.length?table(["項目","樣本","平均","第 95 百分位"],times):empty("尚無時間紀錄"),
  node("h3","本機容量"),table(["項目","大小"],[["records","主程式資料庫"],["assets","醫囑及掃描附件"],["retina","IVI 資料庫（含影像）"],["acquisition","IVI 下載索引"]]
   .map(([key,label])=>[label,(report.bytes[key]/1048576).toFixed(2)+" MiB"])));
 dialog("dataDialog");
}
$("#showPerformance")?.addEventListener("click",()=>act(showPerformance));
$("#refreshTasks").addEventListener("click",()=>act(refresh));
$("#reviewSearchForm").addEventListener("submit",e=>{e.preventDefault();act(()=>loadReview({resetPage:true}));});$("#reviewTag").addEventListener("change",()=>act(()=>loadReview({resetPage:true})));
$("#libraryForm").addEventListener("submit",e=>{e.preventDefault();libraryPage=0;librarySelected.clear();act(loadLibrary);});
$("#libraryToTools").addEventListener("click",()=>act(async()=>openTools(await api("/sets/save",{source:"library",filters:libraryFilters(),all:true}))));
$("#libraryToTools").before(btn("勾選病人 → 工具",async()=>{if(!librarySelected.size)throw new Error("請先勾選病歷。");openTools(await api("/sets/save",{source:"library",selected:[...librarySelected]}));}));
$("#deleteRecords").addEventListener("click",()=>act(async()=>{if(!librarySelected.size)throw new Error("請先勾選病歷。");if(await confirmDelete(`刪除 ${librarySelected.size} 筆病歷的所有版本與本次檢閱副本？手動 tag 保留。`)){const deleted=await api("/library/delete",{ids:[...librarySelected]});await window.LibraryDataUI.changed(deleted);librarySelected.clear();await loadLibrary();say("病歷已刪除。");}}));
$("#tagSearchForm").addEventListener("submit",e=>{e.preventDefault();tagPage=0;act(loadTags);});
$("#tagsToTools").addEventListener("click",()=>act(async()=>openTools(await api("/sets/save",{source:"tags",filters:tagFilters(),all:true}))));
$("#tagManualOpen").addEventListener("click",()=>openPatientTags());
$("#patientTagForm").addEventListener("submit",e=>{e.preventDefault();const operation=e.submitter?.value||"add";act(async()=>{await api("/patient-tags/update",{mrns:$("#tagMRNs").value,tag_ids:$$('input:checked',$("#tagChoices")).map(n=>n.value),new_tag:$("#newTagName").value,operation});$("#patientTagDialog").close();reviewSignature="";await refresh();if(page==="tags")await loadTags();if(page==="library")await loadLibrary();say("手動 tag 已更新。");});});
$("#addRuleTag").addEventListener("click",()=>{$("#ruleTags").append(tagRuleRow());Choices.sync();});
$("#rulesForm").addEventListener("submit",e=>{e.preventDefault();act(async()=>{
 const categories=$$(".rule-row").map(r=>({id:r.dataset.id,name:r.querySelector('[name="tag-name"]').value,keywords:r.querySelector("textarea").value.split(/\r?\n/).filter(s=>s.trim()),parser:r.dataset.parser,scope:r.querySelector('input[type="radio"]:checked').value}));
 const previous=(work?.categories||[]).map(({id,name,keywords,parser,scope})=>({id,name,keywords,parser,scope}));
 const categoriesChanged=JSON.stringify(categories)!==JSON.stringify(previous);
 await api("/reviews/preferences",{review_options:window.ToolWorkspace.queryOptions()});
 await api("/settings",{categories});
 const task=work?.tasks.find(t=>t.id===currentReview);
 if(categoriesChanged&&task&&!inProgress.has(task.status))await api("/reviews/reclassify",{id:currentReview});
 window.ToolWorkspace?.commitSettings();$("#rulesDialog").close();reviewSignature="";await refresh();
 say("檢閱設定已保存。");
});});
$("#rulesDialog").addEventListener("close",()=>window.ToolWorkspace?.cancelSettings());
$("#dataDialog").addEventListener("close",()=>{extensionTask="";extensionContext=null;$("#dataDialogActions")?.replaceChildren();});
$("#rulesForm").addEventListener("invalid",e=>{for(let p=e.target.parentElement;p&&p!==e.currentTarget;p=p.parentElement)if(p.tagName==="DETAILS")p.open=true;},true);
for(const button of $$("button[data-icon]"))setIcon(button,button.dataset.icon,button.dataset.iconLabel||button.textContent,button.dataset.iconText!=="true");
for(const [id,name,label] of [["refreshTasks","refresh","更新爬蟲紀錄"],["previousDay","left","前一天"],["nextDay","right","後一天"]])setIcon($("#"+id),name,label);
$("#accountSettings").addEventListener("click",()=>{window.AccountSwitcher.close(false);$("#settingsAccount").textContent=(info()?.label||info()?.username)+" · "+info()?.campus;$("#concurrency").value=String(root.concurrency);dialog("settingsDialog");});
$("#editLogin").addEventListener("click",()=>act(async()=>{
 if(accountTransition||root.read_only)return;
 const revision=epoch;
 accountTransition=true;window.AccountSwitcher.busy(account,"正在保存目前工作區…");
 try{await prepareAccountLeave();if(revision===epoch)showEntry(account);}
 finally{accountTransition=false;window.AccountSwitcher.busy();applyReadonly();}
},null));
$("#saveConcurrency").addEventListener("click",()=>act(async()=>{const r=await ra("/concurrency",{value:Number($("#concurrency").value)});root.concurrency=r.concurrency;$("#settingsDialog").close();say("連線設定已保存。");}));
window.addEventListener("message",event=>{
 const frames=[$("#moduleFrame"),$("#cataractFrame")];
 if(event.origin!==location.origin||!frames.some(frame=>event.source===frame.contentWindow))return;
 if(event.data?.type==="bot:analysis-handoff"){window.ReviewHandoff?.receiveAnalysis(event);return;}
 if(!root)return;
 if(event.data?.type==="bot:utility-notice"){
  if(page==="module"&&event.source===activeModuleFrame().contentWindow&&activeModuleFrame().dataset.account===account&&
     event.data.account===account&&typeof event.data.message==="string"){
   window.UtilityDock?.notify(event.data.message,{source:"module"});
  }
  return;
 }
 if(event.data?.type==="bot:capture-started"){
  if(event.data.account===account&&frames.some(frame=>frame.contentWindow===event.source&&frame.dataset.account===account)
     &&!document.hidden&&!stopped&&!pollBusy){
   clearTimeout(pollTimer);pollTimer=setTimeout(poll,250);
  }
  return;
 }
 window.JobProgress.receive(event,frames,account,root.read_only);
 if(event.data?.type==="bot:task-started")act(refresh);
 else if(page==="module"&&event.source===activeModuleFrame().contentWindow){
  if(event.data?.type==="bot:compare-open")window.FileCompare?.open();
  else window.FileCompare?.receive(event,activeModuleFrame(),account);
 }
});
window.addEventListener("jobprogressaction",event=>act(async()=>{
 const {action,run}=event.detail;if(run._owner!==account)return;
 if(action==="debug"){await openLookupDiagnostics(run.id);return;}
 if(root.read_only)return;
 if(action==="stop")await api(run.source==="bot"?"/tasks/stop":"/stop",{id:run.id});
 else await api(run.source==="bot"?"/tasks/start":"/analysis/start",{resume:run.id});
 await refresh();
}));
async function poll(){
 clearTimeout(pollTimer);if(stopped||document.hidden)return;
 if(account&&!pollBusy){pollBusy=true;try{await refresh({light:true});await maybeRecoverConnection();if(page==="approvals")await window.Approvals?.poll();if(page==="earnings")await window.Earnings?.poll();if(page==="surgery")await window.SurgerySystem?.poll();applyReadonly();}catch(e){if(e.name!=="AbortError")say(e.message,true);}finally{pollBusy=false;}}
 if(!stopped)pollTimer=setTimeout(poll,window.WorkspacePoll?.active()||window.CaptureProgress?.active()?2000:10000);
}
document.addEventListener("visibilitychange",()=>{window.WorkspacePoll?.visibility();clearTimeout(pollTimer);if(!document.hidden&&!pollBusy&&!stopped)void poll();});
async function initialize(){const token=location.hash.slice(1);if(/^[A-Za-z0-9_-]{43}$/.test(token)){window.LocalSession.accept(await ra("/session",{token}));history.replaceState(null,"",location.pathname);}root=await ra("/bootstrap");ClinicalUI.configurePatientNames(root.patient_name_profile);for(const name of Object.keys(reviewIconFiles))reviewIconImage(name);for(const id of ["version","sidebarVersion"])ClinicalUI.renderVersion($("#"+id),root);renderAccounts();loginFields(root.last_account||"",!root.accounts.length||!!root.last_account&&!root.accounts.find(a=>a.id===root.last_account)?.remembered);if(root.eye_offline){
  $("#sidebarAccount").disabled=true;
  for(const item of $$('[aria-labelledby="surgeryNavTitle"],[data-page="approvals"],[data-page="earnings"],[data-tool="eyeExport"],[data-use-tool="eyeExport"]'))item.hidden=true;
 }
 if((root.read_only||root.eye_offline)&&root.accounts.length){const key=root.last_account||root.accounts[0].id;await ra("/accounts/offline",{id:key});await enter(key);
  if(root.eye_summary){
   const {patients,records,partial,skipped}=root.eye_summary;
   say(`眼科離線測試 · 匯入 ${patients} 人、${records} 份 SOAP · ${partial} 人有缺漏、略過 ${skipped} 人。可從「資料庫管理」切回原資料庫。`);
  }
 }else if(root.accounts.find(a=>a.id===root.last_account)?.remembered)await login(root.last_account,true);applyReadonly();if(root.database_notice){say(root.database_notice);await window.DatabaseUI.open();}poll();}
initialize().catch(e=>say(e.message,true));
