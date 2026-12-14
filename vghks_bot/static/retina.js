"use strict";

window.RetinaTimeline = (() => {
  const eyes = { OD: "OD 右眼", OS: "OS 左眼", OU: "OU 雙眼", "": "眼別待核對" };
  const drugs = { V: "Vabysmo", E2: "Eylea 2 mg", E8: "Eylea 8 mg", O: "Ozurdex", L: "Lucentis" };
  const charges = { ...drugs, "3K":"自費 3,000 元", vet:"榮民免付費" };
  const chargeLabel = value => Object.hasOwn(charges,value) ? charges[value] : value;
  const examLabels = new Map([
    ["Microsonography", "OCT"], ["Fundus Color Photo Picture, eac", "Color"], ["FAG", "FAG"]
  ]);
  const [oct, color, fag] = examLabels.keys();
  const columnKey = (name, side) => JSON.stringify([name,side]);
  const defaultFolds = () => new Set([columnKey(color,"Color"), ...["OD","OS",""].map(side=>columnKey(fag,side))]);
  const columnLabel = column => column.side === "Color" ? "Color" :
    column.label+" "+(column.side || "待核對");
  const labels = { images: "影像", acuity: "視力", events: "IVI" };
  const sides = ["OD", "OS"];
  const byDate = (a, b) => a.date.localeCompare(b.date);
  const known = eye => Object.hasOwn(eyes, eye) ? eye : "";
  const eyeName = eye => eyes[known(eye)];
  const forEye = (item, side) => item.eye === side || item.eye === "OU";
  const drugName = item => item.drug ? "IVI-" + item.drug + "　" + (drugs[item.drug] || "") : "IVI · 藥物待核對";
  const byKind = () => ({ images: new Set(), acuity: new Set(), events: new Set() });
  const validDate = day => /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day)) &&
    new Date(day).toISOString().slice(0,10) === day;
  const weeks = (day, base) => (Math.round((Date.parse(day) - Date.parse(base)) / 60480000) / 10) + " 週";

  function recent(months = 18) {
    const now = new Date(Date.now() + 8 * 3600000);
    const end = now.toISOString().slice(0,10);
    const day = now.getUTCDate();
    // Clamp the day for short target months, including leap years.
    now.setUTCMonth(now.getUTCMonth() - months + 1, 0);
    now.setUTCDate(Math.min(day, now.getUTCDate()));
    return { start: now.toISOString().slice(0,10), end };
  }
  const displayPeriod = months => months ? recent(months) : {start:"",end:""};
  function el(tag, cls = "", text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function box(cls, ...items) {
    const div = el("div", cls);
    div.append(...items);
    return div;
  }
  function action(text, run, cls, title) {
    const button = el("button", cls, text);
    button.type = "button";
    button.onclick = run;
    if (title) {
      button.title = title;
      button.setAttribute("aria-label", title);
    }
    return button;
  }
  function input(type, value, title) {
    const field = el("input");
    field.type = type;
    field.value = value || "";
    field.autocomplete = "off";
    if (title) field.setAttribute("aria-label", title);
    return field;
  }
  function select(values, current, title) {
    const field = el("select");
    field.setAttribute("aria-label", title);
    for (const [value, name] of Object.entries(values)) field.add(new Option(name, value));
    field.value = current;
    return field;
  }
  function field(label, control) {
    const wrap = el("label", "rt-field", label);
    wrap.append(control);
    return wrap;
  }
  function toggle(text, value, change, title) {
    const control = input("checkbox", "", title);
    control.checked = value;
    control.onchange = () => change(control.checked);
    const label = el("label", "rt-check");
    label.append(control, el("span", "", text));
    return label;
  }
  function group(items, key) {
    const grouped = new Map();
    for (const item of items) {
      const value = key(item);
      if (!grouped.has(value)) grouped.set(value, []);
      grouped.get(value).push(item);
    }
    return grouped;
  }
  function localURL(url, pdf) {
    if (!url) return "";
    try {
      const src = new URL(url, location.href);
      if (["http:", "https:", "blob:"].includes(src.protocol) && src.origin === location.origin) return src.href;
      if (!pdf && /^data:image\/(png|jpeg|gif|webp);base64,/i.test(url)) return src.href;
    } catch { /* Invalid local attachment. */ }
    return "";
  }

  // One scale per open report. Each image is fitted to its own natural dimensions.
  function imageZoom(viewport,img,view) {
    const group = box("rt-zoom");
    group.setAttribute("role","group");
    group.setAttribute("aria-label","附件縮放");
    viewport.tabIndex = 0;
    viewport.setAttribute("role","region");
    viewport.setAttribute("aria-label","醫囑圖片預覽，可捲動查看");
    const percent = ClinicalUI.zoomInput("rt-percent","附件縮放百分比",setScale);
    const less = action("−",()=>step(-1),"rt-zoom-step","縮小附件");
    const more = action("＋",()=>step(1),"rt-zoom-step","放大附件");
    group.append(box("rt-zoom-steps",less,percent,more));
    const fitButtons = box("rt-zoom-modes");
    for (const [key,mode] of [["best","比例"],["width","寬度"],["height","高度"]]) {
      const name = "最適"+mode;
      const button = action(mode,()=>{
        view.fit = key;
        viewport.scrollTop = viewport.scrollLeft = 0;
        apply();
      },"",key==="best" ? "回到最適比例" : name);
      button.prepend(el("span","rt-fit-prefix","最適"));
      button.dataset.fit = key;
      fitButtons.append(button);
    }
    group.append(fitButtons);
    const controls = [less,percent,more,...fitButtons.children];
    for (const control of controls) control.disabled = true;
    function apply() {
      if (!img.isConnected || !img.naturalWidth || !img.naturalHeight ||
          !viewport.clientWidth || !viewport.clientHeight) return;
      const w = viewport.clientWidth/img.naturalWidth, h = viewport.clientHeight/img.naturalHeight;
      if (view.fit) view.scale = view.fit==="width" ? w : view.fit==="height" ? h : Math.min(1,w,h);
      img.style.width = Math.floor(img.naturalWidth*view.scale*100)/100+"px";
      percent.showScale(view.scale);
      for (const control of controls) control.disabled = false;
      for (const button of fitButtons.children)
        button.setAttribute("aria-pressed",String(button.dataset.fit===view.fit));
    }
    function setScale(next) {
      // Retain the centre of the inspected area, even across the first scrollbar.
      const x = (viewport.scrollLeft+viewport.clientWidth/2)/viewport.scrollWidth;
      const y = (viewport.scrollTop+viewport.clientHeight/2)/viewport.scrollHeight;
      const min = Math.min(.01,viewport.clientWidth/img.naturalWidth/2,viewport.clientHeight/img.naturalHeight/2);
      view.fit = "";
      view.scale = Math.max(min,Math.min(4,next));
      apply();
      viewport.scrollLeft = x*viewport.scrollWidth-viewport.clientWidth/2;
      viewport.scrollTop = y*viewport.scrollHeight-viewport.clientHeight/2;
      return view.scale;
    }
    function step(direction) {
      const n = view.scale;
      if (n<.25 || (n===.25 && direction<0)) return setScale(direction<0 ? n*.8 : Math.min(.25,n*1.25));
      setScale((direction>0 ? Math.floor(n*4+1e-9)+1 : Math.ceil(n*4-1e-9)-1)/4);
    }
    const observer = new ResizeObserver(apply);
    observer.observe(viewport);
    img.addEventListener("load",apply);
    return {group,destroy() {
      observer.disconnect();
      img.removeEventListener("load",apply);
    }};
  }

  let instance = 0;
  function mount(container, initial, callbacks = {}) {
    const root = el("section", "rt");
    root.setAttribute("aria-label", "IVI 分析");
    const tools = box("rt-tools"), notices = box("rt-notices"), timeline = box("rt-timeline");
    const chart = box("rt-trends");
    const rangeButtons = box("tr-ranges"), edges = box("tr-edges");
    rangeButtons.setAttribute("role","group");
    rangeButtons.setAttribute("aria-label","趨勢圖顯示區間");
    notices.setAttribute("role","group");
    notices.setAttribute("aria-label","區間外另有 IVI");
    for (const [months,label] of [[18,"18 個月"],[36,"3 年"],[60,"5 年"],[0,"全部"]]) {
      const button = action(label,()=>{
        const {start,end} = displayPeriod(months);
        setRange(start,end);
      });
      button.dataset.months = months;
      rangeButtons.append(button);
    }
    const panels = [timeline,chart], tabs = box("rt-tabs");
    const tabId = "rt-"+(++instance);
    tabs.setAttribute("role","tablist");
    tabs.setAttribute("aria-label","IVI 分析檢視");
    let activePanel = timeline;
    for (const [i,panel] of panels.entries()) {
      const tab = action(i ? "趨勢圖" : "影像時間軸",()=>switchPanel(panel),i ? "rt-chart-tab" : "rt-images-tab");
      tab.id = tabId+"-tab-"+i;
      panel.id = tabId+"-panel-"+i;
      tab.setAttribute("role","tab");
      tab.setAttribute("aria-controls",panel.id);
      panel.setAttribute("role","tabpanel");
      panel.setAttribute("aria-labelledby",tab.id);
      panel.tabIndex = 0;
      tabs.append(tab);
    }
    tabs.onkeydown = e=>{
      if (!["Home","End","ArrowLeft","ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      if (e.key==="Home" || e.key==="End") switchPanel(e.key==="Home" ? timeline : chart);
      else switchPanel(activePanel===chart ? timeline : chart);
    };
    const bar = box("rt-export"), flash = el("p","rt-alert");
    flash.setAttribute("role","alert");
    flash.hidden = true;
    root.append(tools, flash, timeline, chart);
    container.replaceChildren(root);
    let data, dates, records, soapById, history, examNames, columns, shown, pending = false, destroyed = false;
    let selection = byKind(), filter = {}, pages = new Map(), expanded = new Set();
    let allVisible = true, included = byKind(), removed = byKind();
    let trend, activeTip, settingsOpen = false, timelineDirty = false;
    const presentIds = byKind(), thumbnails = new Map();
    let mountedDays = new Map(), dayLayout, intervalByEye, eventById;
    const board = box("rt-board"), body = box("rt-scroll",board);
    body.setAttribute("aria-label","治療時間軸，可使用 Shift 加滾輪橫移");
    body.setAttribute("role","region");
    body.tabIndex = 0;
    timeline.append(body);
    let parkedLeft = 0;
    const selectedItems = box("rt-row");
    const clear = action("清除",()=>resetPicks(false),"rt-link","取消勾選");
    const selectAll = action("全選",()=>resetPicks(true),"rt-link","全選目前範圍");
    const exportButton = action("輸出研討報告", previewExport, "rt-primary");
    bar.append(selectedItems,selectAll,clear,exportButton);
    function setSettings(open) {
      settingsOpen = open;
      tools.querySelector(".rt-settings").hidden = !open;
      tools.querySelector(".rt-settings-toggle").setAttribute("aria-expanded",String(open));
    }
    function dismissSettings(event) {
      if (activeTip && !activeTip.parentElement.contains(event.target)) hideTip();
      if (settingsOpen && !tools.querySelector(".rt-settings").contains(event.target) &&
          !tools.querySelector(".rt-settings-toggle").contains(event.target)) setSettings(false);
    }
    document.addEventListener("pointerdown",dismissSettings);
    tools.addEventListener("keydown",event=>{
      if (event.key==="Escape" && settingsOpen) {
        setSettings(false);
        tools.querySelector(".rt-settings-toggle").focus();
      }
    });

    function tell(text, failed = false) {
      flash.textContent = text;
      flash.hidden = !text;
      flash.classList.toggle("rt-failure", failed);
      if (text && flash.getBoundingClientRect().bottom < 0) flash.scrollIntoView({block:"nearest"});
    }
    function popup(title, large = false) {
      const dialog = el("dialog", large ? "rt-modal rt-large" : "rt-modal");
      dialog.setAttribute("aria-label", title);
      const body = box("rt-body"), error = el("p", "rt-alert rt-failure");
      error.hidden = true;
      error.setAttribute("role","alert");
      const close = () => dialog.close();
      dialog.append(box("rt-row rt-apart rt-dialog-head", el("h3","",title), action("×",close,"rt-close","關閉")), body, error);
      dialog.onclose = () => dialog.remove();
      root.append(dialog);
      dialog.showModal();
      return {dialog, body, close, error};
    }
    function details(title, text) {
      const item = el("details","rt-details");
      item.append(el("summary","",title), el("pre","",text));
      return item;
    }
    async function run(button, task, modal) {
      if (pending) return;
      pending = button.disabled = true;
      const caption = button.textContent;
      button.textContent = "處理中…";
      tell("");
      if (modal) modal.error.hidden = true;
      try {
        await task();
      } catch (error) {
        const message = error?.message || "操作失敗，請重試。";
        if (modal?.dialog.open) {
          modal.error.textContent = message;
          modal.error.hidden = false;
        } else if (!destroyed) tell(message, true);
      } finally {
        pending = button.disabled = false;
        button.textContent = caption;
      }
    }
    function save(change, button, modal) {
      run(button, async () => {
        const patient = data.mrn;
        const next = await callbacks.save(change);
        if (destroyed || data.mrn !== patient) return;
        if (next?.mrn !== patient) throw new Error("儲存後病人不符，請重新載入。");
        if (!modal.onSaved) modal.close();
        update(next);
        if (modal.dialog.open) modal.onSaved?.(change);
        if (change.kind === "event" && !inRange(change.date)) tell("已儲存。此注射日期位於目前顯示區間之外。");
      }, modal);
    }

    // Use all known events independently of the viewport, sort order or hidden rows.
    function warningButton(event, context) {
      return action("⚠︎",()=>editEvent(event),"rt-ivi-warning",
        "核對"+context+" "+event.date+" "+eyeName(event.eye)+"　"+event.warning);
    }
    function indexIntervals(series) {
      const intervals = new Map();
      let previous;
      for (const [index,current] of series.entries()) {
        if (index && series[index-1].date!==current.date) previous=series[index-1];
        intervals.set(current.id,{number:index+1,first:series[0],previous});
      }
      return intervals;
    }
    function intervals(current, side) {
      const day = current.date;
      const {first,previous,number:sequence} = intervalByEye[side].get(current.id);
      const number = el("strong","rt-number","#"+sequence);
      number.title = eyeName(side)+" 累計針次（含區間外紀錄）";
      const result = box("rt-intervals",number);
      const add = (label, event) => {
        if (!event) return;
        const span = el("span","",label+" "+weeks(day,event.date));
        span.title = event.date;
        if (event.warning && event!==current &&
            !(label==="距首針" && event===previous && filter.previous)) {
          span.append(warningButton(event,label==="距首針" ? "首針" : "前針"));
        }
        result.append(span);
      };
      if (filter.first) add("距首針", first);
      if (filter.previous) add("距前針", previous);
      return result;
    }
    function inRange(date) {
      return (!filter.start || date >= filter.start) && (!filter.end || date <= filter.end);
    }
    function eyeShown(item) {
      return filter.eye === "all" || known(item.eye) === filter.eye ||
        (sides.includes(filter.eye) && item.eye === "OU");
    }
    // Newer visits can be inserted above the one being read. Keep that day at
    // the same viewport position and reuse already decoded local thumbnails.
    function rememberTimeline() {
      const head = timeline.querySelector(".rt-head-viewport");
      const top = head?.getBoundingClientRect().bottom || 0;
      let lo=0, hi=board.childElementCount;
      while (lo<hi) {
        const mid=(lo+hi)>>>1;
        if (board.children[mid].getBoundingClientRect().bottom>top) hi=mid;
        else lo=mid+1;
      }
      const day = window.scrollY > 0 && board.children[lo];
      const offset = day && day.getBoundingClientRect().top;
      const focus = document.activeElement;
      const label = timeline.contains(focus) && focus.getAttribute("aria-label");
      const card = focus.closest(".rt-report")?.dataset.key;
      const open = new Set([...timeline.querySelectorAll(".rt-report details[open]")]
        .map(node=>node.closest(".rt-report").dataset.key));
      return () => {
        if (open.size) for (const report of timeline.querySelectorAll(".rt-report")) {
          const text = report.querySelector("details");
          if (text && open.has(report.dataset.key)) text.open = true;
        }
        if (label && !focus.isConnected) {
          const scope = card ? timeline.querySelector('[data-key="'+CSS.escape(card)+'"]') : timeline;
          const selector = focus.matches(".rt-dot") ? '.rt-dot[aria-current="true"]' :
            '[aria-label="'+CSS.escape(label)+'"]';
          scope?.querySelector(selector)?.focus({preventScroll:true});
        }
        if (day) {
          const node = mountedDays.get(day.dataset.date)?.node;
          if (node) window.scrollBy(0,node.getBoundingClientRect().top-offset);
        }
      };
    }
    function update(next) {
      if (destroyed || !next) return;
      const changed = !data || data.mrn !== next.mrn;
      const restore = !changed && activePanel===timeline && rememberTimeline();
      if (changed) {
        settingsOpen = false;
        trend?.destroy();
        trend = null;
        activePanel = timeline;
        root.querySelectorAll("dialog").forEach(d => d.close());
        resetPicks(true, false);
        pages = new Map();
        expanded = new Set();
        parkedLeft = 0;
        mountedDays.clear();
        observer?.disconnect();
        board.replaceChildren();
        filter = {
          // Historical VA and injection evidence can predate the requested exam period.
          ...recent(),
          eye:"all", desc:true, first:true, previous:true, origin:"", acuity:true, injections:true,
          hiddenDates:new Set(), collapsed:defaultFolds()
        };
        tell("");
      }
      data = next;
      records = new Map();
      const at = date => {
        if (!records.has(date)) records.set(date,{date, images:[], acuity:[], events:[], reports:[]});
        return records.get(date);
      };
      const names = new Set(examLabels.keys());
      for (const row of data.dates || []) {
        if (!validDate(row.date)) continue;
        const item = at(row.date);
        item.acuity.push(...row.acuity || []);
        for (const report of row.reports || []) {
          names.add(report.name);
          // OU appears in both eye galleries. Selection and export keep the original ID.
          const allImages = report.images || [];
          const add = (side,images)=>{
            item.reports.push({...report, side, key:columnKey(report.name,side), images, allImages});
          };
          if (report.name === color) add("Color",allImages);
          else {
            for (const side of sides) {
              const images = allImages.filter(image=>forEye(image,side));
              if (images.length) add(side,images);
            }
            const unknown = allImages.filter(image=>!known(image.eye));
            if (!allImages.length || unknown.length) add("",unknown);
          }
          item.images.push(...allImages);
        }
      }
      const soapRecords = (data.records || []).filter(r=>r.type==="SOAP" && validDate(r.date));
      if (!soapRecords.length && validDate(data.soap?.date)) soapRecords.push(data.soap);
      soapById = new Map(soapRecords.filter(r=>r.soap_id).map(r=>[r.soap_id,r]));
      for (const record of soapRecords) (at(record.date).soap ||= []).push(record);
      const active = (data.events || []).filter(event => !event.excluded && validDate(event.date)).sort(byDate);
      for (const event of active) at(event.date).events.push(event);
      history = Object.fromEntries(sides.map(side => [side, active.filter(event => forEye(event,side))]));
      history[""] = active.filter(event=>!known(event.eye));
      eventById = new Map(active.map(item=>[item.id,item]));
      intervalByEye = Object.fromEntries(sides.map(side=>[side,indexIntervals(history[side])]));
      dates = [...records.values()].sort(byDate);
      examNames = [...names];
      for (const kind of Object.keys(labels))
        presentIds[kind] = new Set(dates.flatMap(row => row[kind].map(item => item.id)));
      render(changed);
      if (restore) restore();
    }
    function makeColumns(rows) {
      const present = new Set(rows.flatMap(row=>row.reports.map(report=>report.key)));
      const primary = [], shared = [];
      for (const name of examNames) {
        const paired = sides.some(side=>present.has(columnKey(name,side)));
        for (const side of name===color ? ["Color"] : [...sides,""]) {
          const key = columnKey(name,side);
          if (!present.has(key) && !(name===oct && paired && side)) continue;
          if (side!=="Color" && !eyeShown({eye:side})) continue;
          const target = paired && !side ? shared : primary;
          target.push({key, name, side, label:examLabels.get(name) || name, collapsed:filter.collapsed.has(key)});
        }
      }
      return [...primary,...shared];
    }
    function visibleRow(row) {
      const available = row.reports.flatMap(report=>{
        if (report.side!=="Color") return eyeShown({eye:report.side}) ? [report] : [];
        const images = report.images.filter(image=>!known(image.eye) || eyeShown(image));
        return images.length || !report.images.length ? [{...report,images}] : [];
      });
      const reports = available.filter(report=>!filter.collapsed.has(report.key));
      const images = [...new Map(reports.flatMap(r=>r.images.map(i=>[i.id,i]))).values()];
      return {
        date:row.date, reports, images, available, soap:row.soap || [], folded:filter.hiddenDates.has(row.date),
        acuity:filter.acuity ? row.acuity.filter(eyeShown) : [],
        events:filter.injections ? row.events.filter(eyeShown) : []
      };
    }
    function setRange(start, end, targetDate) {
      if (start && end && start > end) {
        tell("開始日不能晚於結束日。", true);
        renderTools();
        return;
      }
      filter.start = start;
      filter.end = end;
      if (targetDate) filter.hiddenDates.delete(targetDate);
      trend?.setPeriod(targetDate);
      tell("");
      render(true);
    }
    function datePicker() {
      const modal = popup("顯示日期");
      const list = box("rt-date-list");
      for (const row of dates.filter(row => inRange(row.date)).reverse()) {
        const field = toggle(row.date,!filter.hiddenDates.has(row.date),()=>{});
        field.querySelector("input").value = row.date;
        list.append(field);
      }
      const mark = value => list.querySelectorAll("input").forEach(input => {input.checked = value;});
      modal.body.append(box("rt-row",
        action("全選",()=>mark(true)), action("全不選",()=>mark(false)),
        el("span","rt-sub","未勾選的日期會收合，不會改變 IVI 間隔。")), list,
        action("套用日期",()=>{
          list.querySelectorAll("input").forEach(input => {
            if (input.checked) filter.hiddenDates.delete(input.value);
            else filter.hiddenDates.add(input.value);
          });
          modal.close();
          render();
        },"rt-primary"));
    }
    async function loadDetails(parent,query,show) {
      const status=el("span","rt-sub","讀取中…");
      status.setAttribute("role","status");
      parent.append(status);
      try {
        const detail=await callbacks.records(query);
        if (!status.isConnected || destroyed) return;
        show(detail);
        status.remove();
      } catch(error) {
        status.textContent=error.message || "無法讀取記錄，請重新開啟。";
        status.classList.add("rt-failure");
      }
    }
    function sourceRecord(parent, record, excerpt) {
      if (record.text) {
        const pre=el("pre");
        const index=excerpt ? record.text.indexOf(excerpt) : -1;
        if (index<0) pre.textContent=record.text;
        else pre.append(record.text.slice(0,index),el("mark","",excerpt),record.text.slice(index+excerpt.length));
        parent.append(pre);
      }
      for (const [i,file] of (record.attachments||[]).entries()) {
        const href = localURL(file.url,true);
        if (!href) continue;
        const link = el("a","rt-source","開啟原始附件 "+(i+1));
        link.href=href;link.target="_blank";link.rel="noopener noreferrer";
        parent.append(link);
      }
    }
    function soapLink(parent,evidence) {
      // A copied history is tied to the recording visit, not to the injection day.
      // Never substitute a different visit if an explicit reference is unavailable.
      const visits=records.get(evidence.recorded)?.soap || [];
      const note=evidence.soap_id ? soapById.get(evidence.soap_id) : visits.length===1 ? visits[0] : null;
      if (!note || (evidence.recorded && note.date!==evidence.recorded) ||
          (!note.lazy && !note.text && !note.attachments?.length)) return;
      const suffix=visits.length>1 ? "（同日第 "+(visits.indexOf(note)+1)+" 筆）" : "";
      const title=note.date+" 門診 SOAP"+suffix;
      const button=action("詳細 SOAP",()=>{
        const detail=popup(title,true);
        detail.dialog.classList.add("rt-source-soap");
        const header=detail.dialog.querySelector(".rt-dialog-head");
        const back=action("返回核對",detail.close,"rt-source-back","返回 IVI 核對");
        header.prepend(back);
        if (note.date!==evidence.date) {
          header.querySelector("h3").append(el("span","rt-sub","施打日 "+evidence.date));
        }
        back.focus({preventScroll:true});
        const show = value=>{
          sourceRecord(detail.body,value,evidence.text);
          detail.body.querySelector("mark")?.scrollIntoView({block:"center"});
        };
        if (note.lazy) loadDetails(detail.body,{date:note.date,soap_id:note.soap_id},({records})=>{
          const record=records.find(r=>r.type==="SOAP" && (!note.soap_id || r.soap_id===note.soap_id));
          if (!record) throw new Error("找不到這份 SOAP，請重新載入。");
          show(record);
        });
        else show(note);
        detail.dialog.addEventListener("close",()=>{
          if (button.closest("dialog")?.open) button.focus({preventScroll:true});
        },{once:true});
      },"rt-soap-source","查看 "+title);
      button.dataset.soapId=note.soap_id || "";
      parent.append(button);
    }
    function showRecords(day) {
      const modal = popup(day ? day+"　當日 SOAP" : "歷次 SOAP 與手術紀錄",true);
      const entries = day ? records.get(day).soap : data.records;
      if (!entries?.length) {
        modal.body.append("本日沒有已下載的 SOAP。");
        return;
      }
      const visits = group(entries,record=>record.date || "");
      modal.body.classList.add("rt-history");
      for (const date of [...visits.keys()].sort().reverse()) {
        // Keep separate originals and attachments even when visits share a date.
        const kinds = group(visits.get(date),record=>record.type || "SOAP");
        const content = box("rt-visit-content"), labels = el("span","rt-visit-labels");
        for (const [kind,items] of kinds) {
          labels.append(el("span","",kind+" "+items.length+" 筆"));
        }
        function show(items) {
          if (day && items.length===1) return sourceRecord(content,items[0]);
          for (const [kind,notes] of group(items,r=>r.type || "SOAP")) {
            notes.forEach((record,index)=>{
              const note = box("rt-visit-note",el("h4","",notes.length>1 ? kind+" "+(index+1) : kind));
              sourceRecord(note,record);
              content.append(note);
            });
          }
        }
        function read() {
          const items=visits.get(date);
          if (!items.some(r=>r.lazy)) return show(items);
          loadDetails(content,{date},({records})=>show(records.filter(r=>
            (r.date || "")===date && (!day || r.type==="SOAP"))));
        }
        if (day) {
          modal.body.append(content);
          read();
        }
        else {
          const visit = el("details","rt-visit");
          visit.dataset.date = date;
          const summary = el("summary","");
          summary.append(el("strong","",date || "日期未載"),labels);
          visit.append(summary,content);
          visit.ontoggle=()=>{
            if (visit.open && !content.hasChildNodes()) read();
          };
          modal.body.append(visit);
        }
      }
    }
    function showIssues() {
      const modal = popup("資料缺漏與核對提示");
      const list = el("ul","rt-issues");
      for (const issue of data.issues) list.append(el("li","",issue));
      modal.body.append(list);
    }
    function showReviews() {
      const modal = popup("事審記錄",true);
      modal.dialog.classList.add("rt-review-modal");
      const content = box("rt-review-content");
      modal.body.append(content);
      const patient = data.mrn;
      function display(reviews) {
        const open = new Set([...content.querySelectorAll("details[open]")].map(item=>item.dataset.review));
        const top = modal.dialog.scrollTop;
        content.replaceChildren();
        renderReviews(content,reviews,open);
        modal.dialog.scrollTop = top;
      }
      if (data.reviews?.length || !callbacks.reviews) display(data.reviews || []);
      if (!callbacks.reviews) return;

      const progress = el("progress"), message = el("span");
      const retry = action("重試",()=>load(false));
      const status = box("rt-row rt-review-state",progress,message,retry);
      progress.setAttribute("aria-label","查詢事審記錄");
      status.setAttribute("role","status");
      modal.body.prepend(status);
      let timer;
      modal.dialog.addEventListener("close",()=>clearTimeout(timer),{once:true});
      const current = () => !destroyed && modal.dialog.open && data.mrn === patient;
      async function load(polling) {
        if (!current()) return;
        if (!polling) {
          retry.hidden = true;
          progress.hidden = false;
          message.textContent = data.reviews?.length ? "顯示本機記錄，正在更新…" : "正在查詢事審記錄…";
        }
        try {
          const result = await callbacks.reviews(polling);
          if (!current()) return;
          if (Array.isArray(result.reviews) && (result.state === "done" || result.reviews.length)) {
            data.reviews = result.reviews;
            display(data.reviews);
          }
          if (result.state === "loading") {
            if (result.message) message.textContent = (data.reviews?.length ? "顯示本機記錄，" : "")+result.message;
            timer = setTimeout(()=>load(true),750);
            return;
          }
          if (!["done","partial"].includes(result.state)) throw new Error(result.message || "查詢未完成。");
          progress.hidden = true;
          retry.hidden = result.state === "done";
          message.textContent = result.message || (retry.hidden ? "已更新事審記錄。" : "僅取得部分事審記錄。");
        } catch (error) {
          if (!current()) return;
          progress.hidden = true;
          retry.hidden = false;
          message.textContent = error.message || "查詢未完成。";
        }
      }
      load(false);
    }
    function renderReviews(content,reviews,open) {
      if (!reviews.length) {
        content.append("目前沒有可檢視的事審記錄。");
        return;
      }
      const list = box("rt-reviews");
      const labels = ["申請日期","申請狀態","審查結果","核准藥物","核准數量"];
      const field = (index,value,cls="")=>{
        const cell = el("span",cls,value || "—");
        cell.dataset.label = labels[index];
        return cell;
      };
      list.append(box("rt-review-head",...labels.map(s=>el("span","",s))));
      for (const [index,review] of reviews.entries()) {
        const entry = el("details","rt-review");
        entry.dataset.review = review.id || String(index);
        entry.open = open.has(entry.dataset.review);
        const summary = el("summary","");
        const date = field(0,review.date || "日期未提供","rt-review-date");
        if (review.eye) date.append(el("span","rt-ivi-eye",review.eye));
        const progress = field(1,review.application_status || "未提供");
        if (review.processing_status && review.processing_status!==review.application_status)
          progress.append(el("small","rt-sub",review.processing_status));
        const result = field(2,review.status || "待確認","rt-decision");
        if (["同意備查","已核准","同意","核准","審查通過"].includes(review.status)) result.classList.add("rt-approved");
        else if (["不予同意","未核准","退件"].includes(review.status)) result.classList.add("rt-denied");
        const lines = el("span","rt-review-lines");
        const approvals = review.approvals || [];
        if (!approvals.length) lines.append(field(3,""),field(4,""));
        for (const approval of approvals) {
          const drug = field(3,drugs[approval.drug] || "藥物待確認","rt-review-drug");
          if (approval.status && approval.status!==review.status)
            drug.append(el("small","rt-sub",approval.status));
          const hasCount = approval.count!=null;
          const amount = field(4,hasCount ? String(approval.count) : "未提供","rt-review-count");
          if (hasCount) amount.append(el("span","",approval.unit?.trim() || "支"));
          lines.append(drug,amount);
        }
        summary.append(date,progress,result,lines);
        entry.append(summary);
        if (review.warning) entry.append(el("p","rt-alert",review.warning));
        if (review.drug) entry.append(el("p","rt-sub","申請藥物　"+(drugs[review.drug] || review.drug)));
        entry.append(el("pre","",review.text || "未提供申請原文"));
        if (review.warning) {
          const warning = el("span","rt-review-warning","⚠︎");
          warning.title = review.warning;
          result.append(warning);
        }
        list.append(entry);
      }
      content.append(list,el("p","rt-sub","核准數量不計入實際注射次數。"));
    }
    function editEvent(event = {}) {
      // An unchanged day may have newer evidence in a later SOAP.
      if (event.id) event=eventById.get(event.id) || event;
      const modal = popup(event.id ? "核對 IVI 注射" : "新增 IVI 注射",!!event.id);
      eventEditor(event,modal);
    }
    function eventEditor(event,modal) {
      const date = input("date",event.date || recent().end,"施打日期");
      const eye = select(eyes,known(event.eye),"施打眼別");
      const drug = select({"":"藥物待核對", ...drugs},event.drug || "","實打藥物");
      const billing = input("text",event.billing,"計價藥物或註記");
      billing.placeholder = "例如 E2、3K、vet";
      billing.maxLength = 60;
      const excluded = toggle("排除此筆 IVI，不計入注射間隔",!!event.excluded,()=>{});
      if (event.warning) modal.body.append(el("p","rt-alert",event.warning));
      modal.body.append(box("rt-form",field("施打日期",date),field("眼別",eye),
        field("實打藥物",drug),field("計價藥物或註記",billing)));
      const button = action("儲存核對結果",()=>{
        if (!validDate(date.value)) {
          modal.error.hidden = false;
          modal.error.textContent = "請填入有效的施打日期。";
          date.focus();
          return;
        }
        save({kind:"event",id:event.id || "",date:date.value,eye:eye.value,drug:drug.value,
          billing:billing.value.trim(),excluded:excluded.querySelector("input").checked}, button, modal);
      },"rt-primary");
      if (event.id) modal.body.append(box("rt-row rt-apart",excluded,button));
      else modal.body.append(button);
      if (event.id && !event.id.startsWith("manual-")) {
        if (event.lazy_evidence) loadDetails(modal.body,{event_id:event.id},({evidence})=>
          eventEvidence({...event,evidence},modal));
        else eventEvidence(event,modal);
      }
    }
    function eventEvidence(event,modal) {
      const byDay = group(event.evidence || [], item=>item.date);
      if (!byDay.size) byDay.set(event.date,[]);
      for (const [day,items] of byDay) {
        const table = el("table","rt-evidence rt-day-evidence");
        table.append(el("caption","","來源紀錄對照　施打日 " + day));
        const tr = table.createTHead().insertRow();
        for (const name of ["來源","眼別","實打藥物","計價或註記","原文摘錄"]) {
          const th = el("th","",name);
          th.scope = "col";
          tr.append(th);
        }
        for (const source of ["SOAP","藥囑","手術紀錄"]) {
          const rows = table.createTBody();
          const same = items.filter(record=>record.source===source);
          const revisions = source==="SOAP" ? [...new Set(same.map(m=>m.recorded).filter(Boolean))].sort() : [];
          if (revisions.length>1) same.sort((a,b)=>String(b.recorded).localeCompare(String(a.recorded)));
          const entries = group(same, item=>JSON.stringify([item.application_eye,item.eye,item.drug,item.billing]));
          const heading = el("th","",source === "SOAP" ? "SOAP 病歷" : source);
          heading.scope = "rowgroup";
          heading.rowSpan = Math.max(1,entries.size);
          if (!entries.size) {
            const row = rows.insertRow();
            row.append(heading);
            const empty = row.insertCell();
            empty.colSpan = 4;
            empty.className = "rt-sub";
            empty.textContent = "未找到相關紀錄";
          }
          for (const matches of entries.values()) {
            const record = matches[0];
            const row = rows.insertRow();
            row.dataset.eye = known(record.eye);
            if (!heading.parentNode) row.append(heading);
            const side=source==="藥囑" && record.application_eye ? "申請 "+record.application_eye : record.eye;
            for (const value of [side,drugs[record.drug],chargeLabel(record.billing)]) {
              row.insertCell().textContent = value || "—";
            }
            const excerpt = row.insertCell();
            excerpt.textContent = record.text || "—";
            const notes = [...new Set(matches.map(m=>m.recorded).filter(Boolean))].sort().reverse();
            if (revisions.length>1 && notes.length) {
              const latest = notes[0]===revisions.at(-1);
              excerpt.prepend(el("span",latest ? "rt-note-new" : "rt-note-old",
                (latest ? "最新 " : "較早 ")+notes[0]));
            }
            const fromVisit=source==="SOAP" || source==="藥囑";
            if (fromVisit) soapLink(excerpt,record);
            const mentions=group(matches,m=>m.soap_id || m.recorded);
            if (fromVisit && mentions.size>1) {
              const history = el("details","rt-ivi-references");
              history.append(el("summary","","同一記載見於 " + mentions.size + " 次門診"));
              for (const visit of mentions.values()) {
                const texts = [...new Set(visit.map(m=>m.text))];
                const line=el("div","rt-ivi-note",(visit[0].recorded || "日期未載")+"　"+texts.join(" ／ "));
                soapLink(line,visit[0]);
                history.append(line);
              }
              excerpt.append(history);
            } else {
              for (const text of new Set(matches.slice(1).map(m=>m.text))) {
                if (text && text !== record.text) excerpt.append(el("div","",text));
              }
              if (source === "SOAP" && revisions.length<=1 && notes[0] && notes[0] !== day) {
                excerpt.append(el("div","rt-sub","記載於 " + notes[0] + " 門診"));
              }
            }
          }
        }
        modal.body.append(box("rt-overflow",table));
      }
      modal.body.append(el("span","rt-sub","藥囑的 IVR／IVL 為申請眼別。施打眼別以 SOAP 為主，手術紀錄為輔。"));
    }
    function needsReview(item) {
      return item.warning && !item.excluded && eyeShown(item);
    }
    function showEvents(warningsOnly=false) {
      const modal = popup("全部 IVI 紀錄",true);
      const {dialog,body} = modal;
      dialog.classList.add("rt-ledger");
      const title = dialog.querySelector(".rt-dialog-head");
      const status = el("span","rt-ledger-status");
      status.setAttribute("role","status");
      const filterWarnings = toggle("只看有警示的日期",warningsOnly,checked=>{
        if (pending) {
          filterWarnings.querySelector("input").checked=warningsOnly;
          return;
        }
        warningsOnly=checked;
        status.textContent="";
        draw();
        body.scrollTop=0;
      });
      title.insertBefore(box("rt-row rt-ledger-tools",status,filterWarnings),title.lastElementChild);
      const head = box("rt-ledger-head",el("span","","施打日期"),...sides.map(side=>{
        const label=el("span","",eyeName(side));
        label.dataset.eye=side;
        return label;
      }));
      // Drafts live only in this dialog. A shared OU entry has one draft and one saved ID.
      const drafts = new Map();
      let active;
      function collapse() {
        modal.error.hidden=true;
        if (!active) return;
        active.button.setAttribute("aria-expanded","false");
        active.button.removeAttribute("aria-controls");
        active.editor.remove();
        active=null;
      }
      function open(item,button,row) {
        if (pending) return;
        const same=active?.item.id===item.id;
        collapse();
        status.textContent="";
        if (same) return;
        const editor=box("rt-ledger-editor");
        editor.id=tabId+"-ledger-editor";
        editor.dataset.eye=known(item.eye);
        editor.setAttribute("role","group");
        editor.setAttribute("aria-label",item.date+" "+eyeName(item.eye)+" 核對 IVI 注射");
        active={item,button,editor};
        button.setAttribute("aria-expanded","true");
        button.setAttribute("aria-controls",editor.id);
        const onSaved = change=>{
          const offset=row.getBoundingClientRect().top;
          const side=button.parentElement.dataset.eye;
          drafts.delete(item.id);
          draw();
          status.textContent=change.excluded ? "已排除" : "已儲存";
          const cells=[...body.querySelectorAll(".rt-ledger-event")].filter(node=>node.dataset.id===change.id);
          const target=cells.find(node=>node.parentElement.dataset.eye===side) || cells[0];
          if (target) {
            const position=target.closest(".rt-ledger-row").getBoundingClientRect().top;
            body.scrollTop+=position-offset;
            target.focus({preventScroll:true});
            target.scrollIntoView({block:"nearest"});
          }
        };
        eventEditor(item,{...modal,body:editor,onSaved});
        const controls=[...editor.querySelectorAll(".rt-form input,.rt-form select,.rt-check input")];
        const values=()=>controls.map(c=>c.type==="checkbox" ? c.checked : c.value);
        const initial=values();
        if (drafts.has(item.id)) controls.forEach((c,i)=>{
          c[c.type==="checkbox" ? "checked" : "value"]=drafts.get(item.id)[i];
        });
        editor.oninput=()=>{
          const next=values();
          if (next.every((v,i)=>v===initial[i])) drafts.delete(item.id);
          else drafts.set(item.id,next);
          for (const node of row.querySelectorAll(".rt-ledger-event"))
            if (node.dataset.id===item.id) node.classList.toggle("rt-draft",drafts.has(item.id));
        };
        row.append(editor);
        const room=body.clientHeight-head.offsetHeight;
        if (row.offsetHeight>room) row.scrollIntoView({block:"start"});
        else row.scrollIntoView({block:"nearest"});
      }
      function draw() {
        collapse();
        const all=[...(data.events || [])].sort((a,b)=>String(b.date).localeCompare(String(a.date)));
        const dates=group(all,item=>item.date);
        const numbers=Object.fromEntries(sides.map(eye=>[eye,new Map(history[eye].map((e,i)=>[e.id,i+1]))]));
        body.replaceChildren(head);
        for (const [day,items] of dates) {
          if (warningsOnly && !items.some(needsReview)) continue;
          const row=box("rt-ledger-row",el("strong","rt-ledger-date",day || "日期待核對"));
          row.dataset.date=day;
          const unknown=items.filter(item=>!known(item.eye));
          for (const side of [...sides,""]) {
            if (side ? unknown.length===items.length : !unknown.length) continue;
            const cell=box("rt-ledger-cell");
            cell.dataset.eye=side;
            for (const item of side ? items.filter(item=>forEye(item,side)) : unknown) {
              const label=[day,eyeName(item.eye),drugName(item),item.excluded?"已排除":"",item.warning]
                .filter(Boolean).join("　");
              const button=action("",()=>open(item,button,row),"rt-ledger-event",label);
              button.dataset.id=item.id;
              button.classList.toggle("rt-excluded",!!item.excluded);
              button.classList.toggle("rt-draft",drafts.has(item.id));
              button.setAttribute("aria-expanded","false");
              const number=numbers[side]?.get(item.id);
              if (number) button.append(el("span","rt-ledger-index","#"+number));
              if (!side || item.eye==="OU") button.append(el("span","rt-ledger-tag",eyeName(item.eye)));
              const drug=el("span","rt-ledger-drug");
              if (item.drug) drug.append(el("b","","IVI-"+item.drug),el("span","",drugs[item.drug] || ""));
              else drug.append("藥物待核對");
              button.append(drug);
              if (item.excluded) button.append(el("span","rt-ledger-tag","已排除"));
              else {
                if (item.edited) button.append(el("span","rt-ledger-tag","已編修"));
                if (item.warning) button.append(el("span","rt-review-warning","⚠︎"));
              }
              cell.append(button);
            }
            if (!cell.childElementCount) cell.append(el("span","rt-ledger-empty","—"));
            row.append(cell);
          }
          body.append(row);
        }
        if (!head.nextElementSibling)
          body.append(box("rt-blank",warningsOnly ? "沒有待核對的警示。" : "沒有注射紀錄。"));
      }
      draw();
    }

    function switchPanel(panel) {
      if (panel!==activePanel) {
        settingsOpen = false;
        if (panel===chart) parkedLeft = timeline.querySelector(".rt-scroll")?.scrollLeft || 0;
        activePanel = panel;
        // Keep the image DOM, scroller, page positions and report selection intact.
        renderTools();
        if (panel===chart) renderTrend();
        else {
          if (timelineDirty) layout(parkedLeft);
          else body.scrollLeft = parkedLeft;
          // The chart viewer also lets users toggle report selections.
          syncChecks();
        }
      }
      tabs.querySelector('[aria-selected="true"]').focus({preventScroll:true});
    }
    function renderTrend() {
      if (trend) return trend.refresh();
      trend = window.RetinaTrend.mount(chart,{
        rangeButtons, edges,
        rows:()=>dates.filter(row=>inRange(row.date) && !filter.hiddenDates.has(row.date)),
        eye:()=>filter.eye, supportsCst:data.supports_cst!==false,
        getReportCst, cstIndicator, examLabels, drugs, editEvent, editImage,
        readText(row,report) {
          const note = popup(row.date+"　"+report.name);
          note.body.append(el("pre","",report.text || "未保存影像或報告文字。"));
        }
      });
    }
    function renderTools() {
      const images = activePanel===timeline;
      hideTip();
      for (const [i,panel] of panels.entries()) {
        const selected = panel===activePanel;
        panel.hidden = !selected;
        tabs.children[i].tabIndex = selected ? 0 : -1;
        tabs.children[i].setAttribute("aria-selected",String(selected));
      }
      const start = input("date", filter.start,"開始日期"), end = input("date",filter.end,"結束日期");
      start.onchange = end.onchange = () => {
        const first = dates[0]?.date || recent().start;
        setRange(start.value || (end.value ? first : ""),end.value || (start.value ? recent().end : ""));
      };
      const add = (key, name) => toggle(name,filter[key],value => {filter[key] = value; render();});
      const eyeSwitch = box("rt-eyes");
      eyeSwitch.setAttribute("role","group");
      eyeSwitch.setAttribute("aria-label","篩選眼別");
      for (const side of ["OD","OS","OU"]) {
        const value = side === "OU" ? "all" : side;
        const button = action(side,()=>{
          filter.eye = value;
          render(true);
          tools.querySelector(".rt-eyes [aria-pressed=true]").focus({preventScroll:true});
        },"",eyeName(side));
        button.setAttribute("aria-pressed",String(filter.eye===value));
        eyeSwitch.append(button);
      }
      const origin = input("date",filter.origin,"指定基準日");
      origin.onchange = () => {filter.origin = origin.value;render();};
      const ledger = box("rt-ledger-launch",action("核對 IVI",()=>showEvents()));
      const count = (data.events || []).filter(needsReview).length;
      if (count) ledger.append(action(String(count),()=>showEvents(true),"rt-ledger-badge",count+" 筆 IVI 待核對"));
      const actions = box("rt-row rt-commands",action("事審記錄",showReviews),ledger,action("新增 IVI",()=>editEvent()));
      const head = box("rt-row rt-apart",box("rt-row rt-switches",tabs,eyeSwitch),actions);
      if (data.records?.length) actions.prepend(action("歷次病歷",()=>showRecords("")));
      if (callbacks.analyze) {
        const analyze = action("影像辨識",()=>run(analyze,()=>callbacks.analyze()));
        actions.append(analyze);
      }
      if (data.issues?.length)
        actions.append(action("",showIssues,"rt-data-info","資料缺漏與核對提示（"+data.issues.length+"）"));
      const period = recent();
      for (const button of rangeButtons.children) {
        const range = displayPeriod(Number(button.dataset.months));
        button.setAttribute("aria-pressed",String(filter.start===range.start && filter.end===range.end));
      }
      const recentOnly = action("近 18 個月",()=>setRange(period.start,period.end));
      const allDates = action("全部歷史",()=>setRange("",""));
      const limited = !!(filter.start || filter.end);
      recentOnly.setAttribute("aria-pressed",String(filter.start===period.start && filter.end===period.end));
      allDates.setAttribute("aria-pressed",String(!limited));
      const dateBar = box("rt-display-range",
        box("rt-row rt-apart",el("strong","","顯示區間"),el("span","rt-sub","只篩選已下載的資料")),
        box("rt-range-fields",field("起始日",start),field("結束日",end)),
        box("rt-row",recentOnly,allDates));
      const settings = box("rt-settings",dateBar);
      const configure = action("顯示設定",()=>setSettings(!settingsOpen),"rt-settings-toggle","顯示設定");
      const order = box("rt-row",action("顯示日期",()=>{setSettings(false);datePicker();}));
      const reveal = action("展開所有日期",()=>{filter.hiddenDates.clear();render();});
      const compact = box("rt-row");
      if (limited) {
        const text = "已篩選 "+(filter.start || "最早")+" 至 "+(filter.end || "最新");
        const clear = action("×",()=>setRange("",""),"rt-range-clear","清除日期篩選");
        compact.append(box("rt-range-applied",el("span","",text),clear));
      }
      // Share the same per-eye controls between the timeline toolbar and the graph.
      (images ? compact : edges).append(notices);
      if (images) {
        const options = box("rt-row rt-options",add("acuity","VA"),add("injections","IVI"),
          add("first","距首針"),add("previous","距前針"));
        const originBar = box("rt-row",field("基準日",origin));
        if (filter.origin) originBar.append(action("清除基準",()=>{filter.origin="";render();}));
        settings.append(options,originBar);
        order.append(action(filter.desc ? "新到舊" : "舊到新",()=>{filter.desc=!filter.desc;render();}));
        compact.append(el("span","rt-sub",shown.length+" 個日期"));
        if (columns.some(c=>c.collapsed)) compact.append(action("展開所有欄",()=>{
          filter.collapsed.clear();
          render(true);
        }));
        const reports = shown.filter(row=>!row.folded).flatMap(row=>row.reports).filter(report=>report.images.length>1);
        const allOpen = reports.length && reports.every(report=>expanded.has(report.id));
        const expand = action(allOpen ? "全部報告收合" : "全部報告展開",()=>{
          for (const report of reports) {
            if (allOpen) expanded.delete(report.id);
            else expanded.add(report.id);
          }
          render();
        });
        expand.disabled = !reports.length;
        compact.append(expand);
      }
      if (filter.hiddenDates.size) order.append(reveal);
      settings.append(order);
      if (!images) actions.append(compact);
      actions.append(configure);
      const active = tools.contains(document.activeElement) ? document.activeElement : null;
      const role = active?.getAttribute("aria-label");
      const caption = active?.closest("label")?.textContent;
      tools.replaceChildren(head,settings);
      if (images) tools.insertBefore(box("rt-row rt-filter",compact,bar),settings);
      setSettings(settingsOpen);
      if (role || caption) {
        const next = [...tools.querySelectorAll("input,select")].find(control=>
          role ? control.getAttribute("aria-label")===role : control.closest("label")?.textContent===caption);
        next?.focus({preventScroll:true});
      }
    }
    function hideTip() {
      if (!activeTip) return;
      activeTip.hidden = true;
      activeTip = null;
      document.removeEventListener("keydown",dismissTip);
    }
    function dismissTip(event) {
      if (event.key==="Escape") hideTip();
    }
    function injectionJump(before,side,item,total) {
      const direction = before ? "before" : "after", eye = side || "unknown";
      const target = before ? "延伸至前次" : "延伸至下次";
      const summary = eyeName(side)+(before ? " · 區間前共 " : " · 區間後共 ")+total+(side ? " 針" : " 筆");
      const drug = item.drug ? "IVI-"+item.drug : "藥物待核對";
      const hint = el("span","rt-jump-action","點擊"+target);
      const tip = el("span","rt-jump-tip");
      tip.id = tabId+"-"+direction+"-"+eye;
      tip.setAttribute("role","tooltip");
      tip.hidden = true;
      tip.append(el("strong","",summary),el("span","",item.date+" · "+drug+(item.warning ? " ⚠ 待核對" : "")),hint);
      let preview = false;
      const button = action("",event=>{
        if (preview && event.detail) {
          preview = false;
          showTip(true);
          return;
        }
        setRange(before ? item.date : filter.start,before ? filter.end : item.date,item.date);
      });
      button.dataset.direction = direction;
      button.dataset.eye = eye;
      button.setAttribute("aria-label",target+" IVI · "+eyeName(side));
      button.setAttribute("aria-describedby",tip.id);
      button.append(RetinaTrend.syringeIcon(),el("strong","",side || "?"));
      if (item.warning) button.append(el("span","rt-jump-warning","⚠︎"));
      const wrap = el("span","rt-jump");
      wrap.append(button,tip);
      function showTip(touch=false) {
        hideTip();
        hint.textContent = (touch ? "再點一下" : "點擊")+target;
        activeTip = tip;
        tip.hidden = false;
        const rect = button.getBoundingClientRect(), bounds = root.getBoundingClientRect();
        const center = rect.left+(rect.width-tip.offsetWidth)/2;
        const left = Math.max(bounds.left,Math.min(center,bounds.right-tip.offsetWidth));
        tip.style.left = left-rect.left+"px";
        tip.classList.toggle("rt-above",rect.bottom+tip.offsetHeight+6>innerHeight && rect.top>tip.offsetHeight+6);
        document.addEventListener("keydown",dismissTip);
      }
      // Touch devices need a preview before activation. A mouse click or keyboard press acts immediately.
      button.onpointerdown = e=>{preview = e.pointerType==="touch" && tip.hidden;};
      wrap.onpointerenter = e=>{if (e.pointerType!=="touch") showTip();};
      wrap.onpointerleave = e=>{if (e.pointerType!=="touch" && activeTip===tip) hideTip();};
      button.onfocus = ()=>showTip(preview);
      button.onblur = ()=>{if (activeTip===tip) hideTip();};
      return wrap;
    }
    function renderNotices() {
      notices.replaceChildren();
      if (!filter.start && !filter.end) return;
      const eyes = filter.eye==="all" ? [...sides,""] : [filter.eye];
      for (const before of [true,false]) {
        const limit = before ? filter.start : filter.end;
        if (!limit) continue;
        const group = box(before ? "rt-before" : "rt-after");
        // The same sorted, non-excluded history drives injection numbers and both views.
        for (const side of eyes) {
          const items = history[side].filter(e=>before ? e.date<limit : e.date>limit);
          if (!items.length) continue;
          const item = before ? items.at(-1) : items[0];
          group.append(injectionJump(before,side,item,items.length));
        }
        if (group.childElementCount) notices.append(group);
      }
    }

    // Default to the current view, including every carousel page. Keep explicit
    // choices by original ID so OU and repeated clinical rows share one selection.
    function resetPicks(all,refresh = true) {
      allVisible = all;
      included = byKind();
      removed = byKind();
      if (refresh) syncChecks();
    }
    function choose(kind,id,checked) {
      if (checked) {
        included[kind].add(id);
        removed[kind].delete(id);
      } else {
        included[kind].delete(id);
        removed[kind].add(id);
      }
    }
    function pick(kind,item,title,text) {
      const wrap = toggle(text,selection[kind].has(item.id),checked=>{
        choose(kind,item.id,checked);
        syncChecks();
      }, title);
      const checkbox = wrap.querySelector("input");
      checkbox.dataset.kind = kind;
      checkbox.dataset.item = item.id;
      return wrap;
    }
    function aggregate(check,count,total) {
      check.indeterminate = count>0 && count<total;
      check.checked = total>0 && count===total;
      check.disabled = !total;
    }
    function syncChecks() {
      const visible = byKind();
      for (const row of shown) {
        if (row.folded) continue;
        for (const kind of Object.keys(labels)) {
          for (const item of row[kind]) visible[kind].add(item.id);
        }
      }
      selection = byKind();
      let hidden = 0;
      for (const kind of Object.keys(labels)) {
        for (const id of included[kind]) {
          // A partial snapshot may omit an earlier choice until its report arrives.
          if (!presentIds[kind].has(id)) continue;
          selection[kind].add(id);
          if (!visible[kind].has(id)) hidden++;
        }
        if (allVisible) {
          for (const id of visible[kind]) {
            if (!removed[kind].has(id)) selection[kind].add(id);
          }
        }
      }
      if (activePanel===chart) return;
      for (const checkbox of root.querySelectorAll("input[data-kind]")) {
        const checked = selection[checkbox.dataset.kind].has(checkbox.dataset.item);
        if (checkbox.checked!==checked) checkbox.checked=checked;
      }
      for (const row of shown) {
        if (row.folded) continue;
        let total = 0, n = 0;
        for (const kind of Object.keys(labels)) {
          total += row[kind].length;
          n += row[kind].filter(item=>selection[kind].has(item.id)).length;
        }
        aggregate(row.check,n,total);
      }
      for (const column of columns) {
        if (!column.check) continue;
        const count = column.imageIds.filter(id=>selection.images.has(id)).length;
        aggregate(column.check,count,column.imageIds.length);
      }
      const total = Object.values(selection).reduce((sum,items)=>sum+items.size,0);
      bar.hidden = !total && !Object.values(visible).some(items=>items.size);
      clear.disabled = exportButton.disabled = !total;
      const summary = Object.entries(labels).map(([kind,label])=>label+" "+selection[kind].size);
      if (hidden) summary.push("含已隱藏項目 "+hidden+" 筆");
      selectedItems.title = summary.join("　");
      selectedItems.replaceChildren(el("strong","","已選 "+total));
      if (hidden) selectedItems.append(el("span","rt-warn","含隱藏 "+hidden));
    }
    function previewExport() {
      const chosen = {};
      for (const kind of Object.keys(labels)) chosen[kind] = [...selection[kind]];
      const summaryLines = [];
      for (const row of dates) {
        const parts = [];
        for (const [kind,label] of Object.entries(labels)) {
          const n = row[kind].filter(item=>selection[kind].has(item.id)).length;
          if (n) parts.push(label+" "+n);
        }
        if (parts.length) summaryLines.push(row.date+"　"+parts.join(" · "));
      }
      run(exportButton,()=>callbacks.exportReport({...chosen,origin:filter.origin},
        {summary:selectedItems.title,summaryLines}));
    }
    function imageAsset(item,title,open) {
      const pdf = item.mime === "application/pdf";
      const url = localURL(item.url,pdf);
      if (!url) return el("p","rt-blank","未保存附件");
      if (pdf) {
        const link = el("a","rt-pdf","開啟 PDF");
        link.href = url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        return link;
      }
      const img = (open && thumbnails.get(url)?.pop()) || el("img");
      img.alt = title;
      img.loading = open ? "lazy" : "eager";
      img.decoding = "async";
      img.onerror = () => img.replaceWith(el("span","rt-img-error","無法預覽此影像"));
      if (img.src !== url) img.src = url;
      if (!open) return img;
      const button = action("",open,"rt-view","放大 "+title);
      button.append(img);
      return button;
    }
    function isCst(metric) {
      return String(metric.name).trim().toUpperCase() === "CST";
    }
    // Indexes refer to the displayed eye's sequence. Never assign an unspecified
    // OU measurement to either eye or use an OCR result that conflicts with it.
    function getReportCst(report,side) {
      if (data.supports_cst === false) return [];
      const values = new Map();
      for (const [index,item] of report.images.entries()) {
        for (const reading of item.metrics || []) {
          if (!isCst(reading)) continue;
          const eye = reading.eye || item.eye;
          const value = Number(reading.value);
          if (!sides.includes(eye) || !forEye(item,eye) || (sides.includes(side) && eye !== side) ||
              !Number.isInteger(value) || value < 1 || value > 9999) continue;
          const key = eye+"-"+value;
          if (!values.has(key)) values.set(key,new Map());
          const sources = values.get(key);
          const metric = {...reading,eye,value};
          if (!sources.has(item.id) || metric.verified) sources.set(item.id,{item,metric,index});
        }
      }
      return [...values.values()].map(group=>{
        const sources = [...group.values()];
        const best = sources.find(source=>source.metric.verified) || sources[0];
        return {...best,sources};
      });
    }
    function cstIndicator(verified) {
      const mark = verified ? el("span","rt-cst-confirmed","✓") : el("span","rt-cst-warning","⚠︎");
      mark.setAttribute("aria-hidden","true");
      return mark;
    }
    function reportCst(row,report,side,values) {
      const strip = box("rt-row rt-report-cst",el("strong","","CST"));
      for (const {item,metric,index,sources} of values) {
        const value = metric.eye+" "+metric.value+" µm";
        const status = metric.verified ? "已核對" : "OCR 候選，需核對";
        const source = "第 "+(index+1)+" 張";
        const more = sources.length > 1 ? "（共 "+sources.length+" 張）" : "";
        const title = "開啟 "+row.date+" "+report.name+" "+source+" · CST "+value+" · "+status+more;
        const button = action("",()=>editImage(row,report,side,item),"rt-cst-reading",title);
        button.dataset.eye = metric.eye;
        button.dataset.item = item.id;
        button.dataset.verified = String(!!metric.verified);
        button.append(el("strong","",value),cstIndicator(metric.verified));
        if (more) button.title += "\n同值來源　"+sources.map(s=>
          "第 "+(s.index+1)+" 張（"+(s.metric.verified ? "已核對" : "候選")+"）").join("、");
        strip.append(button);
      }
      return strip;
    }
    function metrics(item) {
      const info = box("rt-row rt-values");
      for (const metric of item.metrics || []) {
        if (isCst(metric)) continue;
        const title = [metric.eye,metric.name,metric.value,metric.unit].filter(v=>v != null && v !== "").join(" ");
        const status = metric.verified ? " · 已核對" : "";
        info.append(el("span",metric.verified ? "rt-verified" : "",title + status));
        if (metric.evidence) info.append(el("span","rt-sub",metric.evidence));
      }
      return info;
    }
    function cstEditor(item,eye) {
      const value = input("number","","CST 核對值（µm）");
      value.min = "1";
      value.max = "9999";
      value.step = "1";
      value.inputMode = "numeric";
      value.placeholder = "—";
      const panel = field("CST",value);
      panel.classList.add("rt-cst");
      const indicator = el("span","rt-cst-indicator");
      panel.append(el("span","rt-sub","µm"),indicator);
      const originals = item.ocr_metrics?.length ? item.ocr_metrics : item.metrics || [];
      // A single, unambiguous value can be offered for review. OCR for the other
      // eye can still be present in the library after an eye correction.
      function readings(source,verified) {
        return [...new Set(source.filter(m=>isCst(m) && !!m.verified===verified &&
          (m.eye || item.eye)===eye.value).map(m=>Number(m.value))
          .filter(n=>Number.isInteger(n) && n>=1 && n<=9999))];
      }
      function sync() {
        value.disabled = !sides.includes(eye.value);
        value.value = "";
        indicator.replaceChildren();
        const eligible = !value.disabled && forEye(item,eye.value);
        const verified = eligible ? readings(item.metrics || [],true) : [];
        const candidates = eligible ? readings(originals,false) : [];
        const source = verified.length ? verified : candidates;
        let text = value.disabled ? "請先選擇 OD 或 OS" : "手動輸入 CST";
        if (source.length===1) {
          value.value = source[0];
          indicator.append(cstIndicator(!!verified.length));
          text = verified.length ? "已核對" : "OCR 候選，請核對";
        } else if (source.length>1) {
          text = "有多個讀值，請核對原圖後手填";
          indicator.append(cstIndicator(false));
        }
        if (candidates.length) text += " · 原 OCR "+candidates.join("、")+" µm";
        panel.title = text;
        value.setAttribute("aria-description",text);
      }
      value.oninput = ()=>{
        indicator.replaceChildren();
        panel.title = "尚未儲存";
        value.setAttribute("aria-description",panel.title);
      };
      eye.onchange = sync;
      sync();
      return {panel,value};
    }
    function featureScores(features) {
      const panel = box("rt-features",el("strong","","研究模型分數"),
        el("span","rt-sub","僅供研究比對，不能作為臨床判斷依據。"));
      for (const result of features) {
        const value = [result.eye,result.name,result.score].filter(v=>v!=="" && v!=null).join(" ");
        panel.append(box("rt-row",el("strong","",value),
          el("span","rt-sub","模型 "+result.model+"　版本 "+result.version)));
      }
      return panel;
    }
    function editImage(row,report,side,initial) {
      const source = report.allImages?.length ? report.allImages : report.images;
      const all = source.some(item=>item.id===initial.id) ? source : [initial];
      const groups = new Map(sides.map(eye=>[eye,all.filter(item=>forEye(item,eye))]));
      groups.set("all",all);
      const label = row.date+" "+report.name;
      const modal = popup(label,true);
      modal.dialog.classList.add("rt-image-modal");
      const header = modal.dialog.querySelector(".rt-dialog-head");
      const current = el("strong","rt-image-eye");
      current.setAttribute("aria-live","polite");
      header.querySelector("h3").append(current);
      const filters = box("rt-image-filter");
      filters.setAttribute("role","group");
      filters.setAttribute("aria-label","本份報告顯示眼別");
      const controls = box("rt-viewer-nav",filters);
      header.insertBefore(controls,header.lastElementChild);
      const view = {fit:"best",scale:1};
      let active, displayed, zoom;
      modal.dialog.addEventListener("close",()=>zoom?.destroy(),{once:true});
      for (const [key,items] of groups) {
        const button = action(key === "all" ? "全部" : key,()=>switchTo(key));
        button.dataset.eye = key;
        button.disabled = !items.length;
        button.title = (key === "all" ? "整份報告" : eyeName(key)+"（含 OU 雙眼）")+" · "+items.length+" 張";
        filters.append(button);
      }
      function switchTo(key) {
        if (active === key || (active && pending)) return;
        const items = groups.get(key);
        if (!items.length) return;
        active = key;
        for (const button of filters.children)
          button.setAttribute("aria-pressed",String(button.dataset.eye === key));
        const position = items.findIndex(item=>item.id === (displayed || initial).id);
        const scope = key === "all" ? "整份報告" : eyeName(key);
        imagePager(items,Math.max(0,position),label+" "+scope+" ",(index,nav)=>{
          if (nav.parentElement !== controls) {
            controls.querySelector(".rt-pages")?.remove();
            controls.append(nav);
          }
          show(items[index]);
        },modal.dialog);
      }
      // Keep an in-progress edit when widening the filter or viewing the same OU
      // attachment in the other column. A different image gets its own fresh editor.
      function show(item) {
        if (displayed?.id === item.id) return;
        zoom?.destroy();
        zoom = null;
        displayed = item;
        const title = label+" "+eyeName(item.eye)+" 第 "+(all.indexOf(item)+1)+" 張";
        current.textContent = eyeName(item.eye);
        current.dataset.eye = known(item.eye);
        modal.dialog.setAttribute("aria-label",title);
        modal.error.hidden = true;
        modal.body.replaceChildren();
        modal.dialog.scrollTop = 0;
        const eye = select(eyes,known(item.eye),"影像眼別");
        const editor = data.supports_cst === false ? null : cstEditor(item,eye);
        const saveButton = action("儲存核對",()=>{
          if (!saveButton.isConnected || !modal.dialog.open) return;
          const change = {kind:"image",id:item.id,eye:eye.value};
          if (item.image_revision) change.image_revision=item.image_revision;
          if (editor) {
            const {value} = editor;
            const cst = value.value ? value.valueAsNumber : null;
            if (!value.validity.valid || (cst !== null && (!Number.isInteger(cst) ||
                !sides.includes(eye.value) || cst < 1 || cst > 9999))) {
              modal.error.textContent = "單眼 CST 核對值須為 1–9999 的正整數，或留白。";
              modal.error.hidden = false;
              value.focus();
              return;
            }
            change.cst = cst;
          }
          save(change,saveButton,modal);
        },"rt-primary");
        const edit = box("rt-image-edit",field("眼別",eye));
        edit.oninput = ()=>{ modal.error.hidden = true; };
        if (editor) edit.append(editor.panel);
        edit.append(saveButton);
        const toolbar = box("rt-image-tools",edit);
        const asset = imageAsset(item,title);
        const viewport = box("rt-original",asset);
        if (asset.tagName==="IMG") {
          zoom = imageZoom(viewport,asset,view);
          toolbar.append(zoom.group);
        }
        toolbar.append(pick("images",item,"勾選 "+title,"納入報告"));
        modal.body.append(toolbar,viewport,metrics(item));
        if (item.features?.length) modal.body.append(featureScores(item.features));
      }
      switchTo(sides.includes(side) && forEye(initial,side) ? side : "all");
    }
    // The dialog and the inline viewer share navigation, but not their current page.
    function imagePager(items,position,title,show,dialog) {
      const count = items.length;
      const nav = box("rt-pages");
      nav.setAttribute("role","group");
      nav.setAttribute("aria-label",title+"影像切換");
      const number = el("span","rt-num");
      number.setAttribute("aria-live","polite");
      // Replace the previous filter's keyboard handler, including a one-image view.
      if (count === 1) {
        if (dialog) dialog.onkeydown = null;
        number.textContent = "1 / 1";
        nav.append(number);
        return show(0,nav);
      }
      let index;
      const prev = action("上一張",()=>draw(index-1,prev),"rt-turn rt-prev",title+"上一張");
      const next = action("下一張",()=>draw(index+1,next),"rt-turn rt-next",title+"下一張");
      function draw(target,focus) {
        const page = (target+count)%count;
        // Do not clear a draft on an active dot or switch the attachment during a save.
        if (page === index || (dialog && pending && index !== undefined)) return;
        index = page;
        const start = Math.max(0,Math.min(index-2,count-5));
        const dots = box("rt-dots");
        for (let i=start;i<Math.min(count,start+5);i++) {
          const text = title+"第 "+(i+1)+" 張 "+eyeName(items[i].eye);
          const dot = action("",()=>draw(i,true),"rt-dot",text);
          if (i === index) dot.setAttribute("aria-current","true");
          dots.append(dot);
        }
        number.textContent = (index+1)+" / "+count;
        nav.replaceChildren(prev,dots,next,number);
        show(index,nav);
        if (focus) (focus === true ? dots.children[index-start] : focus).focus({preventScroll:true});
      }
      (dialog || nav).onkeydown = event => {
        if (event.defaultPrevented || event.altKey || event.ctrlKey || event.metaKey ||
            event.target.closest("select,textarea,input:not([type=checkbox]),[contenteditable=true]")) return;
        const target = {ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:count-1}[event.key];
        if (target === undefined) return;
        event.preventDefault();
        draw(target,true);
      };
      draw(Math.min(position,count-1));
    }
    function photo(row,report,side,item,index,nav,expand) {
      const title = row.date+" "+report.name+" "+eyeName(item.eye)+" 第 "+(index+1)+" 張";
      const open = ()=>editImage(row,report,side,item);
      const check = pick("images",item,"勾選 "+title,nav ? "勾選" : "第 "+(index+1)+" 張");
      const verify = data.supports_cst === false ? "核對眼別" : "核對眼別與 CST";
      const tools = box("rt-photo-tools",action("核對眼別",open,"rt-link",verify+" "+title));
      if (expand) tools.append(expand);
      const info = box("rt-photo-actions",check);
      if (nav) info.append(nav);
      info.append(tools);
      const values = metrics(item);
      if (side === "Color" || item.eye === "OU") {
        const badge = el("strong","rt-image-eye",eyeName(item.eye));
        badge.dataset.eye = known(item.eye);
        values.prepend(badge);
      }
      return box("rt-photo",imageAsset(item,title,open),info,values);
    }
    function gallery(row,report,side) {
      const card = box("rt-report");
      const values = getReportCst(report,side);
      if (values.length) card.append(reportCst(row,report,side,values));
      const items = report.images;
      const count = items.length;
      const title = row.date+" "+report.name+" "+(side === "Color" ? "" : eyeName(side)+" ");
      // Each eye keeps its own position, but both follow the report's expansion state.
      const key = JSON.stringify([report.id,side,side === "Color" ? filter.eye : ""]);
      card.dataset.key = key;
      const full = expanded.has(report.id);
      if (count === 1) card.append(photo(row,report,side,items[0],0));
      if (count > 1) {
        const caption = full ? "收合本份" : "展開本份";
        const expand = action(caption,()=>{
          if (full) expanded.delete(report.id);
          else expanded.add(report.id);
          render();
        },"rt-expand",title+caption);
        expand.setAttribute("aria-expanded",String(full));
        if (full) {
          card.append(box("rt-row rt-apart",el("span","rt-sub","共 "+count+" 張"),expand),
            box("rt-grid",...items.map((item,i)=>photo(row,report,side,item,i))));
        } else {
          const panel = box("rt-single");
          const page = items.findIndex(item=>item.id === pages.get(key));
          imagePager(items,Math.max(0,page),title,(index,nav)=>{
            pages.set(key,items[index].id);
            panel.replaceChildren(photo(row,report,side,items[index],index,nav,expand));
          });
          card.append(panel);
        }
      }
      if (report.text) card.append(details("報告文字",report.text));
      if (report.has_history && callbacks.records) card.append(action("歷史版本",()=>showHistory(row,report),
        "rt-link","檢視 "+title+"歷史版本"));
      if (!count && !report.text) card.append(el("span","rt-sub","未保存影像"));
      return card;
    }
    function showHistory(row,report) {
      const modal=popup(row.date+"　"+report.name+" 歷史版本",true);
      loadDetails(modal.body,{report_id:report.id},({history})=>{
        if (!history.length) modal.body.append("尚無已取代的版本。");
        for (const {revision,superseded,report:prior} of history) {
          const version=el("details","rt-details");
          version.append(el("summary","","版本 "+revision+"　"+superseded.slice(0,10)+" 已取代"));
          version.ontoggle=()=>{
            if (!version.open || version.childElementCount>1) return;
            if (prior.text) version.append(el("pre","",prior.text));
            for (const item of prior.images) {
              const link=el("a","rt-archived");
              const url=localURL(item.url,item.mime==="application/pdf");
              if (!url) continue;
              link.href=url;
              link.target="_blank";
              link.rel="noopener noreferrer";
              const title=eyeName(item.eye)+"　歷史影像";
              link.append(item.mime==="application/pdf" ? "開啟 PDF" : imageAsset(item,title));
              const label=[title,...(item.metrics||[]).filter(isCst).map(metric=>
                "CST "+metric.value+" µm"+(metric.verified ? " ✓" : " ⚠"))].join("　");
              version.append(box("rt-history-image",el("strong","",label),link,metrics(item)));
            }
          };
          modal.body.append(version);
        }
      });
    }
    // Keep the date rail, keyboard navigation and clinical information available
    // on long histories. Construct only nearby galleries, keeping the measured
    // height and page selection when an off-screen gallery is released.
    const deferred = new WeakMap();
    const observer = typeof IntersectionObserver==="function" ? new IntersectionObserver(entries=>{
      if (destroyed || timeline.hidden) return;
      for (const {target, isIntersecting} of entries) {
        const fill = deferred.get(target);
        if (!fill || !target.isConnected) continue;
        if (isIntersecting) {
          if (target.classList.contains("rt-deferred")) fill();
        } else if (target.childElementCount && !target.contains(document.activeElement) &&
                   !target.querySelector("details[open]")) {
          const height=target.getBoundingClientRect().height;
          if (!height) continue;
          target.style.height=height+"px";
          target.classList.add("rt-deferred");
          target.replaceChildren();
        }
      }
    },{rootMargin:"1200px 500px"}) : null;
    function fillReports(cell,row,items,side) {
      const fill = ()=>{
        cell.classList.remove("rt-deferred");
        cell.style.height="";
        cell.replaceChildren(...items.map(report=>gallery(row,report,side)));
      };
      if (!observer || shown.length<24 || !items.some(report=>report.images.length)) return fill();
      if (thumbnails.size) fill();
      else cell.classList.add("rt-deferred");
      deferred.set(cell,fill);
      observer.observe(cell);
    }
    function acuityItem(item,day,side,unplaced) {
      const label = [item.va && "VA "+item.va, item.vacc && "VAcC "+item.vacc].filter(Boolean).join("　");
      const line = box("rt-va",pick("acuity",item,"選取 "+day+" "+eyeName(side)+" 視力",label));
      // A measurement without a visible eye header still needs a side label.
      if (unplaced || item.eye==="OU") line.prepend(el("strong","rt-eye",item.eye || "眼別待核對"));
      return line;
    }
    function injection(event,side) {
      const title = "IVI - "+(drugs[event.drug] || "藥物待核對");
      const eye = known(event.eye) || "眼別待核對";
      const edit = action(title,()=>editEvent(event),"rt-edit-ivi",
        "查看來源與編修 "+event.date+" "+title+" "+eyeName(event.eye));
      edit.append(el("span","rt-ivi-eye",eye));
      const line = box("rt-ivi-line",
        pick("events",event,"選取 "+event.date+" "+eyeName(side)+" 注射",""),edit);
      if (event.warning) line.append(warningButton(event,"本次注射"));
      const note = box("rt-injection",line);
      note.dataset.eye = side;
      if (side) note.append(intervals(event,side));
      return note;
    }
    function clinicalRow(day,row,kind) {
      if (!row[kind].length) return;
      const isVA = kind==="acuity";
      const name = isVA ? "rt-acuity" : "rt-injections";
      const unplaced = box("rt-unplaced "+name);
      for (const side of [...sides,""]) {
        if (filter.eye!=="all" && filter.eye!==side) continue;
        const entries = row[kind].filter(item=>side ? forEye(item,side) : !known(item.eye));
        if (!entries.length) continue;
        // Mirror the same measurement/event IDs under each visible exam of this eye.
        const matches = columns.filter(c=>!c.collapsed && side && c.side===side);
        for (const column of matches.length ? matches : [null]) {
          const cell = box(name);
          cell.dataset.eye = side;
          for (const item of entries) cell.append(isVA ? acuityItem(item,row.date,side,!column) : injection(item,side));
          if (!column) unplaced.append(cell);
          else {
            cell.style.gridColumn = String(columns.indexOf(column)+2);
            day.append(cell);
          }
        }
      }
      // Preserve unassigned events and values whose corresponding image column was folded.
      if (unplaced.childElementCount) day.append(unplaced);
    }
    function dayBlock(row) {
      const day = el("article","rt-day");
      day.dataset.date = row.date;
      function fold() {
        if (row.folded) filter.hiddenDates.delete(row.date);
        else filter.hiddenDates.add(row.date);
        const top = day.getBoundingClientRect().top;
        render();
        const next = timeline.querySelector('[data-date="'+row.date+'"]');
        if (next) {
          window.scrollBy(0,next.getBoundingClientRect().top-top);
          next.querySelector(".rt-fold-date")?.focus({preventScroll:true});
        }
      }
      if (row.folded) {
        const line = action(row.date,fold,"rt-fold-date","展開 "+row.date);
        line.setAttribute("aria-expanded","false");
        day.classList.add("rt-folded-day");
        day.append(line);
        return day;
      }
      const date = toggle(row.date,false,checked=>{
        for (const kind of Object.keys(labels)) {
          for (const item of row[kind]) choose(kind,item.id,checked);
        }
        syncChecks();
      },"勾選 "+row.date+" 的全部顯示項目");
      row.check = date.querySelector("input");
      const collapse = action("",fold,"rt-link rt-fold-date","收合 "+row.date);
      collapse.setAttribute("aria-expanded","true");
      const rail = box("rt-rail",box("rt-row rt-date",collapse,date));
      const links = box("rt-shortcuts");
      if (row.soap.length) links.append(action("當日 SOAP",()=>showRecords(row.date),"rt-link rt-soap"));
      if (filter.origin) links.append(el("span","rt-sub","距基準 "+weeks(row.date,filter.origin)));
      day.append(rail);
      clinicalRow(day,row,"acuity");
      const reports = group(row.reports,report=>report.key);
      const available = new Set(row.available.map(report=>report.key));
      const linked = new Set();
      columns.forEach((column,index)=>{
        if (available.has(column.key) && (columns.length>2 || column.collapsed)) {
          const label = column.side ? column.label : columnLabel(column);
          if (!linked.has(label)) {
            linked.add(label);
            const link = action(label,()=>{
              if (!column.collapsed) return jumpTo(column);
              for (const c of columns) if (c.name===column.name) filter.collapsed.delete(c.key);
              render(false,column.key);
            },"rt-link","跳至 "+row.date+" "+label);
            if (column.collapsed) link.classList.add("rt-closed");
            links.append(link);
          }
        }
        if (!row.reports.length) return;
        const cell = box(column.collapsed ? "rt-fold" : "rt-exam");
        cell.style.gridColumn = String(index+2);
        day.append(cell);
        if (column.collapsed) return;
        cell.dataset.eye = column.side;
        cell.setAttribute("aria-label",columnLabel(column));
        if (!reports.has(column.key)) {
          cell.classList.add("rt-absent");
          cell.append(el("span","rt-sub","—"));
        } else fillReports(cell,row,reports.get(column.key),column.side);
      });
      if (links.childElementCount) rail.append(links);
      clinicalRow(day,row,"events");
      return day;
    }
    function columnHead(column) {
      const label = columnLabel(column);
      const button = action("",()=>{
        if (column.collapsed) filter.collapsed.delete(column.key);
        else filter.collapsed.add(column.key);
        render();
        const replacement = timeline.querySelectorAll(".rt-column-head")[columns.findIndex(c=>c.key===column.key)];
        replacement?.focus({preventScroll:true});
      },"rt-column-head",(column.collapsed ? "展開 " : "收合 ")+label+" 欄");
      button.dataset.eye = column.side;
      button.setAttribute("aria-expanded",String(!column.collapsed));
      button.append(el("span","rt-caption",column.label));
      if (column.side!=="Color") button.append(el("span","rt-eye",column.side || "待核對"));
      button.title += "　"+column.name;
      const head = box("rt-column",button);
      head.dataset.eye = column.side;
      if (!column.collapsed) {
        const check = input("checkbox","","勾選 "+label+" 欄全部影像");
        check.className = "rt-column-check";
        check.title = label+" · 選取或取消所有展開日期的影像，含輪播內其他頁";
        column.imageIds = [...new Set(shown.filter(row=>!row.folded)
          .flatMap(row=>row.reports.filter(report=>report.key===column.key)
            .flatMap(report=>report.images.map(image=>image.id))))];
        check.onchange = ()=>{
          for (const id of column.imageIds) choose("images",id,check.checked);
          syncChecks();
        };
        column.check = check;
        head.append(check);
      }
      return head;
    }
    function jumpTo(column) {
      const heads = timeline.querySelectorAll(".rt-column");
      const target = heads[columns.findIndex(c=>c.key===column.key)];
      body.scrollLeft = target.offsetLeft-heads[0].offsetLeft;
      target.querySelector(".rt-column-head").focus({preventScroll:true});
    }
    function daySignature(row) {
      if (row.folded) return "folded";
      // The first and prior injection can change when earlier history arrives,
      // even when this date's event itself did not change.
      const reference = event=>event && [event.id,event.date,event.warning];
      return JSON.stringify([!!row.soap.length,row.acuity,row.events.map(event=>[
        event.id,event.eye,event.drug,event.warning,...sides.map(side=>{
          const span=intervalByEye[side].get(event.id);
          return span && [span.number,filter.first && reference(span.first),filter.previous && reference(span.previous)];
        })
      ]),row.available.map(r=>r.key),row.reports.map(r=>[
        r.id,r.key,r.text,r.has_history,r.allImages,expanded.has(r.id)
      ])]);
    }
    function reconcileDays() {
      const format = JSON.stringify([columns.map(c=>[c.key,c.collapsed]),filter.eye,filter.origin,
        data.supports_cst,shown.length>=24]);
      const next = new Map();
      let before=board.firstElementChild;
      for (const row of shown) {
        const old=mountedDays.get(row.date), signature=daySignature(row);
        let slot=old;
        if (old && dayLayout===format && signature===old.signature) {
          row.check=old.check;
        } else {
          // Only recycle thumbnails from the row being replaced. Identical
          // image bytes can legitimately occur in another eye or date.
          if (old) for (const img of old.node.querySelectorAll(".rt-view img")) {
            if (!thumbnails.has(img.src)) thumbnails.set(img.src,[]);
            thumbnails.get(img.src).push(img);
          }
          slot={node:dayBlock(row),signature,check:row.check};
          thumbnails.clear();
        }
        next.set(row.date,slot);
        if (slot.node===before) before=before.nextElementSibling;
        else board.insertBefore(slot.node,before);
        if (old && old!==slot && before===old.node) before=before.nextElementSibling;
      }
      for (const [date,old] of mountedDays) if (next.get(date)!==old) {
        if (observer) for (const cell of old.node.querySelectorAll(".rt-exam")) observer.unobserve(cell);
        old.node.remove();
      }
      dayLayout=format;
      mountedDays=next;
    }
    body.addEventListener("focusin",event=>{
      for (const cell of event.target.closest(".rt-day")?.querySelectorAll(".rt-deferred") || [])
        deferred.get(cell)?.();
    });
    function layout(left, targetKey) {
      timelineDirty=false;
      const heads = columns.map(columnHead);
      // Both grids use the same tracks. Only the body scrolls horizontally, leaving
      // the header sticky in the document without nesting a second vertical viewport.
      const tracks = columns.map(c=>c.collapsed ? "var(--rt-fold)" : "var(--rt-width)");
      timeline.style.setProperty("--rt-tracks", ["var(--rt-rail)",...tracks].join(" "));
      timeline.classList.toggle("rt-only",columns.filter(c=>!c.collapsed).length===1);
      timeline.querySelector(".rt-head-viewport")?.remove();
      timeline.querySelector(":scope > .rt-blank")?.remove();
      reconcileDays();
      if (columns.length) {
        const step = direction => {
          const offset = body.scrollLeft;
          const stops = heads.map(h=>h.offsetLeft-heads[0].offsetLeft);
          const to = direction>0 ? stops.find(x=>x>offset+2) : stops.findLast(x=>x<offset-2);
          body.scrollLeft = to ?? (direction>0 ? body.scrollWidth : 0);
        };
        const prev = action("",()=>step(-1),"rt-shift","上一欄");
        const next = action("",()=>step(1),"rt-shift","下一欄");
        const jump = select({"":"滾輪橫移",...Object.fromEntries(columns.map((c,i)=>
          ["c"+i,columnLabel(c)]))},"","跳至檢查欄");
        jump.title = "在欄標上使用滾輪橫移，或選擇檢查快速定位";
        jump.onchange = ()=>{
          if (!jump.value) return;
          jumpTo(columns[Number(jump.value.slice(1))]);
          jump.value = "";
        };
        const control = box("rt-navigate",prev,jump,next);
        const row = box("rt-head-row",control,...heads);
        const head = box("rt-head-viewport",row);
        timeline.prepend(head);
        const sync = ()=>{head.scrollLeft = body.scrollLeft;};
        body.onscroll = sync;
        head.addEventListener("focusin",e=>{
          const target = e.target.closest(".rt-column");
          if (!target) return;
          const start = target.offsetLeft-heads[0].offsetLeft;
          const end = start+target.offsetWidth+control.offsetWidth-body.clientWidth;
          if (start<body.scrollLeft) body.scrollLeft = start;
          else if (end>body.scrollLeft) body.scrollLeft = end;
          sync();
        });
        const pan = event=>{
          if (event.ctrlKey || event.metaKey || event.altKey) return;
          const amount = Math.abs(event.deltaX)>Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
          const before = body.scrollLeft;
          body.scrollLeft += amount*(event.deltaMode===1 ? 32 : event.deltaMode===2 ? body.clientWidth : 1);
          if (before!==body.scrollLeft) {
            event.preventDefault();
            sync();
          }
        };
        head.addEventListener("wheel",pan,{passive:false});
        body.onwheel=event=>{if (event.shiftKey) pan(event);};
        body.scrollLeft = left;
        const target = columns.find(c=>c.key===targetKey);
        if (target) jumpTo(target);
        sync();
      } else body.onscroll=body.onwheel=null;
      if (!shown.length) timeline.append(el("p","rt-blank",data.partial ?
        "目前只有部分資料，尚無符合篩選條件的紀錄。" : "目前篩選範圍內沒有可顯示的資料。請調整日期、眼別或檢查欄。"));
    }
    function render(reset = false, targetKey) {
      const left = reset ? 0 : body.scrollLeft;
      const rows = dates.filter(row=>inRange(row.date));
      columns = makeColumns(rows);
      shown = rows.map(visibleRow).filter(row=>row.acuity.length || row.events.length || row.available.length || row.soap.length);
      if (filter.desc) shown.reverse();
      renderTools();
      renderNotices();
      if (activePanel===timeline) layout(left,targetKey);
      else {
        timelineDirty=true;
        if (reset) parkedLeft=0;
      }
      syncChecks();
      if (activePanel===chart) renderTrend();
    }
    update(initial);
    return {
      getRange:()=>({start:filter.start,end:filter.end}),
      setRange,
      update,
      destroy() {
        destroyed = true;
        hideTip();
        if (observer) observer.disconnect();
        trend?.destroy();
        document.removeEventListener("pointerdown",dismissSettings);
        root.querySelectorAll("dialog").forEach(d=>d.close());
        root.remove();
      }
    };
  }
  return {mount,recent};
})();
