"use strict";
const assert = require("node:assert/strict");
const {surface} = require("./review_ui.js");
const {context:c,node,run} = surface();
c.document.createElement = node;
let card;
const updates = [], notices = [];
c.window.UtilityDock = {
  attach(id,element,order) {
    assert.equal(id,"capture");
    assert.equal(order,1);
    assert.equal(card,undefined,"the same card should be reused");
    card=element;
  },
  update(id,state) {
    assert.equal(id,"capture");
    updates.push({...state});
  },
  notify(message,options) {
    assert.equal(typeof message,"string");
    notices.push({message,...options});
  }
};
run("vghks_bot/static/capture-progress.js");
const ui = c.window.CaptureProgress;
const get = selector => card.querySelector(".capture-"+selector);
const jobs = [{tool:"retina",jobs:2,running:1,done:3,total:10}];
const completed = {key:"one",tool:"retina",state:"completed",age:0};
const publish = (sample,active=[],notices=[],context="db") => ui.update({sample,active,notices,context},"db");
publish(1,[],[{...completed,age:100}]);
assert.equal(card,undefined);
assert.equal(notices.length,0);
publish(3,jobs);
assert.ok(ui.active());
assert.deepEqual(updates.at(-1),{active:true,done:3,total:10,label:"IVI OCR"});
assert.equal(get("count").textContent,"3 / 10 張");
assert.equal(get("meter").value,3);
assert.equal(get("toggle"),null);
assert.equal(get("notice"),null);
assert.equal(get("dismiss"),null);
assert.ok(!get("details").hidden,"opening the dock must show details immediately");
assert.equal(get("line").children[1].textContent,"1 項排隊中");
publish(2,[],[{...completed,key:"stale"}]);
publish(4,[],[{...completed,key:"wrong"}],"old-database");
assert.ok(ui.active());
assert.equal(notices.length,0);
assert.equal(updates.length,1);
publish(5,[...jobs,{tool:"other",jobs:1,running:1}],[{...completed,key:"mid"}]);
assert.equal(get("label").textContent,"背景辨識");
assert.deepEqual(updates.at(-1),{active:true,done:0,total:0,label:"背景辨識"});
assert.equal(get("meter").getAttribute("value"),null);
assert.equal(get("meter").getAttribute("max"),null);
assert.equal(notices.length,0,"an active tool should not announce individual completions");
assert.equal(card.querySelectorAll(".capture-line")[1].children[0].textContent,"其他帳號的本機辨識");
publish(5.5,[...jobs,{tool:"glaucoma",jobs:1,running:1,done:1,total:4}]);
assert.deepEqual(updates.at(-1),{active:true,done:0,total:0,label:"背景辨識"});
const done = {...completed,key:"last"};
publish(6,[],[done]);
assert.ok(!ui.active());
assert.deepEqual(notices,[{message:"IVI OCR 已完成",issue:false,source:"capture"}]);
assert.deepEqual(updates.at(-1),{active:false,done:0,total:0,label:""});
assert.ok(card.hidden);
ui.reset();
publish(7,[],[{...done,tool:"other"}]);
assert.equal(notices.length,1,"switching accounts replayed a completion");
for (const [state,label] of [["partial","部分完成"],["failed","失敗"]]) {
  publish(state==="partial"?8:9,[],[{...done,key:state,tool:"cataract",state}]);
  assert.deepEqual(notices.at(-1),{message:"白內障 PDF 擷取 "+label+"，請回原工具檢查",issue:true,source:"capture"});
  assert.ok(card.hidden);
}
publish(10,[],[{...done,key:"first",tool:"other"},{...done,key:"second",tool:"other"},
  {...done,key:"stopped",state:"paused"}]);
assert.deepEqual(notices.at(-1),{message:"其他帳號的本機辨識 2 項已完成",issue:false,source:"capture"});
publish(11,[{tool:"glaucoma",jobs:1,running:0,total:0,done:0}]);
assert.deepEqual(updates.at(-1),{active:true,done:0,total:0,label:"青光眼 OCR"});
assert.equal(get("count").textContent,"1 項排隊中");
ui.reset();
assert.ok(card.hidden);
assert.equal(get("label").textContent,"");
assert.equal(get("details").children.length,0);
assert.equal(notices.length,4);
