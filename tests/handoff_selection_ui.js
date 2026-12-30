"use strict";
// Synthetic UI checks: no credentials, patient data or network requests.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
function surface(){
 const nodes=new Map();let context;
 class Element{
  constructor(tag="div"){this.tagName=tag;this.children=[];this.dataset={};this.className="";this.value="";this.disabled=false;this.checked=false;this.scrollTop=0;this.events=new Map();this.parentElement=null;
   this.classList={toggle:(name,on)=>{const values=new Set(this.className.split(/\s+/).filter(Boolean));if(on)values.add(name);else values.delete(name);this.className=[...values].join(" ");}};}
  append(...children){for(const child of children){child.parentElement=this;this.children.push(child);}}
  replaceChildren(...children){for(const child of this.children)child.parentElement=null;this.children=[];this.append(...children);}
  remove(){if(this.parentElement){this.parentElement.children=this.parentElement.children.filter(child=>child!==this);this.parentElement=null;}}
  insertBefore(child,anchor){if(child.parentElement)child.remove();const index=anchor?this.children.indexOf(anchor):this.children.length;child.parentElement=this;this.children.splice(index,0,child);}
  get isConnected(){return this.parentElement?this.parentElement.isConnected:[...nodes.values()].includes(this);}
  all(){return this.children.flatMap(child=>[child,...child.all()]);}
  contains(value){return value===this||this.all().includes(value);}
  querySelectorAll(selector){return this.all().filter(child=>selector.startsWith(".")?child.className.split(/\s+/).includes(selector.slice(1)):child.tagName===selector);}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null;}
  focus(){context.document.activeElement=this;}
  addEventListener(name,run){this.events.set(name,run);}
  setAttribute(name,value){this[name]=value;}
  emit(name){return this.events.get(name)?.({preventDefault(){}});}
 }
 const $=selector=>{if(!nodes.has(selector))nodes.set(selector,new Element());return nodes.get(selector);};
 const node=(tag,text,cls)=>{const value=new Element(tag);value.textContent=text||"";value.className=cls||"";return value;};
 const calls=[],opened=[];
 context={$,node,$$:selector=>[...new Set([...nodes.values()].flatMap(value=>[value,...value.all()]))].filter(value=>value.className.split(/\s+/).includes(selector.slice(1))),document:{activeElement:null},
  root:{read_only:false},work:{online:true},account:"A",currentReview:"R1",reviewPatient:"P1",window:{ReviewNotesUI:{flushAll:async()=>true,sequence:()=>""}},DOMException,
  Option:function(text,value){const option=node("option",text);option.value=value;return option;},
  dialog:()=>{$("#handoffDialog").open=true;},act:run=>run(),refresh:async()=>{},say(){},
  api:async(path,values)=>{calls.push({path,values});return {cohort:{id:"COHORT"},worklist:{id:"WORKLIST"},focus_mrn:values.mrns?.[0]};},
  openModule:async(...args)=>opened.push(args),labels:{completed:"完成"},badges:()=>node("span"),empty:text=>node("p",text),
  btn:(text,run,cls)=>{const button=node("button",text,cls);button.addEventListener("click",run);return button;},
  check:(label,checked,change)=>{const input=node("input");input.type="checkbox";input.checked=checked;input.setAttribute("aria-label",label);input.addEventListener("change",()=>change(input.checked));return input;},
  selectReviewPatient:mrn=>{context.reviewPatient=mrn;$("#reviewDetail").scrollTop=0;}};
 $("#handoffForm").reportValidity=()=>true;$("#handoffDialog").close=()=>{$("#handoffDialog").open=false;};
 vm.createContext(context);vm.runInContext(fs.readFileSync("vghks_bot/static/review-handoff.js","utf8"),context);
 const bot=fs.readFileSync("vghks_bot/static/bot.js","utf8");
 vm.runInContext(bot.slice(bot.indexOf("function renderReviewPatients("),bot.indexOf("function soapNode(")),context);
 return {context,$,calls,opened,ui:context.window.ReviewHandoff};
}
async function run(){
 const {context:c,$,calls,opened,ui}=surface();
 const first={mrn:"P1",name:"合成甲",status:"completed",records:[{id:"SOAP1",date:"2026-10-01"}]};
 const second={mrn:"P2",name:"合成乙",status:"completed",records:[{id:"SOAP2",date:"2026-10-02"}]};
 const summary=patient=>{const {records,...identity}=patient;return {...identity,dates:records.map(record=>record.date),record_count:records.length,auto_tags:[],manual_tags:[]};};
 $("#reviewPatients").scrollTop=70;$("#reviewDetail").scrollTop=110;
 c.renderReviewPatients([first,second].map(summary));
 const rows=$("#reviewPatients").children;
 assert.equal(rows[0].tagName,"div");assert.equal(rows[0].children[0].tagName,"label");assert.equal(rows[0].children[1].tagName,"button");
 assert.equal(rows[0].children[1].all().some(value=>value.type==="checkbox"),false,"checkbox nested in patient button");
 const check=rows[1].children[0].children[0];check.checked=true;check.emit("change");
 assert.equal(c.reviewPatient,"P1","selection moved review focus");assert.equal($("#reviewDetail").scrollTop,110);
 ui.toggle(first,true);ui.toggle(first,true);ui.toggle({mrn:" "},true);
 assert.equal(ui.patients().length,2,"selection did not deduplicate MRNs");
 assert.equal($("#reviewSelectionCount").textContent,"已選 2 位");assert.match($("#reviewSelectionCount")["aria-label"],/已勾選 2 位/);assert.match($("#reviewSelectionCount").title,/篩選/);
 assert.ok(ui.patients().every(patient=>patient.records===undefined),"cross-page selection retained SOAP bodies");
 assert.equal($("#reviewHandoffSelected").disabled,false);
 c.renderReviewPatients([summary(first)]);assert.equal(ui.patients().length,2,"page or filter change dropped hidden selection");
 assert.equal($("#reviewPatients").scrollTop,70,"refresh reset patient rail scroll");
 c.renderReviewPatients([{...first,name:"合成甲更新"},second].map(summary));
 assert.equal(ui.patients().find(patient=>patient.mrn==="P1").name,"合成甲更新");
 assert.ok($("#reviewPatients").children.every(row=>row.children[0].children[0].checked),"refresh lost checkbox state");
 ui.scope();assert.equal(ui.patients().length,2,"same review/page return cleared selection");
 await $("#reviewHandoffSelected").emit("click");
 assert.equal($("#handoffSource").children.length,1);assert.equal($("#handoffSource").disabled,true);
 $("#handoffSource").value="SOAP2";$("#handoffModule").value="surgery";
 await ui.send(false);
 assert.deepEqual(Array.from(calls[0].values.mrns),["P2","P1"]);assert.equal(calls[0].values.record_ids,undefined,"batch allowed individual SOAP source");
 assert.equal(c.reviewPatient,"P1");assert.equal($("#reviewDetail").scrollTop,110);assert.equal(ui.patients().length,2);
 ui.openMany([first,second,first,{mrn:""}]);$("#handoffModule").value="cataract";await ui.send(true);
 assert.deepEqual(Array.from(calls[1].values.mrns),["P1","P2"]);assert.equal(opened[0][2].focusMrn,"P1");
 ui.open(first);assert.equal($("#handoffSource").disabled,false);assert.equal($("#handoffSource").children.length,2);
 $("#handoffSource").value="SOAP1";await ui.send(false);assert.deepEqual(Array.from(calls[2].values.record_ids),["SOAP1"]);
 assert.equal(calls[3].path,"/analysis/cataract/queue");
 const archives=[];c.window.ToolWorkspace={receivedHandoff(){},open:(...args)=>archives.push(args)};
 ui.openMany([first,second]);$("#handoffModule").value="eyeExport";await ui.send(true);
 assert.equal(calls.at(-1).values.module,"eyeExport");assert.deepEqual(Array.from(calls.at(-1).values.mrns),["P1","P2"]);
 assert.deepEqual(archives,[["eyeExport",{id:"WORKLIST"}]]);assert.equal(opened.length,1);
 ui.openMany([first]);assert.equal($("#handoffSource").children.length,1,"one selected patient enabled individual source");
 c.root.read_only=true;ui.renderSelection();assert.equal($("#reviewHandoffSelected").disabled,true);
 assert.ok($("#reviewPatients").children.every(row=>row.children[0].children[0].disabled));
 const before=calls.length;await assert.rejects(ui.send(false),/唯讀/);assert.equal(calls.length,before);
 assert.throws(()=>ui.openMany([first]),/唯讀/);ui.toggle(first,false);assert.equal(ui.patients().length,2,"readonly checkbox changed selection");
 c.root.read_only=false;c.currentReview="R2";ui.renderSelection();assert.equal(ui.patients().length,0,"task switch retained selection");
 ui.toggle(first,true);c.account="B";ui.renderSelection();assert.equal(ui.patients().length,0,"account switch retained selection");
 ui.toggle(first,true);ui.clear();assert.equal(ui.patients().length,0);assert.equal($("#reviewHandoffSelected").disabled,true);
 ui.toggle(second,true);ui.reset();assert.equal(ui.patients().length,0);
 ui.open(first);c.currentReview="R3";await assert.rejects(ui.send(false),error=>error.name==="AbortError");
 const race=surface(),rc=race.context;let finish,received=0,refreshed=0;
 rc.api=()=>new Promise(resolve=>{finish=resolve;});rc.window.ToolWorkspace={receivedHandoff:()=>received++};rc.refresh=async()=>{refreshed++;};
 race.ui.openMany([first,second]);const pending=race.ui.send(true);for(let i=0;i<12;i++)await Promise.resolve();
 rc.account="OTHER";race.$("#handoffStatus").textContent="新帳號狀態";finish({cohort:{id:"OLD"},focus_mrn:"P1"});
 await assert.rejects(pending,error=>error.name==="AbortError");assert.equal(received,0);assert.equal(refreshed,0);assert.equal(race.opened.length,0);
 assert.equal(race.$("#handoffStatus").textContent,"新帳號狀態","stale response changed new account status");

 const analysis=surface(),ac=analysis.context,frame={contentWindow:{},dataset:{account:"A",cohort:"ACTIVE"}},setup=[];
 ac.page="module";ac.location={origin:"http://fixture"};ac.activeModuleFrame=()=>frame;
 ac.window.ToolWorkspace={currentKind:()=>"cataract",receivedHandoff(){},open:(...args)=>setup.push(args)};
 ac.flushCataractReviews=async()=>{};
 const transfer={origin:ac.location.origin,source:frame.contentWindow,data:{account:"A",cohort:"ACTIVE",module:"cataract",mrns:["P1","P1","P2"]}};
 analysis.ui.receiveAnalysis({...transfer,origin:"http://foreign"});
 analysis.ui.receiveAnalysis({...transfer,source:{}});
 analysis.ui.receiveAnalysis({...transfer,data:{...transfer.data,cohort:"OLD"}});
 analysis.ui.receiveAnalysis({...transfer,data:{...transfer.data,module:"retina"}});
 assert.equal(analysis.$("#handoffDialog").open,undefined,"untrusted frame opened transfer");
 analysis.ui.receiveAnalysis(transfer);
 assert.equal(analysis.$("#handoffDialog").open,true);
 assert.equal(analysis.$("#handoffSoapField").hidden,true);
 assert.deepEqual(analysis.$("#handoffModule").children.map(option=>option.value),["review","retina","glaucoma","eyeExport","surgery"]);
 await analysis.ui.send(true);
 const payload=analysis.calls[0].values;
 assert.equal(payload.module,"review");assert.equal(payload.source_cohort_id,"ACTIVE");assert.equal(payload.source_module,"cataract");
 assert.deepEqual(Array.from(payload.mrns),["P1","P2"]);assert.equal(payload.review_task_id,undefined);
 assert.deepEqual(setup,[["review",{id:"WORKLIST"}]]);assert.equal(analysis.opened.length,0);
 analysis.ui.receiveAnalysis(transfer);frame.dataset.cohort="NEW";
 await assert.rejects(analysis.ui.send(false),error=>error.name==="AbortError");assert.equal(analysis.calls.length,1);
 ac.window.ToolWorkspace.currentKind=()=>"surgery";
 analysis.ui.receiveAnalysis({...transfer,data:{...transfer.data,module:"surgery",cohort:"NEW"}});
 assert.deepEqual(analysis.$("#handoffModule").children.map(option=>option.value),["review","cataract","retina","glaucoma","eyeExport"]);
 analysis.$("#handoffModule").value="retina";
 await analysis.ui.send(false);
 assert.equal(analysis.calls[1].values.source_module,"surgery");
 assert.equal(analysis.calls[1].values.module,"retina");
 assert.equal(analysis.calls[2].path,"/analysis/retina/queue");
 assert.deepEqual({...analysis.calls[2].values},{command:"start",cohort:"COHORT",background:true});
 assert.equal(analysis.opened.length,0,"adding a worklist navigated away from the surgery editor");
 analysis.ui.receiveAnalysis({...transfer,data:{...transfer.data,module:"surgery",cohort:"NEW"}});
 analysis.$("#handoffModule").value="eyeExport";
 await analysis.ui.send(true);
 assert.equal(analysis.calls[3].values.source_module,"surgery");
 assert.equal(analysis.calls[3].values.module,"eyeExport");
 assert.deepEqual(setup[1],["eyeExport",{id:"WORKLIST"}]);assert.equal(analysis.opened.length,0);
 ac.window.ToolWorkspace.currentKind=()=>"eyeExport";
 analysis.ui.receiveAnalysis({...transfer,data:{...transfer.data,module:"eyeExport",cohort:"NEW"}});
 assert.equal(analysis.$("#handoffDialog").open,false,"archive progress allowed a transfer");
 const staged=surface();
 for(const module of ["cataract","glaucoma"]){
  staged.ui.openMany([first,second]);staged.$("#handoffModule").value=module;
  await staged.$("#handoffModule").emit("change");
  assert.match(staged.$("#handoffStatus").textContent,/自動補抓/);
  await staged.ui.send(false);
  assert.equal(staged.calls.at(-1).path,"/analysis/"+module+"/queue");
  assert.deepEqual({...staged.calls.at(-1).values},{action:"start",cohort_id:"COHORT",background:true});
 }
 assert.equal(staged.opened.length,0);
 staged.context.work.online=false;
 staged.ui.openMany([first,second]);staged.$("#handoffModule").value="cataract";
 assert.doesNotMatch(staged.$("#handoffStatus").textContent,/自動補抓/);
 await staged.ui.send(false);
 assert.equal(staged.calls.at(-1).path,"/tools/handoff","offline worklist requested a download");
 staged.context.work.online=true;
 let notice;
 staged.context.say=(text,warn)=>{notice={text,warn};};
 const post=staged.context.api;
 staged.context.api=async(path,values)=>{
  if(path.endsWith("/queue"))throw new Error("synthetic");
  return post(path,values);
 };
 staged.ui.open(first);staged.$("#handoffModule").value="glaucoma";await staged.ui.send(false);
 assert.ok(notice.warn);assert.match(notice.text,/已加入.*未能確認背景下載/);
 assert.equal(staged.$("#handoffDialog").open,false);
 process.stdout.write("Handoff selection UI checks passed\n");
}
run().catch(error=>{console.error(error);process.exitCode=1;});
