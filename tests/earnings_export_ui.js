"use strict";
// Exercise the shipped export and request lifecycle with synthetic reports and clocks.
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync("vghks_bot/static/bot.html","utf8"),script=fs.readFileSync("vghks_bot/static/earnings.js","utf8"),bot=fs.readFileSync("vghks_bot/static/bot.js","utf8");
const clinical=fs.readFileSync("vghks_bot/static/clinical-ui.js","utf8");
const tick=async()=>{for(let i=0;i<40;i++)await Promise.resolve();};
const deferred=()=>{let resolve,reject;const promise=new Promise((done,fail)=>{resolve=done;reject=fail;});return {promise,resolve,reject};};
const reports=[{id:"PERF_1",kind:"performance",period:"11509",month:"2026-09",version_count:1},{id:"PERF_2",kind:"performance",period:"11510",month:"2026-10",version_count:1},{id:"PAY_1",kind:"payroll",period:"11510",month:"2026-10",version_count:1}];
const names={performance:"醫療績點明細",payroll:"專勤工作獎金明細"};
const overview=()=>({view:"active",has_archive:false,total:reports.length,reports,months:["2026-10","2026-09"],tasks:[],credentials:{configured:true,remembered:true},monitor:null});
const exported=values=>({files:reports.filter(row=>values.ids.includes(row.id)).map(row=>({kind:row.kind,filename:`VGHKS-${names[row.kind]}_${row.month.replace("-","")}.${values.format}`,mime:"application/json",content:JSON.stringify({reports:[row]})}))});

function surface(){
 const ids=new Map(),calls=[],created=new Map(),revoked=[],timers=new Map(),clicks=[];let timerId=0,urlId=0,handler=async(path,values)=>{if(path.endsWith("/overview"))return overview();if(path.endsWith("/export"))return exported(values);throw new Error("Unexpected synthetic request "+path);};
 class Element{
  constructor(tag){this.tagName=tag.toUpperCase();this.children=[];this.parentElement=null;this.dataset={};this.attributes={};this.events=new Map();this._text="";this.value="";this.checked=false;this.disabled=false;this.hidden=false;this.className="";
   this.classList={add:name=>this.classList.toggle(name,true),toggle:(name,active)=>{this.className=this.className.split(/\s+/).filter(value=>value&&value!==name).concat(active?[name]:[]).join(" ");}};
  }
  get id(){return this._id;}set id(value){this._id=value;ids.set(value,this);}
  get textContent(){return this._text+this.children.map(child=>child.textContent).join("");}set textContent(value){this.replaceChildren();this._text=String(value);}
  get isConnected(){return this===body||!!this.parentElement?.isConnected;}
  setAttribute(name,value){this.attributes[name]=String(value);if(name==="id")this.id=value;}
  getAttribute(name){return this.attributes[name]??null;}
  removeAttribute(name){delete this.attributes[name];}
  append(...children){for(const child of children){if(child.parentElement)child.remove();child.parentElement=this;this.children.push(child);}}
  replaceChildren(...children){for(const child of this.children)child.parentElement=null;this.children=[];this._text="";this.append(...children);}
  remove(){if(this.parentElement){const parent=this.parentElement;parent.children.splice(parent.children.indexOf(this),1);this.parentElement=null;}}
  after(child){const parent=this.parentElement;child.parentElement=parent;parent.children.splice(parent.children.indexOf(this)+1,0,child);}
  contains(child){return this===child||this.all().includes(child);}
  all(){return this.children.flatMap(child=>[child,...child.all()]);}
  querySelectorAll(selector){return this.all().filter(child=>selector==="a[download]"?child.tagName==="A"&&!!child.download:child.tagName===selector.toUpperCase());}
  addEventListener(type,callback){this.events.set(type,[...(this.events.get(type)||[]),callback]);}
  async emit(type){if(type==="click"&&this.disabled)return;document.activeElement=this;await Promise.all((this.events.get(type)||[]).map(callback=>callback({target:this,preventDefault(){}})));await tick();}
  click(){clicks.push(this);return this.emit("click");}
 }
 const body=new Element("body"),document={body,activeElement:body,createElement:tag=>new Element(tag),createElementNS:(namespaceURI,tag)=>Object.assign(new Element(tag),{namespaceURI})};
 for(const match of html.matchAll(/<([\w-]+)[^>]*\bid="([^"]+)"[^>]*>/g)){const element=new Element(match[1]);element.id=match[2];body.append(element);}
 const node=(tag,text,cls)=>{const element=new Element(tag);if(text!==undefined)element.textContent=text;if(cls)element.className=cls;return element;};
 const context={window:{addEventListener(){},LocalSession:{headers:()=>({"X-Local-Session":"synthetic"})}},document,root:{read_only:false,csrf:"synthetic",context:"DB_A"},work:{online:false,tasks:[]},account:"ACCOUNT_A",epoch:0,DOMException,AbortController,Blob,console,
  URL:{createObjectURL(blob){const url="blob:synthetic/"+(++urlId);created.set(url,blob);return url;},revokeObjectURL(url){revoked.push(url);}},
  setTimeout(callback,delay){timers.set(++timerId,{callback,delay});return timerId;},clearTimeout(id){timers.delete(id);},
  $:selector=>ids.get(selector.slice(1)),node,Node:Element,Option:function(text,value){const option=node("option",text);option.value=value;return option;},
  check:(label,checked,change)=>{const input=node("input");input.type="checkbox";input.checked=checked;input.setAttribute("aria-label",label);input.addEventListener("change",()=>change(input.checked));return input;},
  table:(headers,rows)=>{const table=node("table");for(const values of rows){const row=node("tr");for(const value of values)row.append(value instanceof Element?value:node("td",value));table.append(row);}return table;},
  empty:text=>node("p",text),Choices:{sync(){}},JobProgress:{visible:()=>false},inProgress:new Set(["running","queued"]),labels:{},
  cataractScroll:null,draftTimer:null,manualLookup:{reset(){}},manualErrors:new Map(),$$:()=>[],loginFields:(key,reveal)=>{context.entryOptions={key,reveal};},
  say:(message,error=false)=>{const target=ids.get(error?"notice":"toast");target.textContent=message;target.hidden=false;},
  fetch:async(path,options)=>{const values=options.body===undefined?undefined:JSON.parse(options.body);calls.push({path,values,options});const result=await handler(path,values,options);return {ok:result?.syntheticError===undefined,json:async()=>result?.syntheticError?{error:result.syntheticError}:result};},
 };
 vm.createContext(context);
 const first=bot.indexOf("async function act("),last=bot.indexOf("const time=",first);
 assert.ok(first>=0&&last>first,"Could not locate the production request/action helpers");
 const entryFirst=bot.indexOf("function showEntry("),entryLast=bot.indexOf("async function login(",entryFirst);
 assert.ok(entryFirst>=0&&entryLast>entryFirst,"Could not locate the production login-entry helper");
 vm.runInContext(bot.slice(bot.indexOf("const iconPaths="),bot.indexOf("function patientChip(")),context);
 vm.runInContext(bot.slice(first,last),context);vm.runInContext(clinical,context);
 vm.runInContext(script,context);vm.runInContext(bot.slice(entryFirst,entryLast),context);
 const s={context,ui:context.window.Earnings,q:id=>ids.get(id),calls,created,revoked,timers,clicks,handle:callback=>{handler=callback;},exports:()=>calls.filter(call=>call.path.endsWith("/export")),
  downloadButton(id){const row=reports.find(report=>report.id===id);return ids.get("earningsReports").querySelectorAll("button").find(button=>button.getAttribute("aria-label")===`下載 ${row.month} ${names[row.kind]} JSON`);},
  async select(chosen){for(const row of reports){const box=ids.get("earningsReports").querySelectorAll("input").find(input=>input.attributes["aria-label"]===`選取 ${names[row.kind]} ${row.period}`);box.checked=chosen.includes(row.id);await box.emit("change");}},
  async timeout(){const timeout=[...timers].find(([,value])=>value.delay===60000);assert.ok(timeout,"Export did not install its 60-second timeout");timers.delete(timeout[0]);timeout[1].callback();await tick();}};
 return s;
}

