"use strict";
window.ReviewHandoff=(()=>{
 const names={review:"病歷檢閱",cataract:"白內障術前分析",retina:"IVI 分析",glaucoma:"青光眼分析",eyeExport:"眼科資料打包",surgery:"刀表更新"};
 let context=null,busy=false,selectionScope="";
 const selectedPatients=new Map();
 function scope(){
  const key=JSON.stringify([account,currentReview]);
  if(key!==selectionScope){selectionScope=key;selectedPatients.clear();}
 }
 function renderSelection(){
  scope();
  const readonly=!!root.read_only;
  $("#reviewHandoffSelected").disabled=readonly||!currentReview||!selectedPatients.size;
  $("#reviewSelectionClear").disabled=!selectedPatients.size;
  const count=$("#reviewSelectionCount");count.textContent=`已選 ${selectedPatients.size} 位`;count.title="已勾選的病人會保留至清除選取或切換病歷檢閱／帳號；捲動及篩選不會清除。";count.setAttribute("aria-label",`已勾選 ${selectedPatients.size} 位病人，捲動及篩選會保留選取。`);
  for(const control of $$(".review-handoff-check")){control.checked=selectedPatients.has(control.dataset.mrn);control.disabled=readonly;}
 }
 function updatePatients(patients){
  scope();
  for(const patient of patients)if(selectedPatients.has(patient.mrn))selectedPatients.set(patient.mrn,identity(patient));
  renderSelection();
 }
 function toggle(patient,checked){
  scope();
  if(root.read_only){renderSelection();return;}
  const mrn=String(patient.mrn||"").trim();
  if(mrn&&checked)selectedPatients.set(mrn,identity({...patient,mrn}));else selectedPatients.delete(mrn);
  renderSelection();
 }
 function identity(patient){return Object.fromEntries(["mrn","name","sex","age","birthday"].map(key=>[key,patient[key]??""]));}
 function has(mrn){scope();return selectedPatients.has(mrn);}
 function patients(){scope();return [...selectedPatients.values()];}
 function clear(){selectedPatients.clear();renderSelection();}
 function reset(){selectionScope="";selectedPatients.clear();context=null;renderSelection();}
 function canQueue(module){
  return ["cataract","glaucoma","retina"].includes(module)&&work?.online&&!work.offline_mode&&!root.read_only&&!root.eye_offline;
 }
 function describeHandoff(){
  const note=context?.module==="surgery"
   ?"若刀表仍在編輯，請選「加入待處理」留在此頁。"
   :"加入後保留目前清單，已保存的來源資料一併轉送。";
  $("#handoffStatus").textContent=note+(canQueue($("#handoffModule").value)?"兩種加入方式都會自動補抓清單內缺少的資料。":"");
 }
 function showDialog(source,description,records=[]){
  context=source;
  $("#handoffPatient").textContent=description;
  const targets=Object.entries(names).filter(([key])=>key!==source.module&&!(root.eye_offline&&key==="eyeExport")),module=$("#handoffModule");
  module.replaceChildren(...targets.map(([key,label])=>new Option(key==="review"&&root.eye_offline?"病歷檢閱（開啟時定位首位病人）":label,key)));
  module.value=targets[0][0];
  const soap=$("#handoffSource");
  soap.replaceChildren(new Option("本次檢閱的全部 SOAP",""),...records.map(record=>
   new Option([record.date,record.section,record.case_no].filter(Boolean).join(" · "),record.id)));
  soap.value="";soap.disabled=!source.individual;
  $("#handoffSoapField").hidden=!source.individual;
  describeHandoff();
  dialog("handoffDialog");
 }
 function show(patients,individual){
  if(root.read_only)throw new Error("唯讀資料庫不能轉送病人。");
  const unique=[...new Map(patients.filter(patient=>String(patient.mrn||"").trim()).map(patient=>[String(patient.mrn).trim(),patient])).values()];
  if(!currentReview||!unique.length)throw new Error("請先勾選本次檢閱的病人。");
  const patient=unique[0];
  const description=individual?((window.ClinicalUI?.patientName?.(patient.name)??patient.name)||"姓名未提供")+" · "+patient.mrn:`已勾選 ${unique.length} 位病人`;
  showDialog({account,module:"review",task_id:currentReview,mrns:unique.map(patient=>String(patient.mrn).trim()),individual},
   description,individual?patient.records||[]:[]);
 }
 function analysisCurrent(source){
  if(page!=="module"||window.ToolWorkspace?.currentKind()!==source.module)return false;
  const frame=activeModuleFrame();
  return frame.contentWindow===source.frameWindow&&frame.dataset.account===source.account&&frame.dataset.cohort===source.cohort_id;
 }
 function receiveAnalysis(event){
  const {data,origin,source:frameWindow}=event;
  if(!root||root.read_only||busy||origin!==location.origin||!account||data?.account!==account||
   !["retina","glaucoma","cataract","surgery"].includes(data.module)||typeof data.cohort!=="string"||!data.cohort||
   !Array.isArray(data.mrns)||!data.mrns.length||data.mrns.length>20000||
   data.mrns.some(mrn=>typeof mrn!=="string"||!mrn.trim()))return;
  const source={account,module:data.module,cohort_id:data.cohort,frameWindow,mrns:[...new Set(data.mrns.map(mrn=>mrn.trim()))]};
  if(analysisCurrent(source))showDialog(source,`已勾選 ${source.mrns.length} 位病人`);
 }
 function open(patient){show([patient],true);}
 function openMany(patients){show(patients,false);}
 function validate(source){
  if(root.read_only)throw new Error("唯讀資料庫不能轉送病人。");
  if(source.account!==account)throw new DOMException("帳號已切換","AbortError");
  if(source!==context||(source.task_id?source.task_id!==currentReview:!analysisCurrent(source)))
   throw new DOMException("病人來源已切換","AbortError");
 }
 async function queueHandoff(module,cohort){
  if(!canQueue(module))return "";
  const values=module==="retina"?{command:"start",cohort}:{action:"start",cohort_id:cohort};
  try{
   const result=await api("/analysis/"+module+"/queue",{...values,background:true});
   return result.state==="paused"||result.queue?.paused?"。下載已暫停，請到工具內按「繼續」。":"";
  }catch(error){
   if(error.name==="AbortError")throw error;
   return "。未能確認背景下載，請開啟工具查看進度。";
  }
 }
 async function send(openAfter=false){
  if(busy||!context)return;
  validate(context);
  if(!$("#handoffForm").reportValidity())return;
  const module=$("#handoffModule").value,record=$("#handoffSource").value,source=context;
  if(!Object.hasOwn(names,module)||module===source.module)throw new Error("請選擇與來源不同的工具。");
  busy=true;for(const id of ["handoffAdd","handoffOpen"])$("#"+id).disabled=true;
  $("#handoffStatus").textContent="正在加入待處理清單…";
  try{
   if(openAfter&&source.task_id&&!await window.ReviewNotesUI.flushAll())throw new Error("有備註尚未儲存，請重試後再開啟工具。");
   if(openAfter&&source.module==="cataract")await flushCataractReviews("切換分析工具");
   validate(source);
   const from=source.task_id?{review_task_id:source.task_id,...(source.individual&&record?{record_ids:[record]}:{})}:
    {source_cohort_id:source.cohort_id,source_module:source.module};
   const result=await api("/tools/handoff",{module,mrns:source.mrns,...from});
   validate(source);
   // Open tools start their own queue. A staged handoff has no destination page to do it.
   let notice="";
   if(!openAfter){
    notice=await queueHandoff(module,result.cohort.id);
    validate(source);
   }
   window.ToolWorkspace?.receivedHandoff(module,result,openAfter);
   await refresh();validate(source);$("#handoffDialog").close();
   if(!openAfter)say("已加入"+names[module]+"待處理清單"+notice,!!notice);
   else if(module==="review")await window.ToolWorkspace.open("review",root.eye_offline?{...result.worklist,focus_mrn:result.focus_mrn}:result.worklist);
   else if(module==="eyeExport")await window.ToolWorkspace.open(module,result.worklist);
   else await openModule(result.cohort.id,module,{focusMrn:result.focus_mrn});
   return result;
  }catch(error){if(error.name!=="AbortError"&&source===context&&source.account===account)$("#handoffStatus").textContent=error.message;throw error;}
  finally{busy=false;for(const id of ["handoffAdd","handoffOpen"])$("#"+id).disabled=!!root.read_only;}
 }
 $("#handoffModule").addEventListener("change",describeHandoff);
 $("#handoffForm").addEventListener("submit",event=>{event.preventDefault();act(()=>send(false));});
 $("#handoffOpen").addEventListener("click",()=>act(()=>send(true)));
 $("#handoffDialog").addEventListener("close",()=>{if(!$("#handoffDialog").open)context=null;});
 $("#reviewHandoffSelected").addEventListener("click",()=>act(()=>openMany(patients())));
 $("#reviewSelectionClear").addEventListener("click",clear);
 return {open,openMany,receiveAnalysis,send,scope,renderSelection,updatePatients,toggle,has,patients,clear,reset};
})();
