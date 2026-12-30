"use strict";
// The shell owns the indicator. Closing a viewer only detaches that viewer.
window.CaptureProgress = (() => {
  const names = {glaucoma:"青光眼 OCR",retina:"IVI OCR",cataract:"白內障 PDF 擷取",other:"其他帳號的本機辨識"};
  const seen = new Set();
  let card, toggle, label, value, meter, details, notice, message, timer;
  let context, sample = -1, rows = [], expanded = false, signature = "";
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
    toggle = element("button","capture-toggle");
    toggle.type = "button";
    toggle.onclick = () => {expanded = !expanded; draw();};
    label = element("strong","capture-label");
    value = element("span","capture-count");
    toggle.append(label,value);
    meter = element("progress","capture-meter");
    details = element("div","capture-details");
    details.id = "captureDetails";
    toggle.setAttribute("aria-controls",details.id);
    notice = element("div","capture-notice");
    notice.hidden = true;
    message = element("span","capture-message");
    message.setAttribute("role","status");
    message.setAttribute("aria-atomic","true");
    const close = element("button","capture-dismiss");
    close.type = "button";
    close.setAttribute("aria-label","收起辨識通知");
    close.textContent = "×";
    close.onclick = dismiss;
    notice.append(message,close);
    card.append(toggle,meter,details,notice);
    window.UtilityDock.attach("capture",card,12);
  }
  function dismiss() {
    clearTimeout(timer);
    notice.hidden = true;
    message.textContent = "";
    draw();
  }
  function count(row) {
    if (!row.running) return row.jobs+" 項排隊中";
    if (!row.total) return row.jobs+" 項處理中";
    return row.done+" / "+row.total+(row.tool==="retina"?" 張":" 份");
  }
  function draw() {
    const first = rows[0], single = rows.length === 1;
    if (!first) expanded = false;
    card.hidden = !first && notice.hidden;
    toggle.hidden = !first;
    details.hidden = !first || !expanded;
    meter.hidden = !first;
    if (first) {
      toggle.setAttribute("aria-expanded",String(expanded));
      label.textContent = single ? names[first.tool] : "背景辨識";
      value.textContent = single ? count(first) : rows.reduce((n,r)=>n+r.jobs,0)+" 項";
      meter.setAttribute("aria-label",label.textContent+"進度");
      if (single && first.total) {meter.max=first.total;meter.value=first.done;}
      else meter.removeAttribute("value");
      if (expanded) {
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
      }
    }
    window.UtilityDock.sync();
  }
  function announce(fresh) {
    const issues = fresh.filter(item=>item.state!=="completed");
    const items = issues.length ? issues : fresh;
    const tools = new Set(items.map(item=>item.tool));
    const name = tools.size===1 ? names[items[0].tool] : "背景辨識";
    const result = issues.length ? (items.every(item=>item.state==="failed") ? "失敗" : "部分完成") : "已完成";
    notice.dataset.issue = String(!!issues.length);
    notice.hidden = false;
    message.textContent = name+(items.length>1?" "+items.length+" 項":"")+" "+result+
      (issues.length ? "，請回原工具檢查" : "");
    clearTimeout(timer);
    timer = setTimeout(dismiss,issues.length ? 20000 : 9000);
  }
  function reset() {
    clearTimeout(timer);
    rows = [];
    expanded = false;
    signature = "";
    sample = -1;
    if (card) dismiss();
  }
  function update(data, database) {
    if (data.context !== database) return;
    if (context !== database) {reset();seen.clear();context=database;}
    if (data.sample <= sample) return;
    sample = data.sample;
    rows = data.active;
    const fresh = [];
    for (const item of data.notices) {
      if (seen.has(item.key)) continue;
      seen.add(item.key);
      // Skip a previous browser session's old notifications. Polls may be
      // suspended while this window is in the background.
      if (item.age*1000 > Date.now()-opened+1000) continue;
      if (item.state==="completed" && rows.some(row=>row.tool===item.tool)) continue;
      fresh.push(item);
    }
    while (seen.size>256) seen.delete(seen.values().next().value);
    const next = JSON.stringify(rows);
    if (!fresh.length && (next===signature || !card&&!rows.length)) return;
    signature = next;
    mount();
    if (fresh.length) announce(fresh);
    draw();
  }
  return {update,reset,active:()=>rows.length>0};
})();
