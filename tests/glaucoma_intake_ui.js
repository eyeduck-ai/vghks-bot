"use strict";
// Run the real queue and date controls without a hospital or a clinical chart.
const assert = require("node:assert/strict");
const {surface} = require("./review_ui.js");
const flush = () => new Promise(resolve => setImmediate(resolve));

async function scenario({paused=false, online=true, readOnly=false}={}) {
  const {context:c, $, node, run} = surface(), requests = [];
  c.window.parent = c.window;
  c.window.addEventListener = () => {};
  run("vghks_bot/static/clinical-ui.js");
  const taipeiDay = c.window.ClinicalUI.taipeiDay;
  let day = taipeiDay(new Date("2026-02-28T15:59:59Z"));
  assert.equal(day,"2026-02-28");
  const completed = new Map([["A",day],["B",day]]);
  const proto = Object.getPrototypeOf(node("div"));
  proto.close = function(){this.open=false;};
  proto.showModal = function(){this.open=true;};
  const form = node("form");
  form.elements = {start:node("input"),end:node("input")};
  form.append(node("fieldset"));
  $("#r-range").append(form);
  $("#g-filters").elements = {start:node("input"),end:node("input")};
  Object.assign(c,{
    location:{search:"?account=synthetic&cohort=list"}, matchMedia:()=>({matches:false}),
    document:{querySelector:$,querySelectorAll:()=>[],createElement:node,body:node("body"),
      createDocumentFragment:()=>node("fragment"),addEventListener(){}},
    LocalSession:{headers:()=>({})},FileCompare:{context(){}},GlaucomaTrend:{labels:{}},
    GlaucomaCapture:{create:()=>({attach(){},pause(){}})},
    ClinicalUI:{taipeiDay:()=>day,patientName:name=>name,patientFacts:()=>()=>{},
      configurePatientNames(){},loading:()=>Object.assign(node("p"),{dispose(){}})},
    fetch:async(path,options)=>{
      const request=JSON.parse(options.body||"{}");
      let response;
      if(path.endsWith("/bootstrap")) response={today:day,read_only:readOnly};
      else if(path.endsWith("/status")) response={online,
        members:[...completed].map(([mrn,date])=>({mrn,name:mrn,ready:date===day,attempted:date===day})),
        queue:{state:paused?"paused":"completed",pending:[]}};
      else if(path.endsWith("/queue")){
        requests.push(request);
        if(request.action==="selected") completed.set(request.mrn,day);
        response={};
      } else if(path.endsWith("/read")) response={mrn:"stale"};
      else throw new Error(path);
      return {ok:true,json:async()=>response};
    }
  });
  await run("vghks_bot/static/glaucoma.js");
  const select = async mrn=>{
    $("#r-rows").querySelectorAll("button").find(item=>item.dataset.patientMrn===mrn).onclick();
    await flush();
  };
  assert.deepEqual(requests.map(r=>r.action),online&&!readOnly?["start"]:[]);
  requests.length=0;
  await select("B");
  assert.equal(requests.length,0);
  day=taipeiDay(new Date("2026-02-28T16:00:00Z"));
  assert.equal(day,"2026-03-01");
  await select("A");
  await select("A");
  await select("B");
  if(paused||!online||readOnly){
    assert.equal(requests.length,0,"crossing midnight started a blocked queue");
    return;
  }
  assert.deepEqual(requests.map(r=>[r.action,r.mrn]),[["selected","A"],["selected","B"]]);
  $("#r-refresh").onclick();
  assert.equal(form.elements.end.max,day);
  assert.equal(form.elements.start.max,day);
  await form.onsubmit({preventDefault(){}});
  assert.deepEqual(requests.at(-1),{action:"refresh",mrn:"B",start:"2024-09-01",end:day,cohort_id:"list"});
}

(async()=>{
  for(const options of [{},{paused:true},{online:false},{readOnly:true}]) await scenario(options);
})().catch(error=>{console.error(error);process.exitCode=1;});
