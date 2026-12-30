"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  const query = new URLSearchParams(location.search);
  const account = query.get("account"), cohort = query.get("cohort");
  const base = "/api/accounts/" + account;
  const rail = $("#r-patients"), rows = $("#r-rows"), search = $("#r-search");
  const showFacts = ClinicalUI.patientFacts($("#r-facts"));
  const source = $("#g-source"), body = $("#g-body"), range = $("#r-range");
  const compact = matchMedia("(max-width:1023px)");
  const timeline = $("#g-timeline"), graph = $("#g-trend"), filters = $("#g-filters");
  const kinds = GlaucomaTrend.labels;
  const labels = {running:"更新中", queued:"等候中", paused:"暫停", interrupted:"已中斷",
    partial:"部分完成", failed:"未完成", cancelled:"已停止", completed:"已完成", skipped:"已略過", idle:""};
  const embedded = window.parent !== window;
  const state = embedded ? parent.ToolWorkspace?.glaucomaState(account, cohort) || {} : {};
  const checked = state.checked ??= new Set();
  const views = state.views ??= new Map();
  let config, queue, online = false, timer, loading = false, retry = false, commandSeq = 0, statusDay = "";
  let people = new Map(), current = "", generation = 0, revision, course, view, trend, gallery;
  let picks, editor, exporting = false;
  let modalTicket = 0, pending = false, preferred = query.get("focus") || state.current;
  const rowCache = new Map(), patientRows = new Map();

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(text, click, cls) {
    const item = el("button", text, cls);
    item.type = "button"; item.onclick = click;
    return item;
  }
  function error(message = "") {
    $("#r-alert").hidden = !message;
    $("#r-alert").textContent = message;
  }
  async function request(path, values) {
    const options = {headers: LocalSession.headers(), cache:"no-store", redirect:"error"};
    if (values) {
      Object.assign(options.headers, {"Content-Type":"application/json","X-CSRF-Token":config.csrf,
        "X-Database-Context":config.context});
      options.method = "POST";
      options.body = JSON.stringify({...values,cohort_id:cohort});
    }
    const res = await fetch(base + path, options), data = await res.json();
    if (!res.ok) throw new Error(data.error || "讀取本機資料失敗。");
    return data;
  }
  const api = (name, fields={}) => request("/analysis/glaucoma/" + name, fields);
  const capture = GlaucomaCapture.create({
    api,trigger:$("#g-capture"),status:$("#g-capture-status"),render,open:openCapture,
    scheduled:()=>{
      if (embedded) parent.postMessage({type:"bot:capture-started",account},location.origin);
      schedule(250);
    },
    reloadOnClose:()=>{pending=true;},
    current:snapshot=>course===snapshot && snapshot.mrn===current && people.has(current) &&
      (!embedded || window.frameElement?.isConnected)
  });
  function asset(report, file, preview=false) {
    const params = new URLSearchParams({glaucoma:"1", context:config.context, cohort_id:cohort,
      mrn:current, report_id:report.id, id:file.digest});
    if (preview && file.mime === "application/pdf") params.set("preview","1");
    return LocalSession.resourceURL(base + "/analysis/asset?" + params);
  }

  function collapse(value) {
    state.collapsed = value;
    $("#r-layout").classList.toggle("patients-collapsed", value);
    rail.hidden = value;
    const toggle = $("#r-toggle");
    toggle.setAttribute("aria-expanded", String(!value));
    toggle.title = value ? "展開病人清單" : "收合病人清單";
    toggle.setAttribute("aria-label", toggle.title);
    if (!value) rows.scrollTop = state.railScroll || 0;
  }
  $("#r-toggle").onclick = () => collapse(!state.collapsed);
  compact.onchange = () => collapse(compact.matches);
  rows.onscroll = () => {if (!rail.hidden) state.railScroll = rows.scrollTop;};
  $("#r-name").onclick = () => {
    if (search.value) {search.value = state.search = ""; filterPeople();}
    collapse(false);
    patientRows.get(current)?.item.scrollIntoView({block:"nearest"});
  };
  function selection() {
    $("#r-selection-count").textContent = checked.size ? "已選 " + checked.size + " 位" : "";
    $("#r-clear-selection").disabled = $("#r-handoff").disabled = !checked.size;
  }
  $("#r-clear-selection").onclick = () => {
    checked.clear(); selection();
    for (const entry of patientRows.values()) entry.check.checked = false;
  };
  $("#r-handoff").onclick = () => {
    if (embedded && !config.read_only && checked.size) {
      parent.postMessage({type:"bot:analysis-handoff",account,cohort,module:"glaucoma",mrns:[...checked]},location.origin);
    }
  };
  function filterPeople() {
    const term = search.value.trim().toLowerCase();
    let count = 0;
    for (const {row,item} of patientRows.values()) {
      row.hidden = !item.dataset.patientMrn.includes(term) && !item.firstChild.textContent.toLowerCase().includes(term);
      if (!row.hidden) count++;
    }
    $("#r-count").textContent = (term ? count+" / " : "") + people.size + " 位";
    const empty = rows.querySelector(".patient-rail-empty");
    if (empty) empty.hidden = !!count;
  }
  search.oninput = () => {state.search = search.value; filterPeople(); rows.scrollTop = 0;};
  search.onkeydown = event => {
    if (event.isComposing) return;
    const list = rows.querySelectorAll(".patient-rail-row:not([hidden]) button");
    if (event.key === "Enter" && list.length === 1) list[0].click();
    if (event.key === "ArrowDown") list[0]?.focus();
  };
  rows.onkeydown = event => {
    if (!["ArrowDown","ArrowUp"].includes(event.key)) return;
    event.preventDefault();
    const targets = all("#r-rows .patient-rail-row:not([hidden]) " + event.target.tagName);
    const index = targets.indexOf(event.target) + (event.key === "ArrowDown" ? 1 : -1);
    if (index < 0) search.focus();
    else targets[index]?.focus();
  };
  function renderPeople() {
    const offer = embedded && !config.read_only;
    $("#r-patient-actions").hidden = !offer;
    const changed = people.size !== patientRows.size || [...people].some(([key, member]) =>
      !patientRows.has(key) || patientRows.get(key).name !== member.name);
    if (changed || !rows.children.length) {
      const fragment = document.createDocumentFragment();
      for (const key of checked) if (!people.has(key)) checked.delete(key);
      for (const key of views.keys()) if (!people.has(key)) views.delete(key);
      patientRows.clear();
      for (const [mrn, member] of people) {
        const name = ClinicalUI.patientName(member.name);
        const row = el("div",null,"patient-rail-row"), item = button("", () => select(mrn,true), "patient-rail-item");
        const check = el("input"), label = el("label",null,"patient-rail-check");
        check.type = "checkbox"; check.checked = checked.has(mrn); check.dataset.handoffMrn = mrn;
        check.setAttribute("aria-label","勾選 "+name+" "+mrn);
        check.onchange = () => {if (check.checked) checked.add(mrn); else checked.delete(mrn); selection();};
        label.append(check); if (offer) row.append(label);
        const badge = el("small");
        item.dataset.patientMrn = mrn;
        item.append(el("strong",name),el("span",mrn,"r-number"),badge);
        row.setAttribute("role","listitem"); row.append(item); fragment.append(row);
        patientRows.set(mrn,{row,item,check,badge,name:member.name});
      }
      fragment.append(el("p","找不到符合的病人","patient-rail-empty"));
      rows.replaceChildren(fragment); filterPeople(); selection();
      rows.scrollTop = state.railScroll || 0;
    }
    for (const [mrn, {badge,item}] of patientRows) {
      const person = people.get(mrn);
      const status = person.status, text = person.cache_cleared && !person.active_run_id ? "已清除" :
        person.ready && status === "idle" ? "已完成" :
        queue.priority_mrn === mrn && status==="queued" ? "優先等候" : labels[status] || "";
      if (badge.textContent !== text) {badge.textContent = text; badge.dataset.state = status;}
      item.setAttribute("aria-current",String(mrn === current));
    }
  }
  function progress() {
    const paused = queue.state === "paused", total = people.size;
    const count = total - queue.pending.length;
    $("#r-queue").hidden = !online || !total;
    $("#r-queue span").textContent = (paused ? "已暫停 " : "已處理 ") + count + " / " + total;
    const bar = $("#r-queue progress");
    bar.max = total || 1; bar.value = count;
    const action = $("#r-queue-action");
    action.hidden = !retry && !paused && !queue.pending.length;
    action.textContent = retry ? "重試" : paused ? "繼續" : "暫停";
    $("#g-reason").textContent = !online ? "本機檢閱" : paused ? queue.reason : "";
    const member = people.get(current);
    $("#r-name").textContent = member ? ClinicalUI.patientName(member.name) || "定位病人" : "目前清單沒有病人";
    showFacts(member);
    const status = member?.status;
    $("#r-refresh").hidden = !online || !member;
    $("#r-refresh").disabled = !!member?.active_run_id;
    $("#r-partial").hidden = !member || status === "completed" || status === "idle";
    $("#r-partial").textContent = labels[status] || "";
  }
  function schedule(delay) {
    clearTimeout(timer);
    timer = setTimeout(() => poll(),delay);
  }
  async function poll(start=false) {
    clearTimeout(timer);
    const seq = ++commandSeq;
    try {
      const day = ClinicalUI.taipeiDay(), next = await api("status");
      if (seq !== commandSeq) return;
      statusDay = day;
      people = new Map(next.members.map(row => [row.mrn,row]));
      online = next.online && !config.read_only;
      queue = next.queue;
      capture.pause(queue.state==="paused",people.get(current)?.capture);
      renderPeople();
      if (!people.has(current)) {
        select(people.has(preferred) ? preferred : people.keys().next().value || "");
        preferred = "";
      } else if (revision !== people.get(current).data_revision) {
        if (loading || source.open && !source.classList.contains("clinical-capture") || exporting) pending = true;
        else load();
      }
      progress();
      if (start && online && people.size) {
        await command("start",current);
        return;
      }
      if (["queued","running"].includes(people.get(current)?.capture)) schedule(750);
      else if (online && (queue.state !== "paused" && queue.pending.length ||
          next.members.some(row => row.active_run_id))) schedule(1300);
    } catch (e) {
      if (seq === commandSeq) {
        error(e.message);
        $("#r-queue").hidden = false;
        retry = true; $("#r-queue-action").hidden = false;
        $("#r-queue-action").textContent = "重試";
      }
    }
  }
  async function command(action,mrn="") {
    if (!online && action !== "start") return;
    ++commandSeq;
    clearTimeout(timer);
    try {
      await api("queue",{action,mrn});
      retry = false; error();
    } catch (e) {
      error(e.message);
      retry = action === "start";
    }
    await poll();
  }
  $("#r-queue-action").onclick = () => retry ? poll(true) : command(queue.state==="paused" ? "resume" : "pause");
  window.addEventListener("message",event => {
    const message = event.data;
    if (event.source === parent && event.origin === location.origin && message?.type === "bot:worklist-updated" &&
        message.account === account && message.cohort === cohort) poll();
  });

  function select(mrn, prioritize=false) {
    if (current !== mrn || !mrn) {
      ++generation; current = state.current = mrn;
      revision = null; loading = pending = false;
      editor = null;
      $("#g-saved").hidden = true;
      source.close(); range.close(); $(".r-proof")?.close(); error();
      picks = null; $("#g-output").hidden = true;
      trend?.destroy(); trend = course = null;
      capture.attach(null);
      rowCache.clear(); timeline.replaceChildren(); graph.replaceChildren();
      $("#g-issues").textContent = $("#r-summary").textContent = "";
      $("#g-history").disabled = true; $("#r-name").disabled = !mrn;
      $("#g-toolbar").hidden = filters.hidden = $("#g-range-error").hidden = true;
      $("#g-filter").setAttribute("aria-expanded","false");
      FileCompare.context(account,mrn,ClinicalUI.patientName(people.get(mrn)?.name));
      for (const [key, {item}] of patientRows) item.setAttribute("aria-current",String(key === mrn));
      if (!mrn) return;
      if (!views.has(mrn)) views.set(mrn,{mode:"timeline",eye:"OU",start:"",end:"",ascending:false,
        hidden:new Set(),folded:new Set(),pages:new Map(),scroll:0,images:false,trend:{}});
      view = views.get(mrn);
      view.collapsed ??= new Set();
      view.expanded ??= new Set();
      view.eventDrafts ??= new Map();
      for (const input of all("#g-kinds input")) input.checked = input.value==="images" ? view.images : !view.hidden.has(input.value);
      filters.elements.start.value = view.start; filters.elements.end.value = view.end;
      progress(); load(true);
    }
    if (prioritize && online && mrn && queue.state !== "paused") {
      const day = ClinicalUI.taipeiDay(), member = people.get(mrn);
      if (queue.pending.includes(mrn)) command("prioritize",mrn);
      else if (day !== config.today && member && !member.cache_cleared && !member.active_run_id &&
               (statusDay !== day || !member.ready && !member.attempted)) command("selected",mrn);
    }
    if (prioritize && compact.matches) collapse(true);
  }
  async function load(first=false) {
    const ticket = ++generation, token = people.get(current)?.data_revision;
    const scroll = view.scroll;
    loading = true; pending = false;
    const busy = first && ClinicalUI.loading("讀取已保存的眼科資料");
    if (busy) {timeline.hidden = false; graph.hidden = true; timeline.replaceChildren(busy);}
    try {
      const result = await api("read",{mrn:current});
      if (ticket !== generation || current !== result.mrn) return;
      if (!first && source.open) {
        capture.sync(result);
        revision = token; pending = true; return;
      }
      revision = token; course = result;
      capture.attach(course,view);
      $("#g-toolbar").hidden = false;
      if (busy) busy.remove();
      render();
      if (first) window.scrollTo(0,scroll);
    } catch (e) {
      if (ticket === generation) error(e.message);
    } finally {
      if (busy) {busy.dispose(); busy.remove();}
      if (ticket === generation) {loading = false; if (pending && !source.open) load();}
    }
  }
  window.addEventListener("scroll",() => {if (course && !source.open) view.scroll = window.scrollY;},{passive:true});

  function filtered() {
    const {start,end,eye} = view;
    const matches = side => eye === "OU" || !side || side === "OU" || side === eye;
    const dates = course.dates.filter(d => (!start || d.date >= start) && (!end || d.date <= end))
      .map(d=>({...d,measurements:d.measurements.filter(m=>matches(m.side)),
        events:(d.events || []).filter(event=>matches(event.eye))}));
    const medications = course.medications.filter(m => matches(m.eye) &&
      ((!start || m.date >= start) && (!end || m.date <= end) ||
       (!start || (m.end || m.start) >= start) && (!end || m.start <= end)));
    const issued = new Set(medications.map(m=>m.date));
    return {dates:dates.filter(d=>d.measurements.length || d.reports.length || d.visits.length ||
      d.events.length || issued.has(d.date)),medications,start,end,eye};
  }
  function switchMode(mode, date) {
    if (!course) return;
    if (view.mode!=="trend") view.left = timeline.querySelector(".rt-scroll")?.scrollLeft || 0;
    view.mode = mode;
    if (date) {
      view.folded.delete(date);
      // Preserve the filter when the selected date is already visible.
      const day = course.dates.find(d=>d.date===date);
      if (view.images && !day?.reports.some(r=>!view.hidden.has(r.kind) && !view.collapsed.has(r.kind))) {
        view.images = false;
        $("#g-kinds [value=images]").checked = false;
      }
    }
    render();
    if (date) ClinicalTimeline.focusDay(timeline,rowCache.get(date)?.node);
  }
  const tabs = all("#g-toolbar [data-view]");
  for (const tab of tabs) {
    tab.onclick = () => switchMode(tab.dataset.view);
    tab.onkeydown = event => {
      if (!["ArrowLeft","ArrowRight","Home","End"].includes(event.key) || event.altKey || event.ctrlKey) return;
      event.preventDefault();
      const next = event.key === "Home" ? tabs[0] : event.key === "End" ? tabs.at(-1) : tabs.find(t=>t!==tab);
      next.click(); next.focus();
    };
  }
  for (const control of all("[data-eye]")) control.onclick = () => {view.eye = control.dataset.eye; render();};
  $("#g-sort").onclick = () => {view.ascending = !view.ascending; render();};
  function settings(open) {
    filters.hidden = !open;
    $("#g-filter").setAttribute("aria-expanded",String(open));
  }
  $("#g-filter").onclick = () => settings(filters.hidden);
  document.addEventListener("pointerdown",event=>{
    if (!filters.hidden && !filters.contains(event.target) && !$("#g-filter").contains(event.target)) settings(false);
  });
  document.addEventListener("keydown",event=>{
    if (event.key==="Escape" && !filters.hidden) {
      settings(false);
      $("#g-filter").focus();
    }
  });
  function monthsBefore(count, today) {
    const date = new Date(today), day = date.getUTCDate();
    date.setUTCMonth(date.getUTCMonth()-count+1,0);
    date.setUTCDate(Math.min(day,date.getUTCDate()));
    return date.toISOString().slice(0,10);
  }
  function setRange(start,end) {
    const invalid = start && end && start>end;
    const alert = $("#g-range-error");
    alert.hidden = !invalid;
    alert.textContent = invalid ? "開始日不能晚於結束日。" : "";
    if (invalid) return;
    filters.elements.start.value = view.start = start;
    filters.elements.end.value = view.end = end;
    render();
  }
  function applyRange() {
    setRange(filters.elements.start.value,filters.elements.end.value);
  }
  filters.onsubmit = event => {event.preventDefault(); applyRange();};
  filters.elements.start.onchange = filters.elements.end.onchange = applyRange;
  $("#g-reset").onclick = $("#g-limited button").onclick = () => setRange("","");
  $("#g-recent").onclick = () => {
    const today = ClinicalUI.taipeiDay();
    setRange(monthsBefore(18,today),today);
  };
  $("#g-dates").onclick = () => {
    settings(false);
    openSource("顯示日期","keep");
    source.classList.add("g-date-dialog");
    const list = el("div",null,"rt-date-list"), actions = el("div",null,"rt-row");
    for (const day of filtered().dates.reverse()) {
      const field = el("label",null,"rt-check"), input = el("input");
      input.type = "checkbox"; input.value = day.date;
      input.checked = !view.folded.has(day.date);
      field.append(input,day.date); list.append(field);
    }
    const mark = on => list.querySelectorAll("input").forEach(input=>{input.checked=on;});
    actions.append(button("全選",()=>mark(true)),button("全不選",()=>mark(false)),
      el("span","未勾選的日期會在時間軸收合。","rt-sub"));
    body.append(actions,list,button("套用日期",()=>{
      for (const input of list.querySelectorAll("input")) {
        if (input.checked) view.folded.delete(input.value);
        else view.folded.add(input.value);
      }
      source.close();
      render();
    },"rt-primary"));
  };
  $("#g-kinds").onchange = ({target}) => {
    if (target.value === "images") view.images = target.checked;
    else if (target.checked) view.hidden.delete(target.value);
    else view.hidden.add(target.value);
    render();
  };

  function check(label,...parts) {
    const input = el("input",null,"g-pick");
    input.type = "checkbox"; input.title = label;
    input.setAttribute("aria-label",label);
    input.pickGroup = parts;
    input.onchange = () => {picks.edit(input.pickGroup,input.checked); syncPicks();};
    return input;
  }
  function syncPicks() {
    for (const input of timeline.querySelectorAll(".g-pick")) picks.sync(input);
    const {count,hidden} = picks.summary();
    const text = $("#g-count");
    text.textContent = "已選 "+count+" 項"+(hidden ? " · 含隱藏 "+hidden : "");
    text.classList.toggle("g-has-hidden",!!hidden);
    $("#g-export").disabled = exporting || !count;
    $("#g-clear").disabled = !count;
  }
  $("#g-all").onclick = () => {picks.all(); syncPicks();};
  $("#g-clear").onclick = () => {picks.clear(); syncPicks();};
  $("#g-export").onclick = async () => {
    if (!picks || exporting) return;
    const snapshot = course, mrn = current, ticket = generation;
    const valid = () => course===snapshot && current===mrn && generation===ticket &&
      people.has(mrn) && document.documentElement.isConnected && (!embedded || window.frameElement?.isConnected);
    exporting = true; syncPicks(); error();
    try {await picks.prepare(asset,valid);}
    catch (e) {if (valid()) error(e.message);}
    finally {
      exporting = false;
      if (picks) syncPicks();
      if (pending && !loading && !source.open && current) load();
    }
  };
  function toggle(set,key) {
    if (!set.delete(key)) set.add(key);
  }
  function headerCheck(...args) {
    const label = el("label",null,"rt-column-pick");
    label.append(check(...args));
    return label;
  }
  function jumpToExam(date,col) {
    if (view.collapsed.delete(col)) render();
    const heads = all("#g-timeline [data-fold]");
    ClinicalTimeline.jumpTo(timeline,heads.findIndex(h=>h.dataset.fold===col));
    const cell = rowCache.get(date)?.node.querySelector('[data-column="'+col+'"]');
    const target = cell?.querySelector(".g-photo");
    if (!target) return;
    target.style.scrollMarginTop = timeline.querySelector(".rt-head-viewport").offsetHeight+6+"px";
    target.scrollIntoView({block:"start",inline:"nearest"});
    target.focus({preventScroll:true});
  }
  const restoreDates = $("#g-restore-dates");
  restoreDates.onclick = () => {
    view.folded.clear();
    render();
    timeline.querySelector(".rt-fold-date")?.focus({preventScroll:true});
  };
  $("#g-restore").onclick = () => {
    view.collapsed.clear();
    render();
    ClinicalTimeline.jumpTo(timeline,0);
  };
  function columnHead(col) {
    const small = view.collapsed.has(col), title = (small?"展開 ":"收合 ")+kinds[col]+" 欄";
    const label = button("",()=>{
      toggle(view.collapsed,col);
      render();
      timeline.querySelector('[data-fold="'+col+'"]')?.focus({preventScroll:true});
    },"rt-column-head");
    label.append(el("span",small && col==="pachometry" ? "Pach" : kinds[col],"rt-caption"));
    label.dataset.fold = col;
    label.title = title+(col==="oct" ? "　Microsonography" : "");
    label.setAttribute("aria-label",title);
    label.setAttribute("aria-expanded",String(!small));
    const cell = el("div",null,"rt-column");
    cell.append(label);
    if (!small) cell.append(headerCheck("選取展開日期的 "+kinds[col]+" 影像","col",col));
    return {key:col,caption:kinds[col],collapsed:small,head:cell};
  }
  function render() {
    $("#g-add").hidden = !course.can_edit;
    const manualCount = GlaucomaEvents.manual(course).length;
    $("#g-manual").hidden = !manualCount;
    $("#g-manual").textContent = "手動紀錄 "+manualCount;
    $("#g-history").disabled = !course.dates.some(day=>day.visits.length);
    $("#g-issues").textContent = course.issues.join(" ");
    const data = filtered(), chart = view.mode === "trend";
    const eventCount = course.dates.reduce((n,d)=>n+(d.events?.length || 0),0);
    $("#r-summary").textContent = course.dates.length ? course.dates.length + " 日 · " +
      course.dates.reduce((n,d) => n+d.reports.length,0)+" 份報告 · "+course.medications.length+" 筆處方"+(eventCount ? " · "+eventCount+" 筆處置" : "") : "";
    for (const tab of tabs) {
      const active = tab.dataset.view===view.mode;
      tab.setAttribute("aria-selected",String(active));
      tab.tabIndex = active ? 0 : -1;
    }
    for (const btn of all("#g-toolbar [data-eye]")) btn.setAttribute("aria-pressed",String(btn.dataset.eye===view.eye));
    const limited = $("#g-limited");
    if (chart && limited.parentElement.id==="g-controls") $("#g-filter").before(limited);
    if (!chart && limited.parentElement.id!=="g-controls") $("#g-controls").prepend(limited);
    limited.hidden = !view.start && !view.end;
    limited.querySelector("span").textContent = "已篩選 "+(view.start||"最早")+" 至 "+(view.end||"最新");
    $("#g-reset").setAttribute("aria-pressed",String(limited.hidden));
    const today = ClinicalUI.taipeiDay();
    $("#g-recent").setAttribute("aria-pressed",String(view.start===monthsBefore(18,today) && view.end===today));
    $("#g-sort").textContent = view.ascending ? "舊到新" : "新到舊";
    $("#g-kinds").hidden = timeline.hidden = chart;
    graph.hidden = !chart;
    $("#g-output").hidden = false;
    $("#g-controls").hidden = chart;
    // Report selections are also editable from a trend marker.
    // Don't reserve an empty fourth column for charts with no corneal thickness reports.
    const pachometry = course.dates.some(d=>d.reports.some(r=>r.kind==="pachometry"));
    $("#g-kinds [value=pachometry]").parentElement.hidden = !pachometry;
    const columns = Object.keys(kinds).filter(kind=>!view.hidden.has(kind) && (kind!=="pachometry" || pachometry));
    const expanded = columns.filter(col=>!view.collapsed.has(col));
    const dates = data.dates.filter(d => !view.images || d.reports.some(r => expanded.includes(r.kind)));
    picks = GlaucomaExport.selection(course,{dates,medications:data.medications},view);
    if (chart) {
      syncPicks();
      if (trend) trend.update(data);
      else trend = GlaucomaTrend.mount(graph,data,{report:openReport,metric:openCapture,soap:openSoap,event:openEvent,
        day:date=>switchMode("timeline",date)},view.trend);
      return;
    }
    const reports = dates.filter(day=>!view.folded.has(day.date)).flatMap(day=>day.reports)
      .filter(r=>expanded.includes(r.kind));
    ClinicalTimeline.reportExpansion($("#g-expand"),reports,view.expanded,render);
    $("#g-restore").disabled = expanded.length===columns.length;
    restoreDates.hidden = !view.folded.size;
    $("#g-scope").textContent = (view.images?"有報告 ":"")+dates.length+" 個日期";
    let scroll = timeline.querySelector(".rt-scroll");
    if (!scroll) {
      scroll = el("div",null,"rt-scroll");
      scroll.append(el("div",null,"rt-board"));
      timeline.append(scroll);
    }
    const key = columns.map(col=>view.collapsed.has(col) ? "-"+col : col).join("|");
    timeline.style.setProperty("--g-open",Math.max(1,expanded.length));
    timeline.style.setProperty("--g-folded",columns.length-expanded.length);
    const left = view.left ?? scroll.scrollLeft;
    delete view.left;
    ClinicalTimeline.layout(timeline,columns.map(columnHead),
      ()=>drawDays(scroll.firstElementChild,data,dates,columns,key),left);
    if (!dates.length) {
      const text = course.dates.length ? "此篩選範圍沒有可顯示的日期。" :
        online && ["running","queued"].includes(people.get(current)?.status) ? "正在取得眼科資料，完成後會自動顯示。" :
        "本機尚無可比較的眼科資料。";
      timeline.append(el("p",text,"rt-blank"));
    }
    syncPicks();
  }
  function drawDays(board,data,dates,columns,key) {
    const visible = new Set();
    let previous = null;
    for (const day of view.ascending ? dates : [...dates].reverse()) {
      const meds = GlaucomaTrend.issued(data.medications.filter(m => m.date === day.date));
      const folded = view.folded.has(day.date);
      const signature = JSON.stringify([day,meds,folded,key,view.eye,day.reports.map(r=>view.expanded.has(r.id))]);
      let cached = rowCache.get(day.date);
      if (cached?.signature !== signature) {
        // New measurements and prescriptions can arrive after the attachments.
        // Reuse unchanged tiles, including their loaded images and selected pages.
        const tiles = new Map();
        function picture(report) {
          const key = report.id;
          const stamp = JSON.stringify([report,view.expanded.has(report.id),view.eye]);
          const old = cached?.tiles.get(key);
          const entry = old?.stamp === stamp ? old : {stamp,node:tile(report)};
          tiles.set(key,entry);
          return entry.node;
        }
        const node = dayRow(day,meds,folded,columns,picture);
        cached?.node.replaceWith(node);
        cached = {signature,node,tiles}; rowCache.set(day.date,cached);
      }
      const before = previous ? previous.nextElementSibling : board.firstElementChild;
      if (before !== cached.node) board.insertBefore(cached.node,before);
      previous = cached.node;
      visible.add(day.date);
    }
    for (const [key,entry] of rowCache) if (!visible.has(key)) {entry.node.remove(); rowCache.delete(key);}
  }

  function dayRow(day,meds,folded,columns,picture) {
    const date = el("label",null,"rt-check");
    if (!folded) date.append(check("勾選 "+day.date+" 的全部顯示項目","day",day.date),day.date);
    const section = ClinicalTimeline.day(day.date,folded,()=>{
      toggle(view.folded,day.date);
      render();
      return rowCache.get(day.date)?.node;
    },date);
    section.classList.add("g-day");
    if (folded) return section;
    const links = el("div",null,"rt-shortcuts");
    for (const visit of day.visits) {
      const caption = day.visits.length>1 ? "SOAP "+visit.case_no : "當日 SOAP";
      const soap = button(caption,()=>openSoap(visit.id),"rt-link rt-soap");
      soap.title = visit.section+" · "+visit.case_no;
      links.append(soap);
      if (visit.status !== "ready") links.append(el("small","藥囑待核對","g-note"));
    }
    const available = new Set(day.reports.map(r=>r.kind));
    for (const col of columns) {
      if (!available.has(col)) continue;
      const link = button(kinds[col],()=>jumpToExam(day.date,col),"rt-link");
      link.title = (view.collapsed.has(col) ? "展開並跳至 " : "跳至 ")+day.date+" "+kinds[col];
      link.setAttribute("aria-label",link.title);
      link.classList.toggle("rt-closed",view.collapsed.has(col));
      links.append(link);
    }
    const rail = section.querySelector(".rt-rail");
    const values = el("div",null,"g-values");
    for (const eye of ["OD","OS","OU",""]) {
      const readings = day.measurements.filter(m => m.side === eye);
      if (!readings.length) continue;
      const group = el("div",null,"rt-acuity");
      group.dataset.eye = eye;
      const items = el("div",null,"rt-va");
      items.append(el("span",eye||"未分眼","rt-eye"));
      const pneumoLabel = readings.some(m => m.exam === "IOP") ? "IOP-pneumo" : "IOP";
      for (const [exam,label] of [["IOP-pneumo",pneumoLabel],["IOP","IOP"],["IOP-recheck","複測"],["Va","VA"],["VAcC","VAcC"]]) {
        const matches = readings.filter(m => m.exam === exam);
        if (!matches.length) continue;
        const line = el("label",null,"rt-check g-value");
        line.append(check("選取 "+day.date+" "+eye+" "+label,"reading",day.date,eye,exam),label+" ");
        line.append(el("b",matches.map(m => m.correction === "glasses" ?
          m.raw.replace(/\s+c\s+glasses$/i," 戴鏡") : m.raw).join(" / ")));
        line.title = matches.map(m=>[exam,m.raw,m.unit].filter(Boolean).join(" ")).join("\n");
        items.append(line);
      }
      group.append(items);
      values.append(group);
    }
    if (values.childElementCount) rail.append(values);
    if (links.childElementCount) rail.append(links);
    if (columns.some(col=>available.has(col) && !view.collapsed.has(col))) {
      columns.forEach((col,index)=>{
        const small = view.collapsed.has(col);
        const cell = el("div",null,"g-cell "+(small ? "rt-fold" : "rt-exam"));
        cell.style.gridColumn = String(index+2);
        cell.dataset.column = col;
        cell.setAttribute("aria-label",kinds[col]);
        if (small && available.has(col)) {
          const open = button(col==="pachometry" ? "Pach" : kinds[col],()=>jumpToExam(day.date,col),"rt-open-column");
          open.title = "展開 "+day.date+" "+kinds[col]+" 欄";
          cell.append(open);
        } else if (!small) {
          for (const report of day.reports.filter(r => r.kind===col)) cell.append(picture(report));
          if (!cell.childElementCount) {
            cell.classList.add("rt-absent");
            cell.append(el("span","—","rt-sub"));
          }
        }
        section.append(cell);
      });
    }
    function selectable(item,control) {
      const pair = el("div",null,"g-entry");
      pair.append(check("勾選 "+day.date+" "+GlaucomaEvents.title(item),"event",item.id),control);
      return pair;
    }
    if (day.events.length) {
      const events = el("div",null,"g-events g-strip");
      for (const event of day.events) {
        const item = button("",()=>openEvent(event),"g-procedure");
        item.append(el("small",GlaucomaEvents.origin(event)),el("strong",GlaucomaEvents.title(event)));
        item.setAttribute("aria-haspopup","dialog");
        events.append(selectable(event,item));
      }
      section.append(events);
    }
    if (meds.length) {
      const list = el("div",null,"g-meds g-strip");
      if (meds.some(m=>!m.manual)) list.append(check("選取 "+day.date+" 的 SOAP 藥物","meds",day.date));
      const sorted = meds.sort((a,b)=>Number(!!a.manual)-Number(!!b.manual) || GlaucomaTrend.compareDrugs(a,b));
      for (const med of sorted) {
        const item = button("",()=>med.manual ? openEvent(med) : openSoap(med.visit_id),"g-rx");
        if (!med.manual) item.append(el("span","開立"));
        item.append(el("strong",GlaucomaTrend.rxLabel(med)),GlaucomaTrend.badges(med));
        item.title = GlaucomaTrend.rxTitle(med,String,!med.manual);
        item.setAttribute("aria-haspopup","dialog");
        list.append(med.manual ? selectable(med,item) : item);
      }
      section.append(list);
    }
    return section;
  }

  function rnflTable(values,reading) {
    const table = el("table",null,"g-rnfl"), head = el("tr");
    const columns = ["OD","OS","OD−OS"].filter(eye=>values.some(m=>m.eye===eye));
    head.append(el("th","RNFL (µm)"));
    for (const eye of columns) head.append(el("th",eye));
    table.append(head);
    for (const name of GlaucomaTrend.rnflNames) {
      const items = values.filter(m=>m.name===name);
      if (!items.length) continue;
      const row = el("tr");
      row.append(el("th",GlaucomaTrend.rnflLabels[name]));
      for (const eye of columns) {
        const cell = el("td");
        for (const m of items) if (m.eye===eye) cell.append(reading(m,GlaucomaTrend.metricValue(m)));
        if (!cell.childElementCount) cell.textContent="—";
        row.append(cell);
      }
      table.append(row);
    }
    return table;
  }

  function tile(report) {
    const root = el("div",null,"rt-report g-tile");
    const files = report.images, title = [report.time,kinds[report.kind]].filter(Boolean).join(" ");
    const prefix = report.date+" "+title+" ";
    const full = view.expanded.has(report.id);
    function wholeReport() {
      const label = el("label",null,"rt-check g-report-pick");
      const input = check("選取 "+prefix+"整份報告","report",report.id);
      picks.sync(input);
      label.append(input,"整份");
      return label;
    }
    function expandButton() {
      const caption = full ? "收合本份" : "展開本份";
      const expand = button(caption,()=>{
        toggle(view.expanded,report.id);
        render();
        rowCache.get(report.date)?.tiles.get(report.id)?.node.querySelector(".rt-expand")?.focus({preventScroll:true});
      },"rt-expand g-expand-report");
      expand.setAttribute("aria-label",prefix+caption);
      expand.setAttribute("aria-expanded",String(full));
      return expand;
    }
    function photo(index,nav) {
      const file = files[index];
      const frame = el("div",null,"rt-photo"), pager = el("div",null,"rt-photo-actions g-pager");
      const main = button("",()=>openReport(report,file?.digest),"g-photo rt-view");
      const number = "第 "+(index+1)+" 張";
      main.title = report.name;
      main.setAttribute("aria-label","開啟 "+prefix+(file ? number : "報告"));
      if (!file) main.textContent = report.text ? "查看文字報告" : report.complete ? "未提供影像" : "報告尚未齊全";
      else {
        const img = el("img");
        img.loading = "lazy"; img.decoding = "async"; img.alt = report.name;
        img.onerror = () => {if (main.firstElementChild === img) main.textContent = "預覽無法讀取 · 查看報告";};
        img.src = asset(report,file,true);
        main.replaceChildren(img);
      }
      if (file) {
        const label = el("label",null,"rt-check g-image-pick");
        const input = check("選取 "+prefix+number,"file",report.id,file.digest);
        picks.sync(input);
        label.append(input,files.length===1 ? "勾選" : full ? number : "本張");
        pager.append(label);
      }
      if (nav) {
        const tools = el("div",null,"rt-photo-tools");
        tools.append(wholeReport(),expandButton());
        pager.append(nav,tools);
      }
      const status = [report.time,file?.mime==="application/pdf" && "PDF 首頁",!report.complete && "未齊"].filter(Boolean);
      if (status.length) pager.append(el("span",status.join(" · "),"rt-sub"));
      if (file && capture.eligible(report,file)) {
        const values = GlaucomaTrend.withDifferences(GlaucomaTrend.reportMetrics(report,file,view.eye));
        const tools = el("div",null,"rt-row rt-report-cst g-capture-values");
        function reading(m,short) {
          const text = GlaucomaTrend.metricText(m)+
            (file.capture.page_count>1 ? " · 第 "+m.page+" 頁" : "");
          const link = button(short || text,()=>openCapture(report,file,m.source || m),"rt-cst-reading");
          if (m.source) link.dataset.difference = "true";
          link.dataset.verified = String(!!m.verified);
          link.prepend(el("span",m.verified ? "✓" : "⚠"));
          link.title = text+" · "+(m.verified ? "已核對" : "待核對")+" · 開啟來源";
          link.setAttribute("aria-label",link.title);
          return link;
        }
        if (report.kind==="oct") {
          for (const page of new Set(values.map(m=>m.page))) {
            if (file.capture.page_count>1) tools.append(el("strong","第 "+page+" 頁"));
            tools.append(rnflTable(values.filter(m=>m.page===page),reading));
          }
        } else for (const m of values) tools.append(reading(m));
        if (!values.length && file.capture) {
          const review = button("核對數據",()=>openCapture(report,file),"rt-link");
          review.setAttribute("aria-label","核對 "+prefix+number+" 數據");
          tools.append(review);
        }
        if (tools.childElementCount) frame.append(tools);
      }
      frame.append(main,pager);
      return frame;
    }
    if (files.length < 2) root.append(photo(0));
    else if (full) {
      const controls = el("div",null,"rt-row rt-apart");
      controls.append(wholeReport(),el("span","共 "+files.length+" 張","rt-sub"),expandButton());
      const grid = el("div",null,"rt-grid g-sheets");
      files.forEach((file,index)=>grid.append(photo(index)));
      root.append(controls,grid);
    } else {
      const panel = el("div"), page = files.findIndex(file=>file.digest===view.pages.get(report.id));
      ClinicalImageViewer.pager(files,Math.max(0,page),prefix,(index,nav)=>{
        view.pages.set(report.id,files[index].digest);
        panel.replaceChildren(photo(index,nav));
      });
      root.append(panel);
    }
    return root;
  }

  function openSource(title,backdrop="dismiss") {
    ++modalTicket;
    gallery?.dispose(); gallery = null;
    body.replaceChildren();
    source.classList.remove("g-date-dialog","g-event-dialog");
    source.dataset.backdrop = backdrop;
    editor = null;
    $("#g-title").textContent = title;
    if (!source.open) source.showModal();
    body.scrollTop = 0;
    return modalTicket;
  }
  source.oncancel = event=>{
    if (editor?.locked()) event.preventDefault();
    else editor?.discard();
  };
  source.onclose = () => {
    if (source.open) return;
    editor = null;
    ++modalTicket;
    gallery?.dispose(); gallery = null;
    body.replaceChildren();
    if (pending && current && !loading) load();
  };
  $("#g-add").onclick = ()=>openEvent();
  $("#g-manual").onclick = ()=>{
    openSource("手動紀錄","keep");
    source.classList.add("g-event-dialog");
    GlaucomaEvents.list(body,course,openEvent);
    body.querySelector("button")?.focus();
  };
  function openEvent(item) {
    const editable = course.can_edit && (!item || item.manual);
    const ticket = openSource(!item ? "新增事件" : editable ? "編輯手動紀錄" : "事件來源","keep");
    source.classList.add("g-event-dialog");
    if (!editable) return GlaucomaEvents.details(body,item);
    const mrn = current, snapshot = course;
    const valid = ()=>source.open && ticket===modalTicket && mrn===current && people.has(mrn) &&
      snapshot===course && (!embedded || window.frameElement?.isConnected);
    editor = GlaucomaEvents.editor(body,{
      item,course,today:ClinicalUI.taipeiDay(),drafts:view.eventDrafts,
      close:()=>source.close(),
      async submit(change,version) {
        if (!valid()) throw new Error("病人或病程已切換，請重新核對。");
        let result;
        try {
          result = await api("save",{mrn,manual_version:version,change});
        } catch (error) {
          if (valid()) pending = true; // Re-read on close, never reissue a failed write.
          throw error;
        }
        if (!valid() || result.mrn!==mrn) return;
        course = result;
        capture.attach(course,view);
        source.close();
        render();
        const status = $("#g-saved");
        status.hidden = false;
        const message = change.type==="delete" ? "已刪除手動紀錄" : "已儲存 "+change.date+" 的手動紀錄";
        status.textContent = message;
        if (change.date && view.mode==="timeline" && !rowCache.has(change.date))
          status.textContent += "。目前篩選未顯示該日，可從「手動紀錄」查看。";
      }
    });
  }
  async function loadSoap(visit,ticket,target,rxPeriod = "") {
    const busy = ClinicalUI.loading("讀取病歷");
    target.append(busy);
    try {
      const record = await api("soap",{mrn:current,visit_id:visit.id,updated_at:visit.updated_at});
      if (!source.open || ticket !== modalTicket || record.mrn !== current || record.id !== visit.id) return;
      if (target === body) $("#g-title").textContent = record.date+" · "+record.section+" SOAP · "+record.case_no+
        (rxPeriod ? " · "+rxPeriod : "");
      target.replaceChildren(SOAPView.create(record));
    } catch (e) {
      if (ticket === modalTicket) {target.textContent = e.message; pending = true;}
    } finally {busy.dispose();}
  }
  function openSoap(id, rxPeriod = "") {
    const visit = course.dates.flatMap(d=>d.visits).find(v=>v.id===id);
    if (visit) loadSoap(visit,openSource("SOAP · "+visit.section+" "+visit.case_no),body,rxPeriod);
  }
  $("#g-history").onclick = () => {
    const ticket = openSource("歷次眼科 SOAP");
    const history = el("div",null,"rt-history");
    for (const day of [...course.dates].reverse()) {
      if (!day.visits.length) continue;
      const row = el("details",null,"rt-visit"), label = el("summary");
      const tags = el("span",null,"rt-visit-labels"), notes = el("div",null,"rt-visit-content");
      tags.append(el("span","SOAP "+day.visits.length+" 筆"));
      label.append(el("strong",day.date),tags);
      row.append(label,notes);
      row.ontoggle = async () => {
        if (!row.open || notes.hasChildNodes()) return;
        // Load the requested date only. Same-day visits retain separate identities.
        for (const visit of day.visits) {
          if (!source.open || ticket !== modalTicket) return;
          const note = el("div",null,"rt-visit-note"), content = el("div");
          note.append(el("h4",visit.section+" · "+visit.case_no),content);
          notes.append(note);
          await loadSoap(visit,ticket,content);
        }
      };
      history.append(row);
    }
    body.append(history);
  };

  async function pdfPreview(img,url,edit,signal) {
    // Draw one authorized page at a time. A PDF plugin would capture the
    // report's arrow keys and require different zoom controls.
    const pageURL = n => {
      const page = new URL(url,location.href);
      page.searchParams.set("page",n);
      return page.href;
    };
    const controls = el("span",null,"g-pdf-pages");
    edit.append(controls);
    img.src = pageURL(1);
    try {
      const response = await fetch(pageURL(0),{redirect:"error",cache:"no-store",signal});
      if (!response.ok) throw new Error();
      const {pages} = await response.json();
      if (signal.aborted || !img.isConnected) return;
      if (!Number.isSafeInteger(pages) || pages < 1) throw new Error();
      let page = 1;
      const label = el("span"), prev = button("上一頁",()=>show(page-1),"attachment-control");
      const next = button("下一頁",()=>show(page+1),"attachment-control");
      label.setAttribute("aria-live","polite");
      function show(n) {
        if (page !== n) {
          img.src = pageURL(n);
          img.parentElement.scrollTop = img.parentElement.scrollLeft = 0;
        }
        page = n;
        label.textContent = "PDF "+page+" / "+pages;
        prev.disabled = page===1;
        next.disabled = page===pages;
      }
      controls.append(label);
      if (pages > 1) controls.append(prev,next);
      show(1);
    } catch {
      if (!signal.aborted) controls.textContent = "無法取得頁數，請開啟 PDF 原檔";
    }
  }
  function openCapture(report,file,metric) {
    openSource("數據核對","keep");
    gallery = editor = capture.review(source,report,file,metric,asset);
    if (!gallery) source.close();
  }
  function openReport(report,initialDigest) {
    const title = report.date+" · "+report.name;
    openSource(title);
    const feedback = el("div",null,"g-note");
    feedback.setAttribute("role","status");
    if (!report.complete) feedback.textContent = "報告尚未齊全，請核對原始資料。";
    const text = el("pre",report.text,"g-text");
    if (!report.images.length) {
      if (!report.text && report.complete) feedback.textContent = "此報告沒有可檢視的附件或文字。";
      body.append(feedback,text);
      return;
    }
    const extra = [feedback];
    if (report.text) {
      const details = el("details");
      details.append(el("summary","文字報告"),text);
      extra.push(details);
    }
    const viewer = ClinicalImageViewer.create(source);
    let pdf;
    gallery = {dispose() {pdf?.abort(); viewer.dispose();}};
    const page = report.images.findIndex(file=>file.digest===initialDigest);
    viewer.pages(report.images,Math.max(0,page),title+" ",(file,index)=>{
      pdf?.abort();
      const url = asset(report,file), name = title+" 第 "+(index+1)+" 張";
      const img = el("img"), edit = el("div",null,"rt-image-edit");
      img.alt = name;
      img.decoding = "async";
      img.onerror = ()=>{img.alt = "無法預覽此附件，請開啟原檔。";};
      img.onload = ()=>{img.alt = name;};
      const link = el("a","新視窗開啟","attachment-control");
      link.href = url; link.target = "_blank"; link.rel = "noopener noreferrer";
      edit.append(ClinicalUI.comparisonChoice({
        account,mrn:current,glaucoma:{cohort,context:config.context},reportId:report.id,
        digest:file.digest,mime:file.mime,name:report.name,source:"醫囑報告",
        date:report.date,fileIndex:index+1,fileCount:report.images.length
      }),ClinicalUI.assetTools({url,asset:file,name,image:img}),link);
      if (capture.eligible(report,file))
        edit.append(button("核對數據",()=>openCapture(report,file),"attachment-control"));
      const pick = el("label",null,"rt-check");
      const input = check("勾選 "+name,"file",report.id,file.digest);
      picks.sync(input);
      pick.append(input,"納入報告");
      viewer.preview(img,edit,pick,...extra);
      if (file.mime === "application/pdf") {
        pdf = new AbortController();
        pdfPreview(img,url,edit,pdf.signal);
      } else img.src = url;
    });
  }
  $("#g-close").onclick = ()=>{
    if (editor?.locked()) return;
    editor?.discard();
    source.close();
  };

  const form = range.querySelector("form");
  const from = form.elements.start, to = form.elements.end;
  let months;
  function preset(count) {
    months = count;
    const today = ClinicalUI.taipeiDay();
    from.max = to.max = today;
    from.value = count ? monthsBefore(count,today) : "";
    to.value = count ? today : "";
    from.disabled = to.disabled = !count;
    $("#r-range-warning").hidden = !!count;
    $("#r-range-error").textContent = "";
    for (const btn of all("[data-months]")) btn.setAttribute("aria-pressed",String(+btn.dataset.months===count));
  }
  for (const btn of all("[data-months]")) btn.onclick = () => preset(+btn.dataset.months);
  form.oninput = () => {months = null; for (const btn of all("[data-months]")) btn.setAttribute("aria-pressed","false");};
  $("#r-refresh").onclick = () => {
    $("#r-range-person").textContent = [ClinicalUI.patientName(people.get(current)?.name),current].filter(Boolean).join(" · ");
    preset(18); range.showModal();
  };
  $("#r-range-close").onclick = $("#r-range-cancel").onclick = () => range.close();
  range.oncancel = event => {if (form.querySelector("fieldset").disabled) event.preventDefault();};
  form.onsubmit = async event => {
    event.preventDefault();
    if (months !== 0 && (!from.value || !to.value || from.value > to.value)) {
      $("#r-range-error").textContent = "請核對補抓日期。"; return;
    }
    const fields = form.querySelector("fieldset"), mrn = current;
    fields.disabled = true;
    try {
      await api("queue",{action:"refresh",mrn,start:from.value,end:to.value});
      if (mrn === current) {range.close(); error(); await poll();}
    } catch (e) {$("#r-range-error").textContent = e.message;}
    finally {fields.disabled = false;}
  };
  try {
    config = await request("/bootstrap");
    ClinicalUI.configurePatientNames(config.patient_name_profile);
    search.value = state.search || "";
    collapse(state.collapsed ?? compact.matches);
    await poll(true);
  } catch (e) {error(e.message);}
  finally {document.body.classList.remove("tool-starting");}
})();
