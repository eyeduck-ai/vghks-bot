"use strict";
(async () => {
  const $ = s => document.querySelector(s);
  const query = new URLSearchParams(location.search);
  const account = query.get("account") || "", cohort = query.get("cohort") || "";
  const standalone = !/^[0-9a-f]{32}$/.test(account);
  const outer = standalone && window.parent !== window ? window.parent.OfflineWorkspace : null;
  const base = standalone ? "/api" : "/api/accounts/" + account;
  const picker = $("#r-name"), file = $("#r-zip"), access = $("#r-access");
  const showFacts = ClinicalUI.patientFacts($("#r-facts"));
  const layout = $("#r-layout"), rail = $("#r-patients"), toggle = $("#r-toggle");
  const rows = $("#r-rows"), search = $("#r-search");
  const handoff = $("#r-handoff"), clearSelection = $("#r-clear-selection");
  const handoffSelection = new Set();
  const queuePanel = $("#r-queue"), queueButton = $("#r-queue-action");
  const compact = matchMedia("(max-width:1023px)"), stacked = matchMedia("(max-width:780px)");
  let csrf = "", context = "", config, people, data, timeline, promptId, version = 0;
  let working = false, repairScheduled = false, uploading = false, stopped = false, timeout;
  let collapsed = compact.matches, local = false, busyMrn = "", railScroll = 0;
  let selected = new Set(), stored = new Set(), names = new Map(), eligible = new Set();
  let queue, manualRefresh, yielding = false, pendingStart = false, failedStart = false;
  let pendingReload = false, refreshing = false;
  let captureReady = false, captureKey = "", captureRevision = 0, capturing = false, capturePaused = false;
  let startingCapture = false;
  let statusRequest = Promise.resolve(), requestedFocus = query.get("focus");
  const canQueue = () => !standalone && !config.read_only && people.online && !!cohort && selected.size > 0;
  const handoffView = () => !standalone && window.parent !== window && !!cohort && !local && eligible.size > 0;
  layout.classList.toggle("r-standalone",standalone);

  function notify(message = "", problem = false) {
    const area = $("#r-alert");
    area.hidden = !message;
    area.textContent = message;
    area.classList.toggle("problem", problem);
  }
  const fail = e => notify(e.message || "作業未完成。", true);
  async function request(url, values) {
    const options = {headers:LocalSession.headers(),cache:"no-store",redirect:"error"};
    if (values !== undefined) {
      const zip = values instanceof File;
      Object.assign(options.headers, {"Content-Type":zip ? "application/zip" : "application/json",
        "X-CSRF-Token":csrf,"X-Database-Context":context});
      options.method = "POST";
      options.body = zip ? values : JSON.stringify(values);
    }
    const response = await fetch(url,options);
    const body = await response.json();
    if (!response.ok) throw new Error(body.error || "本機資料讀取失敗。");
    return body;
  }
  const api = (action, values = {}) => request(base+"/analysis/retina/"+action,
    values instanceof File ? values : {...values,cohort});

  function setCollapsed(next) {
    if (!rail.hidden) railScroll = rows.scrollTop;
    collapsed = next;
    const empty = !picker.value;
    layout.classList.toggle("has-patients", !empty);
    layout.classList.toggle("patients-collapsed", collapsed);
    rail.hidden = empty || collapsed;
    toggle.hidden = empty;
    toggle.title = collapsed ? "展開病人清單" : "收合病人清單";
    toggle.setAttribute("aria-label", toggle.title);
    toggle.setAttribute("aria-expanded", String(!collapsed));
    if (!rail.hidden) rows.scrollTop = railScroll;
  }
  toggle.onclick = () => setCollapsed(!collapsed);
  compact.onchange = () => setCollapsed(compact.matches);

  function markCurrent() {
    picker.textContent = picker.value ? names.get(picker.value) || "定位病人" : "尚無病人";
    showFacts({...people?.demographics?.[picker.value], mrn:picker.value});
    for (const item of rows.querySelectorAll("button")) {
      item.setAttribute("aria-current", String(item.dataset.patientMrn === picker.value));
    }
  }

  // Selection belongs to the transferred cohort, even while a search hides some rows.
  function updateHandoff() {
    const visible = handoffView(), count = $("#r-selection-count");
    $("#r-patient-actions").hidden = !visible;
    count.hidden = !visible || !handoffSelection.size;
    count.textContent = "已選 "+handoffSelection.size+" 位";
    count.title = "包含目前搜尋結果以外的勾選";
    handoff.disabled = !visible || config.read_only || !handoffSelection.size;
    clearSelection.disabled = !visible || !handoffSelection.size;
  }
  function handoffCheck(mrn,name) {
    const label = document.createElement("label"), input = document.createElement("input");
    label.className = "patient-rail-check";
    input.type = "checkbox";
    input.dataset.handoffMrn = mrn;
    input.setAttribute("aria-label","勾選 "+(name ? name+"（"+mrn+"）" : mrn));
    input.disabled = !!config.read_only;
    input.checked = handoffSelection.has(mrn);
    label.append(input);
    return label;
  }
  rows.onchange = event => {
    const input = event.target, mrn = input.dataset.handoffMrn;
    if (!handoffView() || config.read_only || !eligible.has(mrn)) return;
    if (input.checked) handoffSelection.add(mrn);
    else handoffSelection.delete(mrn);
    updateHandoff();
  };
  clearSelection.onclick = () => {
    handoffSelection.clear();
    for (const input of rows.querySelectorAll("input[data-handoff-mrn]")) input.checked = false;
    updateHandoff();
  };
  handoff.onclick = () => {
    if (!handoffView() || config.read_only || !handoffSelection.size) return;
    window.parent.postMessage({type:"bot:analysis-handoff",account,cohort,module:"retina",
      mrns:[...handoffSelection]},location.origin);
  };
  const stateLabels = {pending:"等候中",running:"更新中",paused:"已暫停",done:"已完成",
    partial:"部分完成",skipped:"已跳過",failed:"更新失敗"};
  function showStatus(button) {
    const mrn = button.dataset.patientMrn, label = button.querySelector("small");
    const item = queue?.items[mrn], stage = button.querySelector(".r-stage");
    const priority = queue?.priority === mrn && ["pending","running","paused"].includes(item?.state);
    const running = item?.state === "running";
    let detail = "", status = item?.state || "", caption = stateLabels[status];
    if (mrn === busyMrn) {
      status = "busy";
      caption = "更新中";
    } else if (!item) {
      caption = selected.has(mrn) ? (stored.has(mrn) ? "已儲存" : "尚無資料") : "";
    } else {
      if (priority) {
        status = "priority";
        caption = running ? "優先更新" : item.state === "paused" ? "優先待續" : "優先等候";
      } else if (status === "pending") {
        if (item.images || item.soap) caption = "等待續抓";
        else if (stored.has(mrn)) caption = "待更新";
      }
      if (running) detail = yielding ? "等候看診查詢完成" : item.message;
      if (item.state === "done" && item.message?.startsWith("最近就診"))
        detail = item.message.split(" · ")[0];
      if (running || item.state === "paused" || item.state === "pending") {
        const counts = [item.soap && "SOAP "+item.soap+" 筆",item.images && "影像 "+item.images+" 張"]
          .filter(Boolean).join(" · ");
        detail = [detail,counts].filter(Boolean).join("\n");
      }
    }
    if (label.dataset.state !== status) label.dataset.state = status;
    if (label.textContent !== caption) label.textContent = caption;
    if (stage.textContent !== detail) stage.textContent = detail;
    const title = [names.get(mrn),mrn,caption,detail || item?.message].filter(Boolean).join(" · ");
    if (button.title !== title) button.title = title;
  }
  function renderPatients() {
    const list = local ? stored : selected, selectable = handoffView();
    const focused = rows.contains(document.activeElement) ? document.activeElement.dataset : null;
    let restore;
    updateHandoff();
    $("#r-cohort").setAttribute("aria-pressed", String(!local));
    $("#r-local").setAttribute("aria-pressed", String(local));
    const wanted = search.value.trim().toLowerCase(), fragment = document.createDocumentFragment();
    let count = 0;
    for (const mrn of list) {
      const name = names.get(mrn);
      if (wanted && ![name,mrn].some(value => value?.toLowerCase().includes(wanted))) continue;
      const row = document.createElement("div");
      row.className = "patient-rail-row";
      row.setAttribute("role","listitem");
      if (selectable && eligible.has(mrn)) {
        const label = handoffCheck(mrn,name);
        row.append(label);
        if (focused?.handoffMrn === mrn) restore = label.firstElementChild;
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "patient-rail-item";
      button.dataset.patientMrn = mrn;
      if (focused?.patientMrn === mrn) restore = button;
      if (name) {
        const identity = document.createElement("strong");
        identity.textContent = name;
        button.append(identity);
      }
      const number = document.createElement("span");
      number.className = "r-number";
      number.textContent = mrn;
      const stage = document.createElement("span");
      stage.className = "r-stage";
      button.append(number,document.createElement("small"),stage);
      showStatus(button);
      row.append(button);
      fragment.append(row);
      count++;
    }
    if (!count) {
      const empty = document.createElement("p");
      empty.className = "patient-rail-empty";
      empty.textContent = "找不到符合的病人";
      fragment.append(empty);
    }
    $("#r-count").textContent = (wanted ? count+" / " : "") + list.size + " 位";
    rows.replaceChildren(fragment);
    markCurrent();
    restore?.focus({preventScroll:true});
  }
  function changeSource(next) {
    local = next;
    search.value = "";
    renderPatients();
    rows.scrollTop = railScroll = 0;
  }
  $("#r-cohort").onclick = () => changeSource(false);
  $("#r-local").onclick = () => changeSource(true);
  search.oninput = () => {renderPatients();rows.scrollTop=0;};
  search.onkeydown = event => {
    if (event.isComposing) return;
    if (event.key === "Enter" && rows.childElementCount === 1) rows.querySelector("button")?.click();
    if (event.key === "ArrowDown") {
      event.preventDefault();
      focusRow(rows.querySelector("button"));
    }
  };
  rows.onkeydown = event => {
    if (event.isComposing || event.altKey || event.metaKey || event.ctrlKey ||
        !["ArrowUp","ArrowDown"].includes(event.key)) return;
    event.preventDefault();
    const selector = event.target.matches("input") ? "input[data-handoff-mrn]" : "button[data-patient-mrn]";
    const step = event.key === "ArrowDown" ? "nextElementSibling" : "previousElementSibling";
    let row = event.target.closest(".patient-rail-row")?.[step];
    while (row) {
      const next = row.querySelector(selector);
      if (next && !next.disabled) return focusRow(next);
      row = row[step];
    }
  };
  function focusRow(item, focus = true) {
    const row = item?.closest(".patient-rail-row");
    if (!row || rail.hidden) return;
    if (row.offsetTop < rows.scrollTop || row.offsetTop + row.offsetHeight > rows.scrollTop + rows.clientHeight)
      rows.scrollTop = row.offsetTop - (rows.clientHeight-row.offsetHeight)/2;
    if (focus) item.focus({preventScroll:true});
  }
  picker.onclick = () => {
    if (picker.disabled) return;
    setCollapsed(false);
    changeSource(!selected.has(picker.value));
    if (stacked.matches) window.scrollTo(0,0);
    focusRow(rows.querySelector('[aria-current="true"]'));
  };
  rows.onclick = event => {
    const item = event.target.closest("button");
    if (!item || uploading) return;
    if (stacked.matches) {
      setCollapsed(true);
      toggle.focus({preventScroll:true});
    }
    const mrn = item.dataset.patientMrn;
    if (!local && canQueue() && selected.has(mrn)) {
      requestedFocus = mrn;
      command("select",mrn);
    }
    if (mrn === picker.value && data) return;
    picker.value = mrn;
    markCurrent();
    notify("");
    window.scrollTo(0,0);
    show().catch(fail);
  };
  function controls() {
    const allowImport = standalone && !config?.read_only && !uploading && !working;
    if (standalone) $("#r-open").disabled = $("#r-import").disabled = !allowImport;
    $("#r-today").hidden = $("#r-refresh").hidden = !canQueue() || !selected.has(picker.value);
    $("#r-refresh").disabled = (working && (!queue || !!busyMrn)) || uploading || !data;
    const current = queue?.items[picker.value];
    $("#r-today").disabled = $("#r-refresh").disabled || !current || queue.paused ||
      current.today_first || (current.mode === "today" && ["pending","running"].includes(current.state));
    picker.disabled = uploading || !picker.value;
    rail.inert = uploading;
    outer?.update(people?.stored.length || 0, !picker.disabled, allowImport);
  }
  function decorateAsset(item,mrn) {
    item.url=LocalSession.resourceURL(base + "/analysis/asset?" + new URLSearchParams({
      retina:"1",id:item.asset,mrn,...(config.retina_count ? {context} : {})}));
  }
  function decorate(view) {
    let images = 0, eyes = 0, values = 0;
    for (const record of [...view.records||[],view.soap])
      for (const item of record?.attachments||[]) decorateAsset(item,view.mrn);
    for (const day of view.dates) for (const report of day.reports) for (const item of report.images) {
      decorateAsset(item,view.mrn);
      images++;
      if (item.eye) eyes++;
      values += item.metrics.filter(metric=>metric.name==="CST").length;
    }
    $("#r-partial").hidden = !view.partial;
    $("#r-summary").textContent = view.visits || images ? [
      view.visits+" 次門診", "已分眼 "+eyes+"/"+images+" 張",
      ...(view.supports_cst===false ? [] : ["厚度資料 "+values+" 筆"])
    ].join("　") : view.partial ? "" : "尚無本機資料";
    data = view;
    controls();
    return view;
  }
  // Download and local analysis have independent progress. Never start from a stale patient response.
  const canCapture = () => !standalone && !config?.read_only && data?.supports_cst &&
    eligible.has(picker.value) && picker.value === data.mrn;
  const captureStop = $("#r-capture-stop");
  const capturePanel = $("#r-capture");
  function showElapsed(panel,state) {
    const prior = panel.querySelector(".clinical-loading-elapsed");
    if (prior && state && prior.startedAt === state.started_ms) return;
    prior?.dispose();
    prior?.remove();
    if (state) {
      const clock = ClinicalUI.elapsed({startedAt:state.started_ms});
      clock.startedAt = state.started_ms;
      panel.querySelector("progress").before(clock);
    }
  }
  function renderCapture(state) {
    const current = state && canCapture() && state.mrn === picker.value;
    capturing = !!(current && state.active);
    capturePanel.hidden = !capturing;
    showElapsed(capturePanel,capturing && state);
    if (capturing) {
      const progress = capturePanel.querySelector("progress");
      // count is the page being processed. Never show 100% before it completes.
      capturePanel.querySelector("span").textContent = state.total ?
        "擷取中 · 第 "+state.count+" / "+state.total+" 張" : "準備擷取…";
      if (state.total) {progress.max=state.total; progress.value=state.count-1;}
      else progress.removeAttribute("value");
    }
    if (!current || state.revision === captureRevision) return;
    captureRevision = state.revision;
    if (state.failed) notify("部分影像無法擷取，請核對原圖或檢查本機 OCR 模型。",true);
    reloadCurrent();
  }
  function captureSelection(manual = false) {
    if (!captureReady || !canCapture() || !manual && (capturePaused || queue?.paused || !data.capture_key)) return;
    const mrn = picker.value, key = mrn + "/" + data.capture_key;
    if (!manual && key === captureKey) return;
    captureKey = key;
    capturePaused = false;
    return schedule(async () => {
      if (!canCapture() || key !== captureKey || mrn !== picker.value || capturePaused) return;
      startingCapture = true;
      try {
        const state = await api("capture",{mrn,manual});
        if (key !== captureKey || mrn !== picker.value || capturePaused) return;
        captureRevision = state.revision;
        renderCapture(state);
      } finally {startingCapture = false;}
    });
  }
  function stopCapture() {
    captureKey = "";
    if (!capturing && !startingCapture) return;
    renderCapture(null);
    return schedule(() => api("capture_stop"));
  }
  captureStop.onclick = () => {
    capturePaused = true;
    stopCapture()?.then(reloadCurrent);
  };
  // Keep an open editor or date entry intact. Coalesce newer revisions during a slow local read.
  function deferReload() {
    if (!$("dialog[open]") && !$('#r-content input[type="date"]:focus')) return false;
    pendingReload = true;
    return true;
  }
  function reloadCurrent() {
    pendingReload = true;
    if (refreshing || deferReload()) return;
    pendingReload = false;
    refreshing = true;
    show(true).catch(fail).finally(() => {
      refreshing = false;
      if (pendingReload) reloadCurrent();
    });
  }
  function resumeReload() {
    if (pendingReload) queueMicrotask(() => { if (pendingReload) reloadCurrent(); });
  }
  document.addEventListener("close",resumeReload,true);
  document.addEventListener("focusout",resumeReload,true);
  async function show(keep = false) {
    if (keep && deferReload()) return;
    const ticket = ++version, mrn = picker.value;
    if (!keep) {
      stopCapture();
      capturePaused = false;
      pendingReload = false;
      timeline?.destroy();
      timeline = data = null;
      $("#r-partial").hidden = true;
      $("#r-summary").textContent = "";
    }
    controls();
    if (standalone) $("#r-blank").hidden = !!mrn;
    if (!mrn) return;
    let view;
    try { view = await api("read",{mrn,lazy_records:true}); }
    catch (e) { if (ticket === version) throw e; return; }
    if (ticket !== version || (keep && deferReload())) return;
    decorate(view);
    captureSelection();
    if (keep && timeline) return timeline.update(view);
    const bind = () => {
      if (mrn !== picker.value || mrn !== data?.mrn) throw new Error("病人已切換，請重新操作。");
    };
    timeline = RetinaTimeline.mount($("#r-content"),view,{
      records:async query=>{
        bind();
        const result=await api("records",{...query,mrn,version:data.version});
        bind();
        if (result.mrn!==mrn || result.version!==data.version)
          throw new Error("病程已更新，請關閉視窗後重新開啟。");
        for (const entry of result.records||[])
          for (const file of entry.attachments||[]) decorateAsset(file,mrn);
        for (const entry of result.history||[])
          for (const file of entry.report.images||[]) decorateAsset(file,mrn);
        return result;
      },
      reviews: canQueue() && selected.has(mrn) ? async polling => {
        bind();
        const result = await api(polling ? "reviews_status" : "reviews",{mrn});
        bind();
        if (result.mrn !== mrn) throw new Error("事審記錄的病人不符，請重新查詢。");
        return result;
      } : undefined,
      save: async change => {
        bind();
        ++version;
        const next = await api("save",{mrn,version:data.version,change,lazy_records:true});
        bind();
        return decorate(next);
      },
      analyze: config.read_only && !config.retina_count ? undefined : async () => {
        bind();
        if (canCapture()) return captureSelection(true);
        if (working || uploading) throw new Error("請先等候目前作業完成。");
        await start("analyze",{mrn});
      },
      exportReport: async (selection,summary) => {
        bind();
        await RetinaExport.prepare(data,selection,summary);
      }
    });
  }
  async function listing(preferred, completed = null) {
    people = await api("list");
    selected = new Set(people.cohort);
    eligible = new Set((people.handoff_mrns || []).filter(mrn => selected.has(mrn)));
    for (const mrn of handoffSelection) if (!eligible.has(mrn)) handoffSelection.delete(mrn);
    stored = new Set(people.stored);
    names = new Map(Object.entries(people.names || {}).map(([mrn,name]) => [mrn,ClinicalUI.patientName(name)]));
    // The user can switch patients while the local list is being refreshed.
    const prior = completed ? picker.value : preferred;
    picker.value = selected.has(prior) || stored.has(prior) ? prior : people.cohort[0] || people.stored[0] || "";
    const both = selected.size && people.stored.some(mrn => !selected.has(mrn));
    $("#r-source").hidden = !both;
    search.placeholder = names.size ? "姓名或病歷號" : "病歷號";
    if (!completed || !both) local = !selected.has(picker.value);
    if (!completed) search.value = "";
    renderPatients();
    setCollapsed(collapsed);
    if (!completed) focusRow(rows.querySelector('[aria-current="true"]'),false);
    // Updating patient A must not reset patient B's report, scroll position or edits.
    if (completed && completed.mrn !== prior && prior === picker.value) return;
    await show(!!completed && data?.mrn === picker.value);
  }
  function promptAccess(prompt, batch, otherCohort) {
    if (!prompt) {
      if (access.open) access.close();
      promptId = null;
      return;
    }
    if (promptId === prompt.id || (!access.open && $("dialog[open]"))) return;
    promptId = prompt.id;
    const select = access.querySelector("select");
    access.querySelector("p").textContent = (otherCohort ? "另一份清單的" : "")+
      "病歷號 "+prompt.mrn+"。請按實際用途選擇，沒有適用選項時請"+(batch ? "跳過此人。" : "取消。");
    select.replaceChildren(new Option("請選擇調閱原因",""),
      ...prompt.options.filter(o=>o.label).map(o=>new Option(o.label,o.code)));
    $("#r-accept").disabled = true;
    select.onchange = ()=>$("#r-accept").disabled = !select.value;
    access.oncancel = e=>e.preventDefault();
    $("#r-skip").textContent = batch ? "跳過此人" : "取消抓取";
    const submit = async code => {
      const id = promptId;
      try {
        if (code || batch) await api("access",{id,code});
        else await api("stop");
        if (id === promptId) access.close();
      }
      catch(e) {access.querySelector("p").textContent=e.message;}
    };
    $("#r-skip").onclick = () => submit("");
    $("#r-accept").onclick = () => submit(select.value);
    if (!access.open) access.showModal();
  }
  function renderQueue(next) {
    const previous = queue;
    queue = next?.delta && previous?.cohort===next.cohort ?
      {...next,items:{...previous.items,...next.items}} : next;
    queuePanel.hidden = !queue && !failedStart;
    if (queuePanel.hidden) return;
    const bar = queuePanel.querySelector("progress");
    const action = failedStart ? "重試" : queue.paused ? "繼續" : queue.done < queue.total ? "暫停" : "";
    const label = failedStart ? "未啟動下載" :
      (queue.paused ? "已暫停" : queue.done < queue.total ? "下載" : "已處理") + " " + queue.done+" / "+queue.total;
    const summary = queuePanel.querySelector("span");
    if (summary.textContent !== label) summary.textContent = label;
    queuePanel.title = queue?.reason || "本次清單 · 預設近 18 個月及歷史 IVI 文字";
    queueButton.hidden = !action;
    queueButton.disabled = uploading || !!busyMrn;
    queueButton.textContent = action;
    bar.hidden = !queue;
    if (!queue) return;
    bar.max = queue.total;
    bar.value = queue.done;
    let added = false;
    for (const [mrn,item] of Object.entries(next.items)) {
      if (!item.revision || item.revision === previous?.items[mrn]?.revision) continue;
      if (!stored.has(mrn)) {
        stored.add(mrn);
        people.stored.push(mrn);
        added = true;
      }
      if (mrn === picker.value) reloadCurrent();
    }
    if (local && added) renderPatients();
  }
  async function applyStatus(state) {
    if (stopped) return;
    const batch = state.kind === "queue", completed = working && !state.active && !batch;
    working = state.active;
    repairScheduled = !!state.repair_scheduled;
    busyMrn = working && !batch ? state.mrn : "";
    yielding = state.yielding;
    const paused = queue?.paused;
    renderQueue(canQueue() && state.queue?.cohort === cohort ? state.queue : null);
    if (queue?.paused) captureKey = "";
    if (paused && queue && !queue.paused) captureSelection();
    renderCapture(state.capture);
    // A manual range update can publish independently while the cohort remains paused.
    const previous = manualRefresh;
    manualRefresh = working && state.kind === "refresh" ? state : null;
    if (manualRefresh && state.revision && state.mrn === picker.value &&
        (state.mrn !== previous?.mrn || state.revision !== previous.revision)) reloadCurrent();
    for (const button of rows.querySelectorAll("button")) showStatus(button);
    const progress = $("#r-progress");
    const otherCohort = batch && state.cohort && state.cohort !== cohort;
    progress.hidden = !working || (batch && (!queue || otherCohort));
    showElapsed(progress,working && state.kind==="analyze" && state);
    progress.classList.toggle("r-batch",batch);
    promptAccess(canQueue() ? state.prompt : null, batch, otherCohort);
    if (working) {
      const suffix = state.total ? state.count+" / "+state.total :
        state.requests != null ? "院內請求 "+state.requests+"　快取 "+state.cached : "";
      const message = state.yielding ? "等候看診查詢完成" : state.message;
      progress.querySelector("span").textContent = [state.mrn,message,suffix].filter(Boolean).join("　");
      $("#r-cancel").textContent = batch ? "暫停下載" : "停止作業";
      const bar = progress.querySelector("progress");
      if (batch && queue) {bar.max=queue.total;bar.value=queue.done;}
      else if (state.total) {bar.max=state.total;bar.value=state.kind==="analyze" ? state.count-1 : state.count;}
      else bar.removeAttribute("value");
    } else if (completed) {
      notify([state.mrn,state.message].filter(Boolean).join("　"),/未能|無法/.test(state.message));
      await listing(null,state);
    }
    controls();
  }
  // Serialize commands and status snapshots, but never block a local patient read on a poll.
  function schedule(task) {
    statusRequest = statusRequest.then(async () => {
      clearTimeout(timeout);
      if (stopped) return;
      try { await task(); }
      catch(e) { fail(e); }
      finally {
        if (!stopped && (working || capturing || standalone || pendingStart || repairScheduled))
          timeout = setTimeout(poll, working || capturing ? 750 : repairScheduled ? 10000 : 30000);
      }
    });
    return statusRequest;
  }
  function poll() {
    return schedule(async () => {
      if (!pendingStart) return applyStatus(await api("status",{cursor:queue?.cursor||""}));
      try {
        const state = await api("status");
        if (state.active && state.kind !== "queue") return applyStatus(state);
        if (busyMrn) await applyStatus(state);
        pendingStart = false;
        if (!canQueue()) return;
        // The server reuses a paused or completed cohort on re-entry.
        const mrn = selected.has(requestedFocus) ? requestedFocus : undefined;
        const started = await api("queue",{command:"start",mrn});
        failedStart = false;
        await applyStatus(started);
      } catch(e) {
        pendingStart = false;
        failedStart = true;
        renderQueue(null);
        throw e;
      }
    });
  }
  function command(action, mrn) {
    return schedule(async () => {
      if (!queue || !canQueue()) return;
      if (mrn && mrn !== picker.value) return;
      // The server decides when to recheck the most recent visit.
      if (action === "select" && (mrn === queue.priority ||
          !["pending","running","paused","done","partial"].includes(queue.items[mrn]?.state))) return;
      await applyStatus(await api("queue",{command:action,mrn}));
    });
  }
  queueButton.onclick = () => {
    if (failedStart) {
      pendingStart = true;
      notify("");
      poll();
    } else command(queue.paused ? "resume" : "pause");
  };
  async function start(action,params) {
    notify("");
    await api(action, params);
    working = true;
    controls();
    await poll();
  }

  async function importZip() {
    const zip = file.files[0];
    if (!zip) return;
    file.value="";
    if (people.stored.length && !confirm("同病歷號會改用這次 ZIP 的資料，已儲存的核對紀錄會保留。確定匯入？")) return;
    try {
      uploading = true; controls(); notify("正在本機核對 ZIP、各病人與附件…");
      const {loaded} = await api("import",zip);
      await listing(loaded[0]);
      notify("已匯入 "+loaded.length+" 位病人。選取病人後按「數據擷取」，即可在本機辨識該病人的影像。");
    } catch(e) {fail(e);}
    finally {uploading=false;controls();}
  }
  if (standalone) {
    $("#r-import").hidden = false;
    $("#r-import").onclick = $("#r-open").onclick = ()=>file.click();
    file.onchange = importZip;
  } else {
    $("#r-import").remove();
    file.remove();
    $("#r-blank").remove();
  }
  $("#r-today").onclick = () => {
    notify("");
    $("#r-today").disabled = true;
    command("today",picker.value).finally(controls);
  };
  $("#r-refresh").onclick = () => {
    const dialog = $("#r-range"), fields = dialog.querySelector("fieldset");
    const from = $("#r-range-start"), to = $("#r-range-end"), submit = $("#r-range-submit");
    const mrn = picker.value, view = timeline;
    $("#r-range-person").textContent = [names.get(mrn), mrn].filter(Boolean).join(" · ");
    const presets = [...dialog.querySelectorAll("[data-months]")].map(button => {
      const months = Number(button.dataset.months);
      const period = months ? RetinaTimeline.recent(months) : {start:"",end:""};
      button.onclick = () => choose(period);
      return {button,period};
    });
    from.max = to.max = RetinaTimeline.recent().end;
    // Empty date fields must never turn an unfinished edit into a full-history download.
    let allHistory = false;
    function validate() {
      let message = "";
      if (!allHistory) {
        if (!from.value || !to.value) message = "請填寫起始日與結束日。";
        else if (!from.validity.valid || !to.validity.valid) message = "請選擇今天或更早的日期。";
        else if (from.value > to.value) message = "起始日不能晚於結束日。";
      }
      for (const {button,period} of presets) {
        const active = period.start ? period.start === from.value && period.end === to.value : allHistory;
        button.setAttribute("aria-pressed", String(active));
      }
      $("#r-range-warning").hidden = !allHistory;
      $("#r-range-error").textContent = message;
      submit.disabled = !!message;
      return !message;
    }
    function choose(period) {
      from.value = period.start;
      to.value = period.end;
      allHistory = !period.start && !period.end;
      validate();
    }
    from.oninput = to.oninput = () => { allHistory = false; validate(); };
    $("#r-range-close").onclick = $("#r-range-cancel").onclick = () => dialog.close();
    dialog.oncancel = event => { if (fields.disabled) event.preventDefault(); };
    dialog.querySelector("form").onsubmit = async event => {
      event.preventDefault();
      if (fields.disabled || !validate()) return;
      const period = {start:from.value,end:to.value};
      try {
        if (mrn !== picker.value || view !== timeline) throw new Error("病人已切換，請重新選擇區間。");
        fields.disabled = true;
        await start("refresh",{mrn,...period});
        dialog.close();
        if (mrn === picker.value && view === timeline) view.setRange(period.start,period.end);
      } catch (e) {
        $("#r-range-error").textContent = e.message || "無法補抓資料，請稍後再試。";
      } finally { fields.disabled = false; }
    };
    // Seeing all saved dates must not implicitly request a full-history download.
    const displayed = view.getRange();
    choose(displayed.start && displayed.end ? displayed : RetinaTimeline.recent());
    dialog.showModal();
  };
  $("#r-cancel").onclick = ()=>busyMrn ? api("stop").catch(fail) : command("pause");
  $("#r-close").onclick = async () => {
    try {
      await request("/api/shutdown",{});
      stopped=true;clearTimeout(timeout);
      const message = "IVI 分析已結束。可以關閉此分頁。";
      if (outer) outer.closed(message);
      else document.body.textContent = message;
    } catch(e) {fail(e);}
  };
  try {
    const token = outer ? outer.takeLaunchToken() : location.hash.slice(1);
    if (standalone && token) {
      if (!outer) history.replaceState(null,"",location.pathname);
      LocalSession.accept(await request("/api/session",{token}));
    }
    config = await request(base+"/bootstrap");
    ClinicalUI.configurePatientNames(config.patient_name_profile);
    csrf = config.csrf; context = config.context || "";
    $("#r-close").hidden = !standalone || !!outer;
    if (standalone && config.retina_count) $("#r-import").hidden = true;
    outer?.ready();
    await listing(requestedFocus);
    document.body.classList.remove("tool-starting");
    pendingStart = !!canQueue();
    await poll();
    captureReady = true;
    captureSelection();
  } catch(e) { fail(e); }
})();
