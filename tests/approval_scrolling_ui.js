"use strict";
const assert=require("node:assert/strict");
const {surface,deferred,tick}=require("./review_ui.js");

function setup({options}={}){
  const s=surface(),c=s.context,$=s.$,calls=[],clipboard=[],announcements=[];
  const all=Array.from({length:95},(_,index)=>({
    id:"CASE"+(index+1),case:{application_date:"2026-12-01",mrn:String(index+1).padStart(8,"0"),patient_name:"合成病人"},
  }));
  let gate=null,fail=false;
  $("#approvalMode").value="all";
  $("#approvalSort").value="date_desc";
  c.work.online=true;
  c.Option=function(label,value){const option=s.node("option",label);option.value=value;return option;};
  c.JobProgress.visible=()=>true;
  c.document.createElement=tag=>s.node(tag);
  c.window.addEventListener=()=>{};
  c.navigator={clipboard:{writeText:async value=>clipboard.push(value)}};
  c.say=message=>announcements.push(message);
  s.run("vghks_bot/static/clinical-ui.js");
  c.table=(headers,rows)=>{
    const wrap=s.node("div",undefined,"table-wrap"),table=s.node("table"),head=s.node("thead"),body=s.node("tbody");
    head.offsetHeight=30;
    wrap.clientHeight=150;
    wrap.getBoundingClientRect=()=>({top:0,bottom:150});
    Object.defineProperty(wrap,"scrollHeight",{get:()=>30+body.children.length*30});
    for(const cells of rows){
      const row=s.node("tr");
      row.getBoundingClientRect=()=>{
        const scroller=row.parentElement.parentElement.parentElement;
        const top=30+row.parentElement.children.indexOf(row)*30-scroller.scrollTop;
        return {top,bottom:top+30};
      };
      row.append(...cells.map(value=>typeof value==="string"?s.node("span",value):value));
      body.append(row);
    }
    table.append(head,body);wrap.append(table);
    return wrap;
  };
  const drawer=$("#approvalDetail");
  drawer.append($("#approvalDetailMeta"));
  drawer.showModal=()=>{drawer.open=true;};
  drawer.close=()=>{drawer.open=false;return drawer.emit("close");};
  c.api=async(path,values)=>{
    if(path==="/approvals/detail"){
      const row=all.find(row=>row.id===values.apply_seq);
      return {case:{...row.case,fields:{}},tracking:{needs_attention:row.needs_attention}};
    }
    assert.equal(path,"/approvals/cases");
    assert.equal(values.limit,40);
    assert.equal(values.include_list_revision,true);
    calls.push({offset:values.offset,q:values.q});
    if(fail){fail=false;throw new Error("合成讀取失敗");}
    if(gate&&gate.offset===values.offset&&gate.q===values.q){
      const pending=gate;
      gate=null;
      await pending.promise;
    }
    const matching=all.filter(row=>!values.q||row.id===values.q);
    return {rows:matching.slice(values.offset,values.offset+values.limit),total:matching.length,
      list_revision:JSON.stringify(matching.map(row=>row.id)),counts:{unread:0,pending:0,closed:0},
      preferences:{},runs:[],tasks:[],orders_fetched:0,options};
  };
  s.run("vghks_bot/static/approvals.js");
  const scroller=()=>$("#approvalCases").querySelector(".table-wrap");
  const rows=()=>$("#approvalCases").querySelectorAll("[data-approval-row]").map(row=>row.dataset.approvalRow);
  const scroll=async target=>{
    target.scrollTop=target.scrollHeight-target.clientHeight;
    await target.emit("scroll");
    await tick();
  };
  return {...s,ui:c.window.Approvals,all,calls,clipboard,announcements,drawer,scroller,rows,scroll,
    failNext:()=>{fail=true;},
    defer:(offset,q="")=>{gate={...deferred(),offset,q};return gate;}};
}

