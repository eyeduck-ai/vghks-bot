"use strict";
const assert=require("node:assert/strict");
const {surface}=require("./review_ui.js");
const s=surface(),doc=s.context.document;
doc.createElement=tag=>s.node(tag==="details"?"DETAILS":tag);
doc.createTextNode=text=>s.node("text",text);
s.run("vghks_bot/static/soap-view.js");
const ui=s.context.window.SOAPView;
const marks=node=>node.querySelectorAll("mark").map(mark=>mark.textContent);
const categories=node=>JSON.parse(node.dataset.tagCategories);
const matchIndices=node=>JSON.parse(node.dataset.tagMatches);
function hit(soap,keyword,category="followup",last=false){
  const offset=last?soap.lastIndexOf(keyword):soap.indexOf(keyword);
  assert.notEqual(offset,-1);
  const start=Array.from(soap.slice(0,offset)).length,keyword_end=start+Array.from(keyword).length;
  return {keyword,category,start,keyword_end,scope:"all",source_field:"soap",source_index:null,
    source_start:start,source_keyword_end:keyword_end};
}
function render(soap,soap_structure,matches,highlights=[]){
  const record={soap,soap_structure,matches,highlights},saved=JSON.stringify(record),view=ui.create(record);
  assert.equal(JSON.stringify(record),saved,"view changed saved evidence");
  const [ap,o,s,diagnoses,medications,orders]=view.querySelectorAll(".soap-section");
  return {view,ap,o,s,diagnoses,medications,orders,raw:view.querySelectorAll(".soap-original").at(-1)};
}
{
  const soap="🙂 S: test\r\n\r\nO: #ivi\r\nA+P: 中文🙂\r\n# FU   3月\n#fu 6月\n[.*] ☀";
  const structure={subjective:"🙂 S: test",objective:"#ivi",assessment_plan:"  中文🙂\n# FU 3月\n#fu 6月\n[.*] ☀ "};
  const matches=[hit(soap,"# FU"),hit(soap,"#fu"),hit(soap,"#ivi","ivi"),hit(soap,"[.*]","literal")];
  const {view,ap,o,s,raw}=render(soap,structure,matches);
  assert.deepEqual(marks(ap),["# FU","#fu","[.*]"]);
  assert.deepEqual(marks(o),["#ivi"]);
  assert.deepEqual(marks(s),[]);
  assert.deepEqual(marks(raw),["#ivi","# FU","#fu","[.*]"]);
  const target=view.querySelector("[data-tag-categories]");
  assert.deepEqual(categories(target),["followup"]);
  ui.reveal(target);
  assert.equal(doc.activeElement,ap.querySelector("mark"));
  assert.ok(!raw.open,"jump opened raw SOAP despite a verified visible match");
  const overlap=render(soap,structure,[matches[0],hit(soap,"FU","custom")],[[matches[0].start,matches[0].keyword_end]]);
  const shared=overlap.ap.querySelector("mark");
  assert.deepEqual(categories(shared),["followup","custom"]);
  assert.deepEqual(matchIndices(shared),[0,1]);
  assert.equal(shared.dataset.searchHit,"true");
}
{
  const soap="#OP 20260930 08:00\n#OP 20261001 09:30";
  const hits=[hit(soap,"#OP","surgery"),hit(soap,"#OP","surgery",true)];
  const {ap,raw}=render(soap,{assessment_plan:soap},hits);
  assert.deepEqual(ap.querySelectorAll("mark").map(matchIndices),[[0],[1]]);
  assert.deepEqual(raw.querySelectorAll("mark").map(matchIndices),[[0],[1]]);
  ui.reveal(ap.querySelectorAll("mark")[1]);
  assert.equal(doc.activeElement,ap.querySelectorAll("mark")[1]);
}
{
  const same="🙂 # FU",structure={subjective:same,assessment_plan:same};
  const labeled="S: "+same+"\nA + P： "+same;
  for(const last of [false,true]){
    const {ap,s}=render(labeled,structure,[hit(labeled,"# FU","followup",last)]);
    assert.deepEqual(marks(s),last?[]:["# FU"]);
    assert.deepEqual(marks(ap),last?["# FU"]:[]);
  }
  const plain=same+"\n\n"+same,match=hit(plain,"# FU");
  const ambiguous=render(plain,structure,[match]);
  assert.deepEqual(marks(ambiguous.ap),[]);
  assert.deepEqual(marks(ambiguous.s),[]);
  ui.reveal(ambiguous.view.querySelector("[data-tag-categories]"));
  assert.equal(doc.activeElement,ambiguous.raw.querySelector("mark"));
  assert.ok(ambiguous.raw.open,"unconfirmed section lost its raw evidence");
  const scoped=render(plain,structure,[{...match,start:null,keyword_end:null,scope:"ap",source_field:"assessment_plan"}]);
  assert.deepEqual(marks(scoped.ap),["# FU"]);
  assert.deepEqual(marks(scoped.s),[]);
  assert.deepEqual(marks(scoped.raw),[]);
  assert.deepEqual(marks(render(plain,null,[match]).view),["# FU"]);
}
{
  const soap="A: #OP\nP: #apply\nICD: Z00 診斷\nDROP  1   1\nOCT    2\n<extra>";
  const structure={assessment:"#OP",plan:"#apply",diagnoses:[{code:"Z00",name:"診斷",raw_text:"Z00 診斷"}],
    medications:[{name:"DROP",dose:"1",days:"1",raw_text:"DROP  1   1"}],
    orders:[{name:"OCT",quantity:"2",raw_text:"OCT    2"}],unclassified_blocks:["<extra>"]};
  const matches=["#OP","#apply","診斷","OCT","<extra>"].map(word=>hit(soap,word,word));
  matches.push({...hit(soap,"1","dose"),scope:"medications",source_field:"medications",source_index:0,
    source_start:6,source_keyword_end:7});
  const {ap,diagnoses,medications,orders,view}=render(soap,structure,matches);
  assert.deepEqual(marks(ap),["#OP","#apply"]);
  assert.deepEqual(marks(diagnoses),["診斷"]);
  assert.deepEqual(marks(orders),["OCT"]);
  assert.deepEqual(marks(medications),["1"],"same number in a different column was marked");
  assert.deepEqual(marks(medications.querySelectorAll("td")[1]),["1"]);
  assert.deepEqual(categories(medications.querySelector(".soap-tag-row")),["dose"]);
  assert.deepEqual(marks(view.querySelector(".soap-original")),["<extra>"]);
}