async function oneClickPerRow(){
 const s=surface();await s.ui.open();
 assert.equal(s.q("earningsExportJson"),undefined);assert.equal(s.q("earningsExportCsv"),undefined);
 const button=s.downloadButton("PERF_1");assert.match(button.title,/2026-09.*醫療績點明細.*JSON/);
 assert.equal(button.getAttribute("aria-label"),button.title);assert.ok(button.className.includes("icon-button"));
 assert.equal(button.querySelectorAll("svg")[0].getAttribute("aria-hidden"),"true");
 assert.equal(s.q("earningsDelete").disabled,true);
 await button.emit("click");
 await s.select(["PERF_1","PAY_1"]);assert.equal(s.q("earningsDelete").disabled,false);
 await s.downloadButton("PERF_2").emit("click");await s.downloadButton("PAY_1").emit("click");
 assert.deepEqual(s.exports().map(call=>call.values),["PERF_1","PERF_2","PAY_1"].map(id=>({ids:[id],format:"json",view:"active"})));
 assert.deepEqual(s.clicks.map(link=>link.download),["VGHKS-醫療績點明細_202609.json","VGHKS-醫療績點明細_202610.json","VGHKS-專勤工作獎金明細_202610.json"]);
 for(const [index,link] of s.clicks.entries()){
  const blob=s.created.get(link.href),payload=JSON.parse(await blob.text());
  assert.equal(blob.type,"application/json");assert.deepEqual(payload.reports,[reports[index]]);
  assert.equal(link.isConnected,false,"A hidden download anchor was left in the page");
 }
 await s.downloadButton("PERF_1").emit("click");assert.equal(s.clicks.at(-1).download,s.clicks[0].download);
 await s.timeout();assert.deepEqual(s.revoked,[s.clicks[0].href]);
 s.ui.reset();assert.equal(s.revoked.length,4);assert.equal(s.timers.size,0);
}