async function resultBadgesKeepDistinctStates(){
  const sample=setup({options:{options:{VerifyCode:[{Value:"",Text:"全部結果"},{Value:"8",Text:"院端自訂結果"}]}}});
  const outcomes=[
    ["","未提供","pending",true],
    ["0","審查中","pending",false],
    ["1","同意備查","approved",false],
    ["2","不予同意","denied",false],
    ["3","部分同意","partial",true],
    ["4","補件","other",true],
    ["5","退件","other",true],
    ["7","改核","other",true],
    ["8","院端自訂結果","other",true],
    ["9","待辨識（9）","other",true],
    ["院端自訂文字","院端自訂文字","other",true],
  ];
  outcomes.forEach(([code,,,attention],index)=>{
    const row=sample.all[index];
    row.case.verify_code=code;
    row.needs_attention=attention;
  });
  sample.all[2].unread=true;
  Object.assign(sample.all[0].case,{doctor_card:"合成醫師",department:"眼科"});
  await sample.ui.open();
  const rows=sample.scroller().querySelectorAll("[data-approval-row]");
  outcomes.forEach(([code,text,style,attention],index)=>{
    const cell=rows[index].querySelector(".approval-result-cell"),result=cell.children[0];
    assert.equal(result.textContent,text,code);
    assert.ok(result.classList.contains("approval-result--"+style),code);
    assert.equal(result.title,code&&attention?"需確認":undefined,code);
    assert.deepEqual(cell.children.map(child=>child.textContent),code==="1"?[text,"更新"]:[text]);
  });
  assert.equal(rows[0].querySelector(".approval-application-date").textContent,"2026-12-01");
  assert.deepEqual(rows[0].querySelector(".approval-provider").children.map(child=>child.textContent),["合成醫師","眼科"]);
  await rows[4].querySelector("[data-case-ref]").run();
  const detailResult=sample.$("#approvalDetailMeta").querySelector(".approval-result--partial");
  assert.equal(detailResult.textContent,"部分同意");
}

async function appendAndRetry(){
  const sample=setup();
  await sample.ui.open();
  const first=sample.scroller();
  assert.equal(first.tabIndex,0);
  assert.equal(sample.rows().length,40);
  assert.equal(sample.calls.length,1);
  sample.$("#approvalText").value="unsent";
  sample.failNext();
  await sample.scroll(first);
  assert.equal(sample.rows().length,40);
  assert.deepEqual(sample.calls.at(-1),{offset:40,q:""});
  const retry=sample.$("#approvalCases").querySelectorAll("button").find(control=>control.textContent==="重試載入");
  assert.equal(retry.hidden,false);
  await retry.run();
  assert.equal(sample.scroller(),first);
  assert.equal(first.scrollTop,1080);
  assert.equal(sample.rows().length,80);
  assert.equal(retry.hidden,true);
  await sample.scroll(first);
  assert.deepEqual(sample.rows(),sample.all.map(row=>row.id));
  assert.equal(sample.$("#approvalCases").querySelector(".pagination"),null);
  await sample.scroll(first);
  assert.equal(sample.calls.length,4);
}

