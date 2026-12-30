"use strict";
// The shell owns the indicator. Closing a viewer only detaches that viewer.
window.CaptureProgress = (() => {
  const names = {glaucoma:"青光眼 OCR",retina:"IVI OCR",cataract:"白內障 PDF 擷取",other:"其他帳號的本機辨識"};
  const seen = new Set();
  let card, label, value, meter, details;
  let context, sample = -1, rows = [], signature = "";
  const opened = Date.now();
  function element(tag, cls) {
    const node = document.createElement(tag);
    node.className = cls;
    return node;
  }
  function mount() {
    if (card) return;
    card = element("section","capture-progress");
    card.id = "captureProgress";
    card.hidden = true;
    card.setAttribute("aria-label","背景辨識");
    const heading = element("div","capture-heading");
    label = element("strong","capture-label");
    value = element("span","capture-count");
    heading.append(label,value);
    meter = element("progress","capture-meter");
    details = element("div","capture-details");
    details.id = "captureDetails";
    card.append(heading,meter,details);
    window.UtilityDock.attach("capture",card,1);
  }
  function count(row) {
    if (!row.running) return row.jobs+" 項排隊中";
    if (!row.total) return row.jobs+" 項處理中";
    return row.done+" / "+row.total+(row.tool==="retina"?" 張":" 份");
  }
  function draw() {
    const first = rows[0], single = rows.length === 1;
    if (!first) {
      if (!card) return;
      card.hidden = true;
      label.textContent = value.textContent = "";
      details.replaceChildren();
      meter.removeAttribute("value");
      meter.removeAttribute("max");
      meter.removeAttribute("aria-label");
      window.UtilityDock?.update?.("capture",{active:false,done:0,total:0,label:""});
      return;
    }
    mount();
    card.hidden = false;
    label.textContent = single ? names[first.tool] : "背景辨識";
    value.textContent = single ? count(first) : rows.reduce((n,r)=>n+r.jobs,0)+" 項";
    // IVI counts images, glaucoma counts attachments and cataract counts PDFs.
    const known = single && first.tool!=="other" && first.total>0;
    const total = known ? first.total : 0;
    const done = known ? first.done : 0;
    meter.setAttribute("aria-label",label.textContent+"進度");
    if (total) {meter.max=total;meter.value=done;}
    else {meter.removeAttribute("value");meter.removeAttribute("max");}
    details.replaceChildren();
    for (const row of rows) {
      const line = element("div","capture-line");
      const title = element("span","");
      title.textContent = single ? row.running+" 項處理中" : names[row.tool];
      const amount = element("span","");
      amount.textContent = single ? (row.jobs-row.running)+" 項排隊中" : count(row);
      line.append(title,amount);
      details.append(line);
    }
    const tip = element("small","");
    tip.textContent = "切換功能後仍會繼續。完成後請回原工具核對。";
    details.append(tip);
    window.UtilityDock?.update?.("capture",{active:true,done,total,label:label.textContent});
  }
  function announce(fresh) {
    const groups = new Map();
    for (const {tool,state} of fresh) {
      const key = tool+"/"+state;
      if (!groups.has(key)) groups.set(key,{tool,state,count:0});
      groups.get(key).count++;
    }
    for (const {tool,state,count} of [...groups.values()].reverse()) {
      const issue = state!=="completed";
      const result = state==="failed" ? "失敗" : issue ? "部分完成" : "已完成";
      const message = names[tool]+" "+(count>1?count+" 項":"")+result+(issue?"，請回原工具檢查":"");
      window.UtilityDock.notify(message,{issue,source:"capture"});
    }
  }
  function reset() {
    rows = [];
    signature = "";
    sample = -1;
    if (card) draw();
  }
  function update(data, database) {
    if (data.context !== database) return;
    if (context !== database) {reset();seen.clear();context=database;}
    if (data.sample <= sample) return;
    sample = data.sample;
    rows = data.active;
    const fresh = [];
    for (const item of data.notices) {
      if (!["completed","partial","failed"].includes(item.state)) continue;
      if (seen.has(item.key)) continue;
      seen.add(item.key);
      // Skip a previous browser session's old notifications. Polls may be
      // suspended while this window is in the background.
      if (item.age*1000 > Date.now()-opened+1000) continue;
      if (item.state==="completed" && rows.some(row=>row.tool===item.tool)) continue;
      fresh.push(item);
    }
    while (seen.size>256) seen.delete(seen.values().next().value);
    if (fresh.length) announce(fresh);
    const next = JSON.stringify(rows);
    if (next===signature) return;
    signature = next;
    draw();
  }
  return {update,reset,active:()=>rows.length>0};
})();
