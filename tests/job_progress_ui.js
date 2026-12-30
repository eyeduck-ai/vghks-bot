"use strict";
// Synthetic publisher, no network or patient records.
const assert = require("node:assert/strict");
const {surface} = require("./review_ui.js");
const account = "a".repeat(32), other = "b".repeat(32);

function setup(docked=true,fetch=()=>{throw new Error("rendering must not issue an HTTP request");}) {
  const {context:c, node, run, $} = surface();
  const updates = [], notices = [], actions = [];
  let clock = Date.parse("2026-04-06T15:00:00Z");
  Object.assign(c, {
    parent:c.window, URL, location:{search:"",origin:"http://localhost",href:"http://localhost/"},
    Date:class extends Date {static now(){return clock;}},
    CustomEvent:class {constructor(type,{detail}){this.type=type;this.detail=detail;}},
    setTimeout:()=>0
  });
  Object.assign(c.document, {
    body:node("body"), querySelectorAll:()=>[], querySelector:()=>null, addEventListener(){},
    createElement:tag=>Object.assign(node(tag),{ownerDocument:c.document})
  });
  Object.assign(c.window, {
    addEventListener(){}, dispatchEvent:event=>actions.push(event.detail),fetch
  });
  if (docked) c.window.UtilityDock = {
    attach:(slot,card)=>{assert.equal(slot,"progress");if(!card.parentElement)c.document.body.append(card);},
    sync(){}, context(){},
    update:(slot,summary)=>{assert.equal(slot,"progress");updates.push({...summary});},
    notify:(text,options)=>notices.push({text,...options})
  };
  run("vghks_bot/static/progress.js");
  const progress = c.window.JobProgress;
  progress.context(account);
  return {progress, updates, notices, actions, card:$("#floatingJobProgress"),fetch:c.window.fetch,
    now:()=>new Date(clock).toISOString(), advance:ms=>{clock+=ms;}};
}

async function detailsAndActions() {
  const {progress,updates,notices,actions,card,now} = setup();
  const secret = "PRIVATE-SYNTHETIC";
  const first = {id:"first",name:secret,kind:"review",status:"running",revision:1,
    progress:{done:1,total:4,unit:"位",stage:secret}};
  progress.publish(first);
  assert.deepEqual(updates.at(-1), {active:true,done:1,total:4,label:"病歷檢閱"});
  assert.equal(card.classList.contains("minimized"),false);
  assert.equal(card.querySelectorAll(".floating-job-row").length,1);
  assert.deepEqual(card.querySelectorAll("button").map(b=>b.textContent),["暫停","爬蟲紀錄"]);
  const stop = card.querySelector("button");
  await stop.emit("click");
  assert.equal(actions.at(-1).action,"stop");
  assert.equal(actions.at(-1).run._owner,account);
  progress.publish({...first,id:"second",progress:{done:2,total:3,unit:"位"}});
  assert.equal(card.querySelectorAll(".floating-job-row").length,2);
  assert.deepEqual(updates.at(-1), {active:true,done:3,total:7,label:"資料抓取 2 項"});
  progress.publish({...first,id:"second",progress:{done:1,total:3,unit:"天"}});
  assert.equal(updates.at(-1).total,0,"different units must not be combined");
  progress.publish({id:"second",status:"running",progress:{done:1,total:null}});
  assert.equal(updates.at(-1).total,0);
  const done = {id:"second",status:"completed",revision:2,finished_at:now()};
  progress.publish(done);
  progress.publish(done);
  progress.publish({...first,id:"second"});
  assert.equal(updates.at(-1).total,4);
  assert.deepEqual(notices,[{text:"病歷檢閱已完成",issue:false,source:"progress"}]);
  progress.publish({id:"first",status:"partial",revision:2,message:secret,finished_at:now()});
  assert.equal(updates.at(-1).active,false);
  assert.deepEqual(notices.at(-1),{text:"病歷檢閱部分完成",issue:true,source:"progress"});
  await card.querySelectorAll("button").find(b=>b.textContent==="續跑").emit("click");
  assert.equal(actions.at(-1).action,"resume");
  progress.publish({...first,revision:3});
  progress.publish({id:"first",revision:4,status:"failed",error_code:"PRQ_ACCESS_REVIEW_REQUIRED",finished_at:now()});
  assert.deepEqual(notices.at(-1),{text:"病歷檢閱等待授權",issue:true,source:"progress"});
  assert.equal(notices.length,3);
  const payload=JSON.stringify([updates,notices]);
  assert.ok(!payload.includes(secret)&&!payload.includes(account)&&!payload.includes("first"));
  progress.context(account,true);
  assert.ok(card.querySelectorAll("button").every(b=>b.textContent==="爬蟲紀錄"));
}

function transitions() {
  const {progress,updates,notices,card,now,advance} = setup();
  const active = {id:"one",kind:"list",revision:1,status:"running",counts:{days_done:2,days_total:5}};
  const end = {id:"one",revision:2,status:"failed",finished_at:now()};
  progress.publish({...end,id:"prior"});
  assert.equal(notices.length,0,"initial history must be quiet");
  progress.publish(active);
  assert.equal(updates.at(-1).done,2);
  progress.context(other);
  assert.equal(card.hidden,true);
  assert.equal(updates.at(-1).active,false);
  progress.publish({...active,id:"cross"},account);
  progress.publish({...end,id:"cross"},account);
  progress.context(account);
  progress.publish(end);
  assert.equal(notices.length,0,"account changes must not replay a previous job");
  progress.publish({...active,id:"old"});
  advance(60000);
  progress.publish({...end,id:"old"});
  assert.equal(notices.length,0,"expired completion must not notify");
  progress.publish({...active,id:"fresh"});
  progress.publish({...end,id:"fresh",finished_at:now()});
  assert.deepEqual(notices,[{text:"門診清單失敗",source:"progress",issue:true}]);
  advance(16000);
  progress.context(account);
  assert.equal(card.hidden,true);
}

async function standalone() {
  const {progress,card}=setup(false);
  progress.publish({id:"local",kind:"history",status:"queued"});
  assert.equal(card.classList.contains("minimized"),true);
  assert.equal(card.querySelectorAll(".floating-job-row").length,0);
  await card.querySelector("button").emit("click");
  assert.equal(card.querySelectorAll(".floating-job-row").length,1);
}

async function delayedStatus() {
  let release;
  const {progress,notices,fetch,now}=setup(true,()=>new Promise(resolve=>{release=resolve;}));
  const pending=fetch("/api/accounts/"+account+"/status");
  progress.context(other);
  progress.context(account);
  release(new Response(JSON.stringify({tasks:[{id:"before-switch",kind:"review",status:"running"}]})));
  await pending;
  progress.publish({id:"before-switch",status:"completed",finished_at:now()});
  assert.equal(notices.length,0,"a response from the previous account view armed a notification");
}

(async()=>{await detailsAndActions();transitions();await standalone();await delayedStatus();})()
  .catch(error=>{console.error(error);process.exitCode=1;});