async function copyExactMrnFromListAndDrawer(){
  const sample=setup();
  await sample.ui.open();
  const first=sample.scroller();
  const verifyBadge=(badge,mrn)=>{
    assert.ok(badge,"Expected a copy button for "+mrn);
    assert.equal(badge.tagName,"button");
    assert.equal(badge.type,"button");
    assert.equal(badge.textContent,mrn);
    assert.equal(badge.title,"點擊複製病歷號");
    assert.equal(badge.getAttribute("aria-label"),"複製病歷號 "+mrn);
  };
  const firstBadge=first.querySelector(".patient-mrn-copy");
  verifyBadge(firstBadge,"00000001");
  await firstBadge.emit("click");
  assert.deepEqual(sample.clipboard,["00000001"]);
  assert.deepEqual(sample.announcements,["已複製病歷號"]);
  assert.ok(!sample.drawer.open);

  await sample.scroll(first);
  const addedBadge=first.querySelectorAll(".patient-mrn-copy")[40];
  verifyBadge(addedBadge,"00000041");
  await addedBadge.emit("click");
  assert.deepEqual(sample.clipboard,["00000001","00000041"]);
  assert.deepEqual(sample.announcements,["已複製病歷號","已複製病歷號"]);

  sample.all.unshift(sample.all.pop());
  sample.context.work.tasks=[{kind:"approval_sync",status:"completed",revision:1}];
  await sample.ui.poll();
  const active=sample.context.document.activeElement;
  assert.ok(sample.scroller().contains(active));
  verifyBadge(active,"00000041");
  await active.closest("[data-approval-row]").querySelector("[data-case-ref]").run();
  assert.equal(sample.drawer.open,true);
  const meta=sample.$("#approvalDetailMeta");
  const detailBadge=meta.querySelector(".patient-mrn-copy");
  verifyBadge(detailBadge,"00000041");
  await detailBadge.emit("click");
  assert.deepEqual(sample.clipboard,["00000001","00000041","00000041"]);
  const detailStatus=sample.drawer.all().find(element=>element.getAttribute("role")==="status");
  assert.ok(detailStatus,"The modal needs its own clipboard feedback");
  assert.equal(detailStatus.textContent,"已複製病歷號");
  assert.deepEqual(sample.announcements,["已複製病歷號","已複製病歷號"]);
}

async function reorderAndDrawerFocus(){
  const sample=setup();
  await sample.ui.open();
  const first=sample.scroller();
  const oldest=sample.all.shift();
  sample.all.push(oldest);
  await sample.scroll(first);
  assert.deepEqual(sample.rows(),sample.all.slice(0,80).map(row=>row.id));
  const refreshed=sample.scroller();
  assert.equal(refreshed.scrollTop,1050);
  refreshed.scrollLeft=48;
  const review=refreshed.querySelectorAll("[data-case-ref]")[50];
  sample.context.document.activeElement=review;
  await review.run();
  assert.equal(sample.drawer.open,true);
  sample.all.unshift(sample.all.pop());
  sample.context.work.tasks=[{kind:"approval_sync",status:"completed",revision:1}];
  await sample.ui.poll();
  assert.deepEqual(sample.rows(),sample.all.slice(0,80).map(row=>row.id));
  assert.equal(sample.scroller().scrollLeft,48);
  await sample.drawer.close();
  assert.equal(sample.context.document.activeElement.dataset.caseRef,review.dataset.caseRef);
  assert.ok(sample.scroller().contains(sample.context.document.activeElement));
}

async function staleRequestsKeepTheirScope(){
  const sample=setup(),$=sample.$;
  await sample.ui.open();
  const old=sample.defer(40);
  await sample.scroll(sample.scroller());
  await sample.scroll(sample.scroller());
  assert.equal(sample.calls.filter(call=>call.offset===40).length,1);

  const search=sample.defer(0,"CASE90");
  $("#approvalText").value="CASE90";
  const submitted=$("#approvalForm").emit("submit");
  const beforePoll=sample.calls.length;
  await sample.ui.poll();
  assert.equal(sample.calls.length,beforePoll);
  search.resolve();
  await submitted;
  old.resolve();
  await tick();
  assert.deepEqual(sample.rows(),["CASE90"]);
  assert.equal(sample.scroller().scrollTop,0);

  $("#approvalText").value="";
  await $("#approvalForm").emit("submit");
  const afterLogout=sample.defer(40);
  await sample.scroll(sample.scroller());
  sample.ui.reset();
  afterLogout.resolve();
  await tick();
  assert.deepEqual(sample.rows(),[]);
}

(async()=>{
  await resultBadgesKeepDistinctStates();
  await appendAndRetry();
  await copyExactMrnFromListAndDrawer();
  await reorderAndDrawerFocus();
  await staleRequestsKeepTheirScope();
})().catch(error=>{console.error(error);process.exitCode=1;});
