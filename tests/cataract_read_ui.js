"use strict";
// Exercise cache/request behavior with controlled responses, without hospital I/O.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const nodes = new Map(), messages = new Map();
class Node {
  constructor() {this.children=[];this.value="";this.dataset={};this.scrollTop=0;this.classList={toggle(){}};this.attributes={};this.listeners={};}
  set id(value) {nodes.set("#"+value,this);}
  before() {} after() {} closest() {return new Node();}
  append(...values) {this.children.push(...values);}
  replaceChildren(...values) {this.children=values;}
  contains() {return false;} setAttribute(name,value) {this.attributes[name]=String(value);} getAttribute(name) {return this.attributes[name]||"";}
  querySelectorAll(selector) {return this.children.flatMap(child=>[...(selector==="input[data-handoff-mrn]"&&child.dataset.handoffMrn?[child]:[]),...child.querySelectorAll(selector)]);}
  querySelector() {return null;} addEventListener(name,callback) {this.listeners[name]=callback;} focus() {}
  emit(name) {return this.listeners[name]?.();}
}
const $ = selector => {
  if(selector==="#cataractPatientsToggle"&&!nodes.has(selector))return null;
  if(!nodes.has(selector))nodes.set(selector,new Node());
  return nodes.get(selector);
};
const deferred = () => {let resolve;const promise=new Promise(done=>resolve=done);return {promise,resolve};};
const calls = [], updates = [], surgeryFocus = [], posted = [];
let respond, pending = 0, day="2026-02-01";
const context = {
  $, $$:()=>[], el:(tag,text,className)=>{const node=new Node();node.tagName=tag.toUpperCase();node.textContent=text;node.className=className||"";return node;}, button:(text,run)=>{const node=new Node();node.click=run;return node;}, embeddedAccount:"b".repeat(32),
  currentCohort:{id:"a".repeat(32),members:[{mrn:"TEST001",account_id:"b".repeat(32)},{mrn:"TEST002",account_id:"b".repeat(32)}]},
  config:{read_only:false}, sharedStatus:null, workspaceVisible:true, performance, location:{origin:"http://synthetic.invalid"}, resultRequest:0,
  document:{createComment:()=>new Node(),activeElement:null,addEventListener(){}},
  window:{addEventListener:(name,callback)=>messages.set(name,[...(messages.get(name)||[]),callback]),CataractNumeric:{exams:[]},FileCompare:{context(){}}},
  ClinicalUI:{taipeiDay:()=>day,mrnBadge:()=>new Node(),ageBadge:()=>new Node(),patientAge:()=>"未提供",pacsControl:()=>new Node()},
  JobProgress:{pending:()=>{pending++;return {remove(){pending--;}};}},
  loadAnalysisResult:async options=>updates.push(options), notify(){}, action:run=>run(),
  focusSurgeryPatient:mrn=>surgeryFocus.push(mrn),
  ap:(path,values)=>{calls.push({path,values});return respond(path,values);}
};
context.parent={postMessage:(message,origin)=>posted.push({message,origin})};
$("#analysisView").value="cataract";$("#analysisPatient").value="TEST001";
vm.createContext(context);
vm.runInContext(fs.readFileSync("vghks_bot/static/cataract.js","utf8"),context);
const ui=context.window.CataractUI;
const patientControl=(field,mrn)=>$("#analysisPatientRows").children.flatMap(row=>row.children.flatMap(child=>[child,...child.children])).find(node=>node.dataset[field]===mrn);
const patientButton=mrn=>patientControl("patientMrn",mrn);
const handoffCheck=mrn=>patientControl("handoffMrn",mrn);
const values=mrn=>({cohort_id:context.currentCohort.id,mrn,module:"cataract"});
const data=(mrn,revision="r1")=>({member:{mrn},data_revision:revision,numeric:[],orders:[]});
const summary=(revision="r1")=>({members:["TEST001","TEST002"].map(mrn=>({mrn,ready:true,data_revision:revision})),queue:{state:"completed",pending:[]}});
async function main() {
  ui.layout();
  let response=deferred();respond=()=>response.promise;
  const first=ui.readResult(values("TEST001")), duplicate=ui.readResult(values("TEST001"));
  assert.equal(first,duplicate);assert.equal(calls.length,1);
  response.resolve(data("TEST001"));await first;
  await ui.readResult(values("TEST001"));assert.equal(calls.length,1,"revisit requested saved data again");

  respond=async()=>data("TEST002");await ui.readResult(values("TEST002"));
  response=deferred();respond=()=>response.promise;
  const before=calls.length, polls=Array.from({length:20},()=>ui.refreshStatus({force:true}));
  const start=ui.autoStart();response.resolve(summary());await Promise.all([...polls,start]);
  assert.equal(calls.length,before+1,"concurrent status reads were not combined");
  assert.equal(pending,0,"completed patient displayed background fetch progress");
  assert.equal(calls.filter(call=>call.path==="cataract/queue").length,0);
  await patientButton("TEST002").click();
  assert.equal(calls.filter(call=>call.path==="cataract/queue").length,0,"switching a completed patient sent prioritize");
  $("#analysisPatient").value="TEST001";updates.length=0;

  const resume=(recheck=true)=>Promise.all(messages.get("message").map(cb=>cb({
    origin:context.location.origin,source:context.parent,data:{type:"bot:workspace-resumed",
      account:context.embeddedAccount,cohort:context.currentCohort.id,recheck}})));
  const enqueued=()=>calls.filter(call=>call.path==="cataract/queue").map(c=>[c.values.action,c.values.mrn]);
  let phase="completed";
  respond=async path=>path==="cataract/status"?{
    members:summary().members.map(item=>({...item,ready:false,attempted:false})),
    queue:{state:phase,pending:[]}}:{};
  await resume();
  assert.deepEqual(enqueued(),[],"returning the same day queued the entire list");
  day="2026-02-02";
  await resume(false);
  assert.deepEqual(enqueued(),[],"restoring for a handoff scheduled the previous list");
  await resume();
  assert.deepEqual(enqueued(),[["start","TEST001"]]);
  respond=async()=>summary();
  await ui.refreshStatus({force:true});await ui.autoStart();
  day="2026-02-03";
  respond=async path=>path==="cataract/status"?{
    members:summary().members.map(item=>({...item,ready:false,attempted:false})),
    queue:{state:phase,pending:[]}}:{};
  await resume();
  assert.deepEqual(enqueued(),[["start","TEST001"],["start","TEST001"]]);
  phase="paused";day="2026-02-04";await resume();
  phase="completed";day="2026-02-05";context.sharedStatus={online:false};await resume();
  context.sharedStatus=null;context.config.read_only=true;await resume();
  context.config.read_only=false;
  context.config.eye_offline=true;ui.layout();await resume();
  assert.equal($("#cataractUpdate").hidden,true);
  context.config.eye_offline=false;ui.layout();
  assert.equal(enqueued().length,2,"paused, offline or read-only re-entry queued work");
  context.workspaceVisible=false;await resume();
  context.workspaceVisible=true;
  assert.equal(enqueued().length,2,"hidden frame queued work");
  await patientButton("TEST002").click();
  await new Promise(resolve=>setImmediate(resolve));
  assert.deepEqual(enqueued().at(-1),["selected","TEST002"]);
  $("#analysisPatient").value="TEST001";
  // An append can keep the same frame and arrive before its status cache expires.
  let admitted=false;
  respond=async path=>{
    if(path==="cataract/queue"){admitted=true;return {};}
    return {members:summary().members.map(item=>({...item,ready:false,attempted:false})),
      queue:{state:"waiting",pending:admitted?["TEST001","TEST002"]:["TEST001"]}};
  };
  const savedMembers=context.currentCohort.members;
  context.currentCohort.members=savedMembers.slice(0,1);
  const outdated=deferred(),fresh=respond;
  respond=()=>outdated.promise;
  const priorRead=ui.refreshStatus({force:true});
  context.currentCohort.members=savedMembers;
  const append=ui.autoStart();
  $("#analysisPatient").value="TEST002";
  respond=fresh;
  outdated.resolve({members:[{mrn:"TEST001",ready:false}],queue:{state:"waiting",pending:["TEST001"]}});
  await Promise.all([priorRead,append]);
  assert.equal(admitted,true,"append during another patient's wait did not start the whole list");
  assert.deepEqual(enqueued().at(-1),["start","TEST002"],"switching patients cancelled the batch");
  $("#analysisPatient").value="TEST001";
  const afterAppend=enqueued().length;
  await ui.autoStart();assert.equal(enqueued().length,afterAppend,"already queued members started twice");
  updates.length=0;

  respond=async()=>({members:[{mrn:"TEST001",ready:true,data_revision:"r2"},{mrn:"TEST002",ready:true,data_revision:"r1"}],queue:{state:"completed",pending:[]}});
  await ui.refreshStatus({force:true});
  assert.equal(ui.cachedResult(values("TEST001")),null,"changed data kept stale SOAP/numeric");
  assert.equal(ui.cachedResult(values("TEST002")).member.mrn,"TEST002","unrelated patient's cache was discarded");
  assert.equal(updates.length,1);

  response=deferred();respond=()=>response.promise;
  const previousValues=values("TEST001"), late=ui.readResult(previousValues);
  context.currentCohort={...context.currentCohort,id:"c".repeat(32)};ui.layout();
  response.resolve(data("TEST001"));await late;
  assert.equal(ui.cachedResult(previousValues),null,"old collection's response restored discarded data");
  respond=async()=>data("TEST001","r3");await ui.readResult(values("TEST001"));
  response=deferred();respond=()=>response.promise;
  const oldPoll=ui.refreshStatus({force:true});
  context.currentCohort={...context.currentCohort,id:"d".repeat(32)};ui.layout();
  response.resolve(summary("r4"));assert.equal(await oldPoll,null,"old collection's status overwrote current status");
  assert.equal(ui.cachedResult(values("TEST001")),null);

  respond=async()=>({members:[
    {mrn:"TEST001",ready:false,attempted:true,pending_items:["檢查報告或附件"]},
    {mrn:"TEST002",ready:false,attempted:true,resume_run_id:"retry",pending_items:["單次數值","眼科 SOAP"]}
  ],queue:{state:"completed",pending:[]}});
  await ui.refreshStatus({force:true});await ui.autoStart();
  assert.match(patientButton("TEST001").title,/待補查 · 待補：檢查報告或附件/);
  assert.match(patientButton("TEST002").getAttribute("aria-label"),/部分待續跑 · 待補：單次數值、眼科 SOAP/);
  assert.equal(patientButton("TEST002").children.at(-1).textContent,"待補：單次數值、眼科 SOAP");
  await patientButton("TEST002").click();
  assert.equal(pending,0,"partial failure was implicitly retried");
  $("#analysisPatient").value="TEST001";
  response=deferred();respond=()=>response.promise;
  const cleared=ui.readResult(values("TEST001"));
  for(const receive of messages.get("message"))receive({origin:context.location.origin,source:context.parent,
    data:{type:"bot:data-cleared",account:context.embeddedAccount,mrns:["TEST001"]}});
  response.resolve(data("TEST001","deleted"));await cleared;
  assert.equal(ui.cachedResult(values("TEST001")),null,"in-flight response restored cleared local data");
  const toggle=$("#cataractPatientsToggle");
  assert.equal(toggle.children.length,1,"collapse control has no decorative arrow");assert.equal(toggle.children[0].getAttribute("aria-hidden"),"true");
  $("#analysisPatientRows").scrollTop=75;await toggle.click();assert.equal($("#cataractPatients").hidden,true);assert.equal(toggle.getAttribute("aria-expanded"),"false");
  await toggle.click();assert.equal($("#cataractPatients").hidden,false);assert.equal($("#analysisPatientRows").scrollTop,75);assert.equal(toggle.getAttribute("aria-expanded"),"true");
  let queueState="running";
  const queued=()=>({members:[{mrn:"TEST001",ready:true},{mrn:"TEST002",ready:false,attempted:true}],
    queue:{state:queueState,pending:["TEST002"],active_mrn:queueState==="running"?"TEST002":""}});
  respond=async(path,values)=>{if(path==="cataract/queue"){queueState=values.action==="pause"?"paused":"running";return {};}return queued();};
  await ui.refreshStatus({force:true});
  const queueControls=()=>$("#analysisPatientQueue").children.find(node=>node.className==="cataract-queue-controls");
  const bar=queueControls().children[0].children.find(node=>node.tagName==="PROGRESS");
  assert.equal(bar.max,2);assert.equal(bar.value,1,"incomplete/attempted patient was counted as saved");
  assert.equal(bar.getAttribute("aria-label"),"本集合已保存病人");assert.equal(bar.getAttribute("aria-valuetext"),"1 / 2 位已保存");
  let queueToggle=queueControls().children[1];assert.equal(queueToggle.getAttribute("aria-label"),"暫停背景抓取");
  assert.equal(queueToggle.children[0].className,"cataract-queue-icon is-pause");assert.equal(queueToggle.children[0].getAttribute("aria-hidden"),"true");
  context.sharedStatus={online:false};ui.renderPatients();
  queueToggle=queueControls().children[1];assert.equal(queueToggle.disabled,false,"connection loss blocked pausing");
  await queueToggle.click();assert.equal(calls.filter(call=>call.path==="cataract/queue").at(-1).values.action,"pause");
  queueToggle=queueControls().children[1];assert.equal(queueToggle.getAttribute("aria-label"),"繼續背景抓取");assert.equal(queueToggle.children[0].className,"cataract-queue-icon is-play");
  assert.equal(queueToggle.disabled,true,"offline queue allowed resume");
  context.sharedStatus={online:true};ui.renderPatients();
  queueToggle=queueControls().children[1];assert.equal(queueToggle.disabled,false);
  await queueToggle.click();assert.equal(calls.filter(call=>call.path==="cataract/queue").at(-1).values.action,"resume");assert.equal(pending,0);
  const checkbox=handoffCheck("TEST002");checkbox.checked=true;checkbox.emit("change");
  assert.equal($("#analysisPatient").value,"TEST001","checking a patient changed the result in view");
  assert.equal($("#analysisSelectionCount").textContent,"已選 1 位");
  $("#analysisHandoffSelected").emit("click");
  const cataractHandoff=posted.at(-1);
  assert.equal(cataractHandoff.origin,context.location.origin);
  assert.equal(cataractHandoff.message.type,"bot:analysis-handoff");
  assert.equal(cataractHandoff.message.account,context.embeddedAccount);
  assert.equal(cataractHandoff.message.cohort,context.currentCohort.id);
  assert.equal(cataractHandoff.message.module,"cataract");
  assert.deepEqual([...cataractHandoff.message.mrns],["TEST002"]);
  await ui.refreshStatus({force:true});assert.equal(handoffCheck("TEST002").checked,true,"queue polling erased selection");
  context.config.read_only=true;ui.renderPatients();assert.equal(queueControls().children[1].disabled,true);
  assert.equal(handoffCheck("TEST002").disabled,true);assert.equal($("#analysisHandoffSelected").disabled,true);
  $("#analysisHandoffSelected").emit("click");assert.equal(posted.at(-1),cataractHandoff);
  context.config.read_only=false;
  $("#analysisView").value="retina";ui.layout();
  assert.equal($("#cataractPatients").hidden,false,"retina has no patient rail");assert.equal($("#cataractUpdate").hidden,true);
  assert.equal(handoffCheck("TEST002").checked,false,"retina inherited cataract selections");
  const beforeRetinaCalls=calls.length,beforeRetinaUpdates=updates.length;
  await patientButton("TEST002").click();
  assert.equal($("#analysisPatient").value,"TEST002");assert.equal(updates.length,beforeRetinaUpdates+1);assert.equal(calls.length,beforeRetinaCalls,"retina selection touched the cataract queue");
  ui.renderPatients();assert.ok($("#analysisSelectedPatient").textContent.includes("TEST002"),"retina header lost the selected patient identity");
  await toggle.click();assert.equal($("#analysisSelectedPatient").hidden,false,"collapsed retina rail hid the patient identity");await toggle.click();
  handoffCheck("TEST001").checked=true;handoffCheck("TEST001").emit("change");
  $("#analysisHandoffSelected").emit("click");assert.equal(posted.at(-1).message.module,"retina");
  $("#analysisSelectionClear").emit("click");assert.equal(handoffCheck("TEST001").checked,false);
  assert.equal($("#analysisHandoffSelected").disabled,true);
  handoffCheck("TEST001").checked=true;handoffCheck("TEST001").emit("change");
  context.currentCohort={...context.currentCohort,id:"e".repeat(32)};ui.layout();
  assert.equal(handoffCheck("TEST001").checked,false,"new cohort inherited handoff selection");
  $("#analysisView").value="surgery";ui.layout();const beforeSurgeryUpdates=updates.length;
  assert.equal($("#analysisPatientActions").hidden,false);
  handoffCheck("TEST002").checked=true;handoffCheck("TEST002").emit("change");
  $("#analysisHandoffSelected").emit("click");
  assert.equal(posted.at(-1).message.module,"surgery");
  assert.deepEqual(Array.from(posted.at(-1).message.mrns),["TEST002"]);
  assert.deepEqual(surgeryFocus,[],"checking a patient changed the surgery editor");
  await patientButton("TEST001").click();
  assert.deepEqual(surgeryFocus,["TEST001"]);assert.equal(updates.length,beforeSurgeryUpdates,"surgery navigation rebuilt unsaved candidate editors");assert.equal(calls.length,beforeRetinaCalls);
  assert.equal(patientButton("TEST001").getAttribute("aria-current"),"true");
  console.log("Patient cache, request coalescing, completed queue suppression and stale context checks passed.");
}
main().catch(error=>{console.error(error);process.exitCode=1;});
