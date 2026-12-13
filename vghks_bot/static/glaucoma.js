"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const all = selector => [...document.querySelectorAll(selector)];
  const query = new URLSearchParams(location.search);
  const account = query.get("account"), cohort = query.get("cohort");
  const base = "/api/accounts/" + account;
  const rail = $("#r-patients"), rows = $("#r-rows"), search = $("#r-search");
  const source = $("#g-source"), body = $("#g-body"), range = $("#r-range");
  const compact = matchMedia("(max-width:1023px)");
  const timeline = $("#g-timeline"), graph = $("#g-trend"), filters = $("#g-filters");
  const kinds = {oct:"OCT", vf:"VF", color:"Color"};
  const labels = {running:"更新中", queued:"等候中", paused:"暫停", interrupted:"已中斷",
    partial:"部分完成", failed:"未完成", cancelled:"已停止", completed:"已完成", idle:""};
  const embedded = window.parent !== window;
  const state = embedded ? parent.ToolWorkspace?.glaucomaState(account, cohort) || {} : {};
  const checked = state.checked ??= new Set();
  const views = state.views ??= new Map();
  let config, queue, online = false, timer, loading = false, retry = false, commandSeq = 0;
  let people = new Map(), current = "", generation = 0, revision, course, view, trend, gallery;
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
  $("#r-patient").onclick = () => {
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
      const next = await api("status");
      if (seq !== commandSeq) return;
      people = new Map(next.members.map(row => [row.mrn,row]));
      online = next.online && !config.read_only;
      queue = next.queue;
      renderPeople();
      if (!people.has(current)) {
        select(people.has(preferred) ? preferred : people.keys().next().value || "");
        preferred = "";
      } else if (revision !== people.get(current).data_revision) {
        if (loading || source.open) pending = true;
        else load();
      }
      progress();
      if (start && online && people.size) {
        await command("start",current);
        return;
      }
      if (online && (queue.state !== "paused" && queue.pending.length ||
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
      source.close(); range.close(); error();
      trend?.destroy(); trend = course = null;
      rowCache.clear(); timeline.replaceChildren(); graph.replaceChildren();
      $("#g-issues").textContent = $("#r-summary").textContent = "";
      $("#g-latest").disabled = true; $("#r-patient").disabled = !mrn;
      $("#g-toolbar").hidden = filters.hidden = true;
      $("#g-filter").setAttribute("aria-expanded","false");
      const member = people.get(mrn), name = ClinicalUI.patientName(member?.name);
      $("#r-name").textContent = name; $("#r-mrn").textContent = mrn || "目前清單沒有病人";
      $("#g-age").replaceChildren(...(member?.age ? [ClinicalUI.ageBadge(member)] : []));
      FileCompare.context(account,mrn,name);
      for (const [key, {item}] of patientRows) item.setAttribute("aria-current",String(key === mrn));
      if (!mrn) return;
      if (!views.has(mrn)) views.set(mrn,{mode:"timeline",eye:"OU",start:"",end:"",ascending:false,
        hidden:new Set(),folded:new Set(),pages:new Map(),scroll:0,images:false,trend:{}});
      view = views.get(mrn);
      for (const input of all("#g-kinds input")) input.checked = input.value==="images" ? view.images : !view.hidden.has(input.value);
      filters.elements.start.value = view.start; filters.elements.end.value = view.end;
      progress(); load(true);
    }
    if (prioritize && online && mrn && queue.pending.includes(mrn)) command("prioritize",mrn);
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
      revision = token; course = result;
      $("#g-toolbar").hidden = false;
      $("#g-latest").disabled = !course.dates.some(day => day.visits.length);
      $("#g-issues").textContent = course.issues.join(" ");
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
      .map(d => ({...d,measurements:d.measurements.filter(m => matches(m.side)),
        reports:d.reports.filter(r => r.kind !== "vf" || !r.images.length || r.images.some(i => matches(i.eye)))}))
      .filter(d => d.measurements.length || d.reports.length || d.visits.length);
    const medications = course.medications.filter(m => matches(m.eye) &&
      (!start || (m.end || m.start) >= start) && (!end || m.start <= end));
    return {dates,medications,start,end,eye};
  }
  function switchMode(mode, date) {
    if (!course) return;
    view.mode = mode;
    if (date) {
      view.folded.delete(date);
      view.images = false;
      $("#g-kinds [value=images]").checked = false;
    }
    render();
    if (date) rowCache.get(date)?.node.scrollIntoView({block:"start"});
  }
  for (const control of all("[data-view]")) control.onclick = () => switchMode(control.dataset.view);
  for (const control of all("[data-eye]")) control.onclick = () => {view.eye = control.dataset.eye; render();};
  $("#g-sort").onclick = () => {view.ascending = !view.ascending; render();};
  $("#g-filter").onclick = () => {
    filters.hidden = !filters.hidden;
    $("#g-filter").setAttribute("aria-expanded",String(!filters.hidden));
  };
  filters.onsubmit = event => {
    event.preventDefault();
    const {start,end} = filters.elements;
    if (start.value && end.value && start.value > end.value) return error("顯示迄日須在起日當天或之後。");
    error(); view.start = start.value; view.end = end.value; render();
  };
  $("#g-reset").onclick = () => {
    filters.elements.start.value = filters.elements.end.value = view.start = view.end = "";
    error(); render();
  };
  $("#g-kinds").onchange = ({target}) => {
    if (target.value === "images") view.images = target.checked;
    else if (target.checked) view.hidden.delete(target.value);
    else view.hidden.add(target.value);
    render();
  };

  function render() {
    const data = filtered(), chart = view.mode === "trend";
    $("#r-summary").textContent = course.dates.length ? course.dates.length + " 日 · " +
      course.dates.reduce((n,d) => n+d.reports.length,0)+" 份報告 · "+course.medications.length+" 筆處方" : "";
    for (const btn of all("#g-toolbar [data-view]")) btn.setAttribute("aria-pressed",String(btn.dataset.view===view.mode));
    for (const btn of all("#g-toolbar [data-eye]")) btn.setAttribute("aria-pressed",String(btn.dataset.eye===view.eye));
    $("#g-scope").textContent = view.start || view.end ? (view.start||"最早")+" ～ "+(view.end||"最近") : "全部已存日期";
    $("#g-sort").textContent = view.ascending ? "舊到新 ↑" : "新到舊 ↓";
    $("#g-sort").hidden = $("#g-kinds").hidden = timeline.hidden = chart;
    graph.hidden = !chart;
    if (chart) {
      if (trend) trend.update(data);
      else trend = GlaucomaTrend.mount(graph,data,{report:openReport,soap:openSoap,day:date=>switchMode("timeline",date)},view.trend);
      return;
    }
    const columns = [];
    if (!view.hidden.has("oct")) columns.push("oct");
    if (!view.hidden.has("vf")) columns.push(...(view.eye === "OU" ? ["OD","OS"] : [view.eye]));
    if (!view.hidden.has("color")) columns.push("color");
    const dates = data.dates.filter(d => !view.images || d.reports.some(r => !view.hidden.has(r.kind)));
    if (!dates.length) {
      rowCache.clear();
      const text = course.dates.length ? "此篩選範圍沒有可顯示的日期。" :
        online && ["running","queued"].includes(people.get(current)?.status) ? "正在取得眼科資料，完成後會自動顯示。" :
        "本機尚無可比較的眼科資料。";
      timeline.replaceChildren(el("p",text,"g-empty"));
      return;
    }
    timeline.querySelector(".g-empty")?.remove();
    const key = columns.join("|");
    let head = timeline.querySelector(".g-columns");
    if (!head || head.dataset.layout !== key) {
      head?.remove();
      head = el("div",null,"g-columns g-grid");
      head.dataset.layout = key;
      head.append(el("span","日期與量測"));
      for (const col of columns) head.append(el("span",columnTitle(col)));
      timeline.prepend(head);
    }
    timeline.style.setProperty("--columns",String(Math.max(1,columns.length)));
    timeline.classList.toggle("g-no-columns",!columns.length);
    const visible = new Set();
    let previous = head;
    for (const day of view.ascending ? dates : [...dates].reverse()) {
      const meds = data.medications.filter(m => m.date===day.date ||
        (m.start<=day.date && m.end && day.date<=m.end));
      const folded = view.folded.has(day.date);
      const signature = JSON.stringify([day,meds,folded,key,view.eye]);
      let cached = rowCache.get(day.date);
      if (cached?.signature !== signature) {
        // New measurements and prescriptions can arrive after the attachments.
        // Reuse unchanged tiles, including their loaded images and selected pages.
        const tiles = new Map();
        function picture(report,files,col) {
          const key = report.id + col;
          const stamp = JSON.stringify(report);
          const old = cached?.tiles.get(key);
          const entry = old?.stamp === stamp ? old : {stamp,node:tile(report,files,col)};
          tiles.set(key,entry);
          return entry.node;
        }
        const node = dayRow(day,meds,folded,columns,picture);
        cached?.node.replaceWith(node);
        cached = {signature,node,tiles}; rowCache.set(day.date,cached);
      }
      if (previous.nextElementSibling !== cached.node) previous.after(cached.node);
      previous = cached.node;
      visible.add(day.date);
    }
    for (const [key,entry] of rowCache) if (!visible.has(key)) {entry.node.remove(); rowCache.delete(key);}
  }

  function columnTitle(col) {
    return col === "oct" ? "OCT · Microsonography" : col === "color" ? "Color" : "VF "+col;
  }
  function dayRow(day,meds,folded,columns,picture) {
    const section = el("article",null,"g-day"), grid = el("div",null,"g-grid");
    section.dataset.date = day.date;
    const info = el("div",null,"g-info");
    const toggle = button((folded ? "▸  " : "▾  ")+day.date, () => {
      if (folded) view.folded.delete(day.date); else view.folded.add(day.date);
      render(); rowCache.get(day.date).node.querySelector(".g-date").focus({preventScroll:true});
    },"g-date");
    toggle.setAttribute("aria-expanded",String(!folded)); info.append(toggle);
    if (folded) {section.append(info); return section;}
    for (const eye of ["OD","OS","OU",""]) {
      const readings = day.measurements.filter(m => m.side === eye);
      if (!readings.length) continue;
      const group = el("div",null,"g-readings");
      group.dataset.side = eye;
      group.append(el("strong",eye||"未分眼"));
      const items = el("div");
      const pneumoLabel = readings.some(m => m.exam === "IOP") ? "IOP-pneumo" : "IOP";
      for (const [exam,label] of [["IOP-pneumo",pneumoLabel],["IOP","IOP"],["IOP-recheck","複測"],["Va","VA"],["VAcC","VAcC"]]) {
        const matches = readings.filter(m => m.exam === exam);
        if (!matches.length) continue;
        const line = el("div",label+" ");
        line.append(el("b",matches.map(m=>m.raw).join(" / ")));
        line.title = matches.map(m=>[exam,m.raw,m.unit].filter(Boolean).join(" ")).join("\n");
        items.append(line);
      }
      group.append(items); info.append(group);
    }
    for (const visit of day.visits) {
      const soap = button("SOAP"+(day.visits.length>1 ? " "+visit.case_no : ""),()=>openSoap(visit.id),"g-soap");
      soap.title = visit.section+" · "+visit.case_no;
      info.append(soap);
      if (visit.status !== "ready") info.append(el("small","藥囑待核對","g-note"));
    }
    grid.append(info);
    const waiting = el("div",null,"g-waiting");
    const vfReports = view.hidden.has("vf") ? [] : day.reports.filter(r => r.kind === "vf");
    for (const report of vfReports) {
      const files = report.images.filter(i => !i.eye);
      if (files.length || !report.images.length) waiting.append(picture(report,files,"unknown"));
    }
    if (waiting.children.length) waiting.prepend(el("strong","VF · 待核對眼別"));
    const inline = waiting.children.length && !vfReports.some(report =>
      report.images.some(i => i.eye === "OU" || columns.includes(i.eye)));
    for (const col of columns) {
      const vf = col === "OD" || col === "OS";
      if (vf && inline) {
        if (!waiting.parentNode) {
          waiting.classList.add("g-inline-vf");
          waiting.classList.toggle("g-wide-vf",view.eye === "OU");
          grid.append(waiting);
        }
        continue;
      }
      const cell = el("div",null,"g-cell");
      cell.dataset.column = col;
      for (const report of day.reports.filter(r => r.kind === (vf ? "vf" : col))) {
        const files = vf ? report.images.filter(i => i.eye === col || i.eye === "OU") : report.images;
        if (vf && !files.length) continue;
        cell.append(picture(report,files,col));
      }
      if (!cell.children.length) {
        cell.classList.add("g-absent");
        cell.append(el("span","—"));
      } else cell.prepend(el("h3",columnTitle(col)));
      grid.append(cell);
    }
    section.append(grid);
    if (!inline && waiting.children.length) section.append(waiting);
    if (meds.length) {
      const list = el("div",null,"g-meds");
      for (const med of meds) {
        const issued = day.date === med.date;
        const short = [med.drug,med.eye||"眼別未明",med.frequency,med.chronic ? "慢箋" : ""].filter(Boolean).join(" · ");
        const item = button("",()=>openSoap(med.visit_id),"g-rx");
        item.append(el("span",issued?"開立":"處方期間"),el("strong",short),
          el("span",med.start+(med.end ? " ～ "+med.end : " · 期限未明")));
        item.title = med.name+" · 查看 "+med.date+" SOAP"; list.append(item);
      }
      section.append(list);
    }
    return section;
  }

  function tile(report,files,col) {
    const root = el("div",null,"g-tile"), pager = el("div",null,"g-pager");
    const key = report.id + col, title = [report.time,kinds[report.kind]].filter(Boolean).join(" ");
    const main = button("",()=>openReport(report,col,files[index]?.digest),"g-photo");
    const label = el("span");
    let index = Math.max(0,files.findIndex(file => file.digest === view.pages.get(key)));
    function paint() {
      const file = files[index];
      main.title = report.name;
      main.setAttribute("aria-label","開啟 "+report.date+" "+title+" "+(file?.eye || "")+" 報告");
      if (!file) main.textContent = report.text ? "查看文字報告" : report.complete ? "未提供影像" : "報告尚未齊全";
      else {
        const img = el("img");
        img.loading = "lazy"; img.decoding = "async"; img.alt = report.name;
        img.onerror = () => {if (main.firstElementChild === img) main.textContent = "預覽無法讀取 · 查看報告";};
        img.src = asset(report,file,true);
        main.replaceChildren(img);
      }
      label.textContent = [report.time,file?.mime==="application/pdf" && "PDF 首頁",
        file?.eye && file.eye+(file.manual ? " ✓" : " 候選"),file && (index+1)+" / "+files.length,
        !report.complete && "未齊"].filter(Boolean).join(" · ");
    }
    function turn(step) {
      index = (index + files.length + step) % files.length;
      view.pages.set(key,files[index].digest); paint();
    }
    if (files.length > 1) {
      const prev = button("‹",()=>turn(-1)), next = button("›",()=>turn(1));
      prev.setAttribute("aria-label","上一張"); next.setAttribute("aria-label","下一張");
      pager.append(prev,label,next);
    } else pager.append(label);
    paint(); root.append(main,pager);
    return root;
  }

  function openSource(title) {
    ++modalTicket;
    body.replaceChildren();
    $("#g-title").textContent = title;
    source.showModal();
    body.scrollTop = 0;
    return modalTicket;
  }
  source.onclose = () => {
    ++modalTicket;
    gallery?.dispose(); gallery = null;
    body.replaceChildren();
    if (pending && current && !loading) load();
  };
  async function openSoap(id) {
    const visit = course.dates.flatMap(d=>d.visits).find(v=>v.id===id);
    if (!visit) return;
    const ticket = openSource("SOAP · "+visit.section+" "+visit.case_no);
    const busy = ClinicalUI.loading("讀取病歷");
    body.append(busy);
    try {
      const record = await api("soap",{mrn:current,visit_id:id,updated_at:visit.updated_at});
      if (ticket !== modalTicket || record.mrn !== current || record.id !== id) return;
      $("#g-title").textContent = record.date+" · "+record.section+" SOAP · "+record.case_no;
      body.replaceChildren(SOAPView.create(record));
    } catch (e) {
      if (ticket === modalTicket) {body.textContent = e.message; pending = true;}
    } finally {busy.dispose();}
  }
  $("#g-latest").onclick = () => openSoap(course.dates.flatMap(d=>d.visits).at(-1).id);

  function openReport(report,eye,initialDigest) {
    const ticket = openSource(report.date+" · "+report.name);
    const feedback = el("div",null,"g-note");
    feedback.setAttribute("role","status");
    if (!report.complete) feedback.textContent = "報告尚未齊全，請核對原始資料。";
    body.append(feedback);
    if (report.images.length) {
      const controls = el("div",null,"g-vf-controls");
      const vf = report.kind === "vf";
      if (vf) body.append(controls);
      function showEye(file) {
        if (!vf) return;
        const description = file.manual ? "已核對 "+file.eye : file.auto ? "候選 "+file.auto : "眼別未明";
        controls.replaceChildren(el("strong","本張 VF · "+description));
        if (config.read_only) return;
        for (const [value,label] of [["OD","OD"],["OS","OS"],["OU","雙眼共圖"],["","恢復自動"]]) {
          const btn = button(label,async () => {
            if (source.dataset.saving === "yes") return;
            source.dataset.saving = "yes";
            controls.inert = true;
            try {
              const edit = await api("eye",{mrn:current,report_id:report.id,id:file.digest,revision:file.revision,eye:value});
              if (ticket !== modalTicket) return;
              file.manual = edit.eye; file.eye = edit.eye || file.auto; file.revision = edit.revision;
              if (controls.dataset.file === file.digest) showEye(file);
              feedback.textContent = "已保存眼別，關閉後更新時間軸。";
              pending = true;
            } catch (e) {
              if (ticket === modalTicket) {feedback.textContent = e.message; pending = true;}
            } finally {
              controls.inert = false;
              delete source.dataset.saving;
            }
          });
          btn.disabled = !value && !file.manual;
          btn.setAttribute("aria-pressed",String(!!value && value === file.manual));
          controls.append(btn);
        }
        controls.dataset.file = file.digest;
      }
      gallery = ReportGallery.create({identity:{mrn:current,account,glaucoma:{cohort,context:config.context}},urlFor:file=>asset(report,file),
        initialDigest:initialDigest || report.images.find(file=>file.eye===eye)?.digest,onSelect:showEye});
      body.append(gallery.element);
      gallery.update({order:report,assets:report.images});
    }
    if (report.text) {
      const text = el("pre",report.text,"g-text");
      if (report.images.length) {
        const details = el("details");
        details.append(el("summary","文字報告"),text); body.append(details);
      } else body.append(text);
    } else if (!report.images.length && report.complete) feedback.textContent = "此報告沒有可檢視的附件或文字。";
  }
  source.oncancel = event => {if (source.dataset.saving === "yes") event.preventDefault();};
  $("#g-close").onclick = () => {if (source.dataset.saving !== "yes") source.close();};

  const form = range.querySelector("form");
  const from = form.elements.start, to = form.elements.end;
  let months;
  function preset(count) {
    months = count;
    const date = new Date(config.today);
    const day = date.getUTCDate();
    date.setUTCDate(1); date.setUTCMonth(date.getUTCMonth()-count+1); date.setUTCDate(0);
    date.setUTCDate(Math.min(day,date.getUTCDate()));
    from.max = to.max = config.today;
    from.value = count ? date.toISOString().slice(0,10) : "";
    to.value = count ? config.today : "";
    from.disabled = to.disabled = !count;
    $("#r-range-warning").hidden = !!count;
    $("#r-range-error").textContent = "";
    for (const btn of all("[data-months]")) btn.setAttribute("aria-pressed",String(+btn.dataset.months===count));
  }
  for (const btn of all("[data-months]")) btn.onclick = () => preset(+btn.dataset.months);
  form.oninput = () => {months = null; for (const btn of all("[data-months]")) btn.setAttribute("aria-pressed","false");};
  $("#r-refresh").onclick = () => {
    $("#r-range-person").textContent = $("#r-name").textContent+" "+current;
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