async function pendingRenderAndErrorRetry(){
 const s=surface(),gate=deferred();let waiting=true;
 s.handle(async(path,values)=>{if(path.endsWith("/overview"))return overview();if(waiting&&values.ids[0]==="PERF_1")return gate.promise;return exported(values);});
 await s.ui.open();const button=s.downloadButton("PERF_1"),pending=button.emit("click");await tick();
 assert.ok(s.exports()[0].options.signal instanceof AbortSignal,"Request helper dropped the export abort signal");
 assert.equal(button.disabled,true);assert.equal(button.getAttribute("aria-busy"),"true");
 await s.ui.poll();await s.select(["PAY_1"]);assert.equal(s.downloadButton("PERF_1"),button);assert.equal(button.disabled,true,"Polling/render cleared in-flight JSON state");
 await button.emit("click");assert.equal(s.exports().length,1,"A busy row started a duplicate download");
 await s.downloadButton("PAY_1").emit("click");assert.equal(s.clicks[0].download,"VGHKS-專勤工作獎金明細_202610.json");
 gate.resolve({syntheticError:"合成匯出失敗"});await pending;assert.match(s.q("notice").textContent,/合成匯出失敗/);
 assert.equal(button.disabled,false);assert.equal(button.getAttribute("aria-busy"),null);
 waiting=false;await button.emit("click");assert.deepEqual(s.exports()[2].values.ids,["PERF_1"]);
 assert.equal(s.clicks[1].download,"VGHKS-醫療績點明細_202609.json");
}

async function timeoutAndLateResponse(){
 const s=surface(),gate=deferred();let waiting=true;
 s.handle(async(path,values,options)=>{if(path.endsWith("/overview"))return overview();if(!waiting)return exported(values);return new Promise((resolve,reject)=>{options.signal.addEventListener("abort",()=>reject(options.signal.reason||new DOMException("Aborted","AbortError")),{once:true});gate.promise.then(resolve,reject);});});
 await s.ui.open();const button=s.downloadButton("PERF_1"),pending=button.emit("click");await tick();await s.timeout();await pending;
 assert.equal(s.exports()[0].options.signal.aborted,true);assert.match(s.q("notice").textContent,/匯出逾時/);
 assert.equal(button.disabled,false);assert.equal(button.dataset.busy,undefined);
 waiting=false;await button.emit("click");gate.resolve(exported({ids:["PERF_1"],format:"json"}));await tick();
 assert.equal(s.clicks.length,1,"A late timed-out response started a second download");assert.equal(s.timers.size,1,"Only the file URL cleanup timer should remain");
}

async function resetDiscardsOldScope(){
 const s=surface(),gate=deferred();let waiting=true;
 s.handle(async(path,values)=>{if(path.endsWith("/overview"))return overview();return waiting?gate.promise:exported(values);});
 await s.ui.open();const pending=s.downloadButton("PERF_1").emit("click");await tick();s.ui.reset();
 assert.equal(s.exports()[0].options.signal.aborted,true,"Reset did not cancel the old scope's export");
 gate.resolve(exported({ids:["PERF_1"],format:"json"}));await pending;assert.equal(s.clicks.length,0,"A late old-scope response downloaded salary data");
 waiting=false;await s.ui.open();await s.downloadButton("PAY_1").emit("click");assert.equal(s.clicks[0].download,"VGHKS-專勤工作獎金明細_202610.json");
}

async function loginEntryClearsExports(){
 const ready=surface();await ready.ui.open();await ready.downloadButton("PERF_1").emit("click");await ready.downloadButton("PAY_1").emit("click");const urls=ready.clicks.map(link=>link.href);
 ready.context.showEntry("ACCOUNT_A",false);assert.deepEqual(ready.revoked,urls,"Logging out retained a live salary object URL");assert.equal(ready.timers.size,0);
 assert.equal(ready.context.account,"");assert.equal(ready.context.epoch,1);assert.deepEqual(ready.context.entryOptions,{key:"ACCOUNT_A",reveal:false});assert.equal(ready.q("shell").hidden,true);assert.equal(ready.q("entry").hidden,false);
 const waiting=surface();waiting.handle(async(path,_values,options)=>{if(path.endsWith("/overview"))return overview();return new Promise((_resolve,reject)=>options.signal.addEventListener("abort",()=>reject(options.signal.reason),{once:true}));});
 await waiting.ui.open();const pending=waiting.downloadButton("PERF_1").emit("click");await tick();waiting.context.showEntry();
 assert.equal(waiting.exports()[0].options.signal.aborted,true,"Login entry did not cancel a pending salary export");await pending;
 assert.equal(waiting.clicks.length,0);assert.equal(waiting.q("notice").textContent,"","A cancelled old-account export displayed an error on the login screen");assert.equal(waiting.timers.size,0);
}

(async()=>{await oneClickPerRow();await pendingRenderAndErrorRetry();await timeoutAndLateResponse();await resetDiscardsOldScope();await loginEntryClearsExports();console.log("Earnings row downloads, cancellation and retry checks passed");})().catch(error=>{console.error(error);process.exitCode=1;});
