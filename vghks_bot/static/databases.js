"use strict";
window.DatabaseUI = (() => {
 let listing, preview;
 const command=(action,values={})=>ra("/databases/"+action,values);
 const size=n=>n<1048576?(n/1024).toFixed(0)+" KB":(n/1048576).toFixed(1)+" MB";
 async function open(){await reload();dialog("databaseDialog");}
 async function reopen(values,file){
  if(account&&!await window.ReviewNotesUI.flushAll())throw new Error("請先儲存病歷備註，再切換資料庫。");
  await flushCataractReviews("切換資料庫");clearTimeout(draftTimer);stopped=true;window.WorkspaceFocus?.leave();
  try{
   const result=await (file?request("/databases/import-eye",file,false,{zip:true}):command("open",values));
   epoch++;account="";$("#moduleFrame").removeAttribute("src");location.assign(result.reopen);location.reload();
  }
  catch(e){stopped=false;window.WorkspaceFocus?.sync();poll();throw e;}
 }
 const picker=$("#eyeImportFile"),submit=$("#eyeImportSubmit"),status=$("#eyeImportStatus");
 picker.addEventListener("change",()=>{submit.disabled=!picker.files.length;status.hidden=true;});
 $("#eyeImportForm").addEventListener("submit",async e=>{
  e.preventDefault();
  const file=picker.files[0];
  if(!file||submit.disabled)return;
  const modal=$("#databaseDialog"),close=modal.querySelector("[data-close]");
  const busy=value=>{
   picker.disabled=submit.disabled=close.disabled=value;
   for(const id of ["databaseForm","databaseImportPreview","databaseEntries"])$("#"+id).inert=value;
   modal.setAttribute("aria-busy",String(value));
  };
  status.hidden=false;status.classList.remove("error");
  status.textContent="正在核對整批病歷與附件，建立離線資料庫…";
  busy(true);
  try{
   if(!file.size||file.size>8*1024**3)throw new Error("請選擇不超過 8 GiB 的眼科 ZIP。");
   await reopen(null,file);
  }catch(error){
   busy(false);status.classList.add("error");
   status.textContent=error instanceof TypeError?"檔案傳輸未完成，請確認本機程式仍在執行後重試。":error.message;
  }
 });
 $("#databaseDialog").addEventListener("cancel",e=>{if(picker.disabled)e.preventDefault();});
 async function reload(){listing=await ra("/databases");const current=listing.databases.find(d=>d.active);$("#databaseCurrent").textContent=`目前資料庫：${current?.name||root.database?.name||"我的資料庫"} · ${listing.read_only?"唯讀檢閱":"可編輯"} · ${current?.path||listing.home} · 格式 ${listing.format}${listing.notice?" · "+listing.notice:""}`;const container=$("#databaseEntries");container.replaceChildren();for(const d of listing.databases){const card=node("article",undefined,"database-card"),head=node("div",undefined,"section-heading"),title=node("h3",d.name);head.append(title);if(d.active)head.append(node("span","目前使用","badge"));if(d.snapshot)head.append(node("span","備份","badge"));card.append(head,node("p",d.path,"caption database-path"));if(d.error){card.append(node("p",d.error,"error"));}else{card.append(node("p",`${d.accounts} 個帳號 · ${d.records} 筆病歷 · ${d.approvals} 件審查 · ${d.earnings||0} 份薪資報表 · ${d.assets} 個附件 · ${size(d.size)}`,"database-counts"));const controls=node("div",undefined,"actions");if(!d.snapshot)controls.append(btn("開啟使用",()=>reopen({id:d.entry_id,readonly:false}),d.active&&!listing.read_only?"quiet":"primary"));controls.append(btn("唯讀檢閱",()=>reopen({id:d.entry_id,readonly:true})),btn("建立可編輯副本",async()=>{await command("copy",{id:d.entry_id,name:d.name+" · 副本"});await reload();say("副本已建立，可選擇開啟使用。");}));card.append(controls);const more=node("details",undefined,"database-more");more.append(node("summary","更多操作"));const form=node("form",undefined,"toolbar"),label=node("label","名稱"),input=node("input");input.value=d.name;input.required=true;input.maxLength=100;input.setAttribute("aria-label","資料庫名稱 "+d.name);label.append(input);const save=node("button","重新命名");save.type="submit";save.disabled=d.active&&listing.read_only;form.append(label,save);form.addEventListener("submit",e=>{e.preventDefault();act(async()=>{await command("rename",{id:d.entry_id,name:input.value});root=await ra("/bootstrap");await reload();applyReadonly();});});more.append(form,btn("建立備份",async()=>{await command("backup",{id:d.entry_id});await reload();say("備份完成；備份預設唯讀開啟。");}));card.append(more);}if(!d.active)card.append(btn("移出清單",async()=>{await command("forget",{id:d.entry_id});await reload();say("已移出清單，原資料夾保留。");},"quiet"));container.append(card);}}
 function readonly(){if(!root)return;const databaseName=root.database?.name||"我的資料庫";const description=`目前資料庫：${databaseName} · ${root.read_only?"唯讀":"可編輯"}`;$("#manageDatabases").title=$("#entryDatabases").title=$("#databaseContext").textContent=description;$("#databaseReadonlyBadge").hidden=!root.read_only;if(!root.read_only)return;for(const id of ["loginSubmit","loginUsername","loginPassword","loginLabel","loginCampus","rememberLogin","forgetPassword","logout","reconnect","manualOpen","saveCollection","useTools","selectedTags","toolRules","libraryToTools","deleteRecords","tagsToTools","tagManualOpen","editLogin","saveConcurrency","approvalQuery","approvalForce","approvalOptions","approvalRefreshPart"]){const control=$("#"+id);if(control)control.disabled=true;}$("#dateForm button[type=submit]").textContent="查看本機清單";}
 $("#entryDatabases").addEventListener("click",()=>act(open));$("#manageDatabases").addEventListener("click",()=>act(open));
 function fields(){const action=$("#databaseAction").value;$("#databaseReadonly").closest("label").hidden=action!=="open";$("#databaseName").closest("label").hidden=action==="open";$("#databasePath").required=action!=="create";$("#databaseImportPreview").hidden=true;preview=null;}
 $("#databaseAction").addEventListener("change",fields);fields();
 $("#databaseForm").addEventListener("submit",e=>{e.preventDefault();act(async()=>{const action=$("#databaseAction").value,values={path:$("#databasePath").value.trim(),name:$("#databaseName").value.trim()||"新資料庫",readonly:$("#databaseReadonly").checked};if(action==="open")return reopen(values);if(action==="create"){await command("create",values);await reload();say("新資料庫已建立，可選擇開啟使用。");return;}preview=await command("import-preview",{path:values.path});const d=preview.database,c=$("#databaseImportPreview");c.replaceChildren(node("h3","匯入預覽 · "+d.name),node("p",`${d.accounts} 個帳號、${d.records} 筆病歷、${d.approvals} 件審查 · ${d.earnings||0} 份薪資報表、${d.assets} 個附件。匯入為獨立副本，來源保留。`),btn("確認匯入為獨立資料庫",async()=>{await command("import",{preview_id:preview.preview_id,name:values.name==="新資料庫"?d.name+" · 匯入":values.name});c.hidden=true;await reload();say("匯入完成，可選擇開啟使用。");},"primary"));c.hidden=false;});});
 return {open,readonly};
})();
applyReadonly();
