"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const query = new URLSearchParams(location.search);
  const account = query.get("account"), cohort = query.get("cohort");
  const embedded = window.parent !== window;
  const view = embedded ? parent.ToolWorkspace?.eyeExportState(account, cohort) || {} : {};
  const checked = view.checked ??= new Set();
  const rows = $("#r-rows"), rail = $("#r-patients"), search = $("#r-search");
  const dialog = $("#download-dialog"), action = $("#batch-action"), download = $("#download");
  const facts = ClinicalUI.patientFacts($("#r-facts"));
  const compact = matchMedia("(max-width:1023px)");
  const labels = {queued:"等候中", running:"抓取中", cancelling:"暫停中", paused:"已暫停",
    partial:"部分完成", failed:"未完成", error:"未完成", cancelled:"已停止", interrupted:"已中斷",
    completed:"已完成", ready:"已完成", forbidden:"無權限"};
  const parts = {profile:"基本資料", visits:"就診清單", soap:"門診 SOAP", numeric:"單次數值",
    numeric_history:"歷年數值", surgery:"手術清單", surgery_files:"手術 PDF", order_index:"醫囑清單",
    orders:"眼科醫囑", report:"醫囑報告", order_files:"醫囑附件", patient:"病人資料"};
  const reasons = {MISSING:"本機無完整紀錄", PARTIAL:"來源內容不完整", FILE_UNAVAILABLE:"檔案遺失或核對失敗",
    UNVERIFIED:"資料核對失敗", UNVERIFIED_PATIENT:"病人不符", UNVERIFIED_VISIT:"就診身分未確認",
    AMBIGUOUS_VISIT:"同次就診資料有衝突", INCOMPLETE_VISIT:"缺少就診日期或就診號",
    CLEARED:"本批資料曾經清除，請重新抓取或核對本機檔案"};
  const rowMap = new Map(), controller = new AbortController();
  let config, batch, task, people = new Map(), taskId = query.get("task") || "";
  let timer, polling = false, busy = false, packing = false, sequence = 0, lastStatus = "";
  let visible = true, first = true, preview = null, previewRequest = 0;
  const active = () => ["running","queued","cancelling"].includes(task?.status);
  const writable = () => batch?.online && !batch.read_only;
  const live = () => !controller.signal.aborted && (!embedded ||
    (window.frameElement?.isConnected && frameElement.dataset.account === account &&
     frameElement.dataset.cohort === cohort && frameElement.contentDocument === document));
  const el = (tag, text, cls) => {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  };
  function error(message = "") {
    $("#r-alert").hidden = !message;
    $("#r-alert").textContent = message;
  }
  async function request(path, body, binary = false) {
    const options = {headers:LocalSession.headers(), cache:"no-store", redirect:"error", signal:controller.signal};
    if (body) {
      Object.assign(options.headers, {"Content-Type":"application/json", "X-CSRF-Token":config.csrf,
        "X-Database-Context":config.context});
      options.method = "POST";
      options.body = JSON.stringify({...body, cohort_id:cohort});
    }
    const response = await fetch("/api/accounts/" + account + path, options);
    if (!response.ok) throw new Error((await response.json()).error || "讀取資料失敗。");
    return binary ? response : response.json();
  }
  function collapse(value) {
    view.collapsed = value;
    $("#r-layout").classList.toggle("patients-collapsed", value);
    rail.hidden = value;
    const toggle = $("#r-toggle");
    toggle.setAttribute("aria-expanded", String(!value));
    toggle.title = value ? "展開病人清單" : "收合病人清單";
    toggle.setAttribute("aria-label", toggle.title);
    if (!value) rows.scrollTop = view.railScroll || 0;
  }
  $("#r-toggle").onclick = () => collapse(!view.collapsed);
  compact.onchange = () => collapse(compact.matches);
  rows.onscroll = () => { if (!rail.hidden) view.railScroll = rows.scrollTop; };
  $("#r-name").onclick = () => {
    search.value = ""; filter(); collapse(false);
    rowMap.get(view.current)?.item.scrollIntoView({block:"nearest"});
  };
  function selection() {
    $("#r-selection-count").textContent = checked.size ? "已勾 " + checked.size + " 位" : "";
    $("#r-clear-selection").disabled = $("#r-handoff").disabled = !checked.size;
  }
  $("#r-clear-selection").onclick = () => {
    checked.clear();
    for (const {check} of rowMap.values()) check.checked = false;
    selection();
  };
  $("#r-handoff").onclick = () => {
    if (embedded && !config.read_only && checked.size)
      parent.postMessage({type:"bot:analysis-handoff", account, cohort, module:"eyeExport", mrns:[...checked]}, location.origin);
  };
  function filter() {
    view.search = search.value;
    const needle = search.value.trim().toLowerCase();
    let count = 0;
    for (const [mrn, {row, name}] of rowMap) {
      row.hidden = ![mrn, name].some(s => s.toLowerCase().includes(needle));
      if (!row.hidden) count++;
    }
    if (rows.lastElementChild) rows.lastElementChild.hidden = count > 0;
    $("#r-count").textContent = (needle ? count + "/" : "") + people.size + " 位";
  }
  search.oninput = filter;
  function renderRail() {
    $("#r-handoff").hidden = !embedded || config.read_only;
    if (rowMap.size !== people.size || [...people].some(([mrn,m]) => rowMap.get(mrn)?.rawName !== m.name)) {
      for (const mrn of checked) if (!people.has(mrn)) checked.delete(mrn);
      const fragment = document.createDocumentFragment();
      rowMap.clear();
      for (const [mrn, member] of people) {
        const name = ClinicalUI.patientName(member.name);
        const row = el("div", null, "patient-rail-row"), item = el("button", null, "patient-rail-item");
        const check = el("input"), label = el("label",null,"patient-rail-check"), badge = el("small");
        check.type = "checkbox"; check.checked = checked.has(mrn); check.dataset.handoffMrn = mrn;
        check.setAttribute("aria-label", "勾選 " + name + " " + mrn);
        check.onchange = () => { if (check.checked) checked.add(mrn); else checked.delete(mrn); selection(); };
        item.dataset.patientMrn = mrn; item.onclick = () => select(mrn);
        item.append(el("strong", name), el("span", mrn, "r-number"), badge);
        label.append(check); row.append(label, item); row.setAttribute("role", "listitem");
        rowMap.set(mrn, {row, name, rawName:member.name, item, check, badge}); fragment.append(row);
      }
      fragment.append(el("p","找不到符合的病人","patient-rail-empty"));
      rows.replaceChildren(fragment); filter(); selection(); rows.scrollTop = view.railScroll || 0;
    }
    for (const [mrn, {item, badge}] of rowMap) {
      const {status} = people.get(mrn);
      const text = labels[status] || (active() ? "等候中" : "未處理");
      if (badge.textContent !== text) badge.textContent = text;
      badge.dataset.state = ["forbidden","error"].includes(status) ? "failed" : status || "";
      item.setAttribute("aria-current", String(view.current === mrn));
    }
  }
  async function select(mrn) {
    view.current = mrn;
    renderRail(); renderPatient(); void localPreview();
    if (compact.matches) collapse(true);
    if (!active() || !writable() || people.get(mrn).status === "ready") return;
    try { await request("/eye-export/prioritize", {mrn, task_id:task.id}); }
    catch (e) { if (live() && view.current === mrn) error(e.message); }
  }
  async function localPreview() {
    const mrn = view.current, person = people.get(mrn), key = task?.id || "";
    const ticket = ++previewRequest;
    if (!person || batch.changed || (person.status && person.status !== "paused" &&
        !person.issues?.some(item => item.code === "CLEARED"))) return;
    try {
      const saved = await request("/eye-export/local", {mrn, task_id:key});
      if (!live() || ticket !== previewRequest || view.current !== mrn || saved.mrn !== mrn ||
          saved.task_id !== (task?.id || "") || person !== people.get(mrn)) return;
      preview = {person, saved};
      renderPatient();
    } catch (e) { if (live() && person === people.get(view.current)) error(e.message); }
  }
  function renderPatient() {
    const person = people.get(view.current);
    $("#patient").hidden = !person;
    if (!person) return;
    $("#r-name").disabled = false;
    $("#r-name").textContent = ClinicalUI.patientName(person.name);
    facts(person);
    const saved = preview?.person === person ? preview.saved : null;
    const result = saved || person;
    $("#patient-stage").textContent = saved ? "本機摘要" + (active() ? " · 等候更新" : " · 尚未核對附件內容") :
      person.stage || (active() ? "等候抓取" : "尚無本批結果");
    $("#patient-stage").classList.toggle("problem", !!result.issues?.length);
    $("#patient-time").textContent = person.checked_at ? "核對於 " +
      new Date(person.checked_at).toLocaleString("zh-TW", {hour12:false}) : "";
    const body = $("#breakdown"), counts = result.counts || {};
    const count = (key, unit) => counts[key] == null && result.status !== "ready" ? "—" : (counts[key] || 0) + unit;
    const line = (title, text, note) => {
      const value = el("dd",text);
      if (note) value.append(el("span",note));
      body.append(el("dt",title),value);
    };
    body.replaceChildren();
    line("基本資料", counts.profile ? "已核對" : "—");
    line("眼科門診", count("visits"," 次"), "SOAP " + count("soap"," 份") + "・來源空白 " + count("empty_soap"," 次"));
    line("單次數值", count("numeric"," 次"), count("numeric_tables"," 張表"));
    line("歷年數值", count("history_tables"," 張表"), "全科");
    line("眼科醫囑", count("orders"," 筆"), "明細或報告 " + count("reports"," 筆") + "・無連結 " + count("no_links"," 筆"));
    line("醫囑附件", task?.order_files === false ? "未選取" : count("order_files"," 份"));
    line(task?.all_surgeries ? "全科手術" : "眼科手術", count("surgeries"," 筆"),
      task?.surgery_files === false ? "未選取 PDF" : "PDF " + count("surgery_files"," 份"));
    const issues = result.issues || [], list = $("#gaps ul"), grouped = new Map();
    for (const {part, code} of issues) {
      const text = (parts[part] || "紀錄") + " · " + (reasons[code] || code || "未取得");
      grouped.set(text,(grouped.get(text) || 0) + 1);
    }
    $("#gaps").hidden = !issues.length;
    list.replaceChildren(...[...grouped].map(([text,n]) => el("li",text + (n > 1 ? "（" + n + " 項）" : ""))));
  }
  function renderBatch() {
    const bar = $("#batch progress"), total = task?.progress.total || people.size;
    const done = task?.progress.done || 0;
    const missing = [...people.values()].filter(p => ["error","partial","forbidden"].includes(p.status)).length;
    bar.hidden = !task; bar.max = total || 1; bar.value = done;
    $("#batch-state").textContent = task ? (labels[task.status] || "等候中") + " · 已處理 " + done + " / " + total + " 位" :
      "本機資料 · " + total + " 位";
    $("#batch-missing").textContent = missing ? missing + " 位有缺漏" : "";
    $("#batch-stage").textContent = !writable() ? "目前只讀取本機資料，下載時會再次核對檔案。" :
      batch.changed ? "清單已有新病人，請在本批結束後更新清單。" :
      batch.cleared ? "本批部分資料已清除，下載時僅收錄本機仍可核對的資料。" :
      active() ? (task.message || "依 SDK 限速抓取中") + "。點選病人可優先抓取，切頁後會繼續執行。" :
      task?.status === "completed" ? "已存入本機，下載時可選擇整批或勾選的病人。" :
      task?.message || "只會補查缺漏或需要更新的資料。";
    action.hidden = !writable();
    action.disabled = busy || packing || task?.status === "cancelling";
    action.textContent = active() ? "暫停" : batch.changed ? "更新清單" : batch.cleared ? "重新抓取" :
      task?.status === "paused" ? "繼續抓取" : !task ? "開始批次抓取" :
      task.status === "completed" ? "檢查新紀錄" : "重試缺漏";
    download.disabled = busy || packing || !people.size || batch.changed;
    download.textContent = packing ? "正在打包…" : "下載 ZIP";
  }
  function schedule() {
    clearTimeout(timer);
    if (!visible || !live() || document.hidden) return;
    if (active() || !embedded || !batch) timer = setTimeout(poll, active() ? 2200 : 8000);
  }
  async function poll() {
    if (!visible || !live() || busy || polling || !config) return;
    polling = true;
    const ticket = sequence;
    try {
      const result = await request("/eye-export/status", {task_id:taskId, revision:batch?.revision});
      if (!live() || ticket !== sequence || result.unchanged) return;
      if (dialog.open && result.revision !== batch?.revision &&
          (result.task?.id !== task?.id || result.changed)) dialog.close("cancel");
      const last = people.get(view.current), lastTask = task?.id;
      batch = result; task = batch.task;
      people = new Map(batch.members.map(member => [member.mrn,member]));
      if (!people.has(view.current)) view.current = batch.members[0]?.mrn;
      const now = people.get(view.current);
      if (last && lastTask === task?.id && last.status === now?.status && preview?.person === last &&
          last.checked_at === now?.checked_at) preview.person = now;
      else preview = null;
      renderRail(); renderBatch(); renderPatient();
      if (dialog.open) updateScope();
      if (!preview && (!writable() || task)) void localPreview();
      if (first) {
        first = false;
        if (!taskId && writable() && (!task || batch.changed && !active())) {
          polling = false;
          await command(true);
        }
      }
    } catch (e) { if (live() && ticket === sequence) error(e.message); }
    finally { if (ticket === sequence) { polling = false; schedule(); } }
  }
  async function command(auto = false) {
    if (busy || !writable() || !live()) return;
    busy = true; ++sequence; clearTimeout(timer); error(); renderBatch();
    try {
      if (active()) await request("/tasks/stop", {id:task.id});
      else {
        const resume = !batch.changed && !batch.cleared && task && task.status !== "completed";
        const result = await request("/tasks/start", resume ? {resume:task.id} : {
          kind:"eye_export", auto, focus_mrn:view.current, order_files:task?.order_files ?? true,
          surgery_files:task?.surgery_files ?? true, all_surgeries:!batch.changed && !!task?.all_surgeries
        });
        if (taskId) taskId = result.task_id;
      }
    } catch (e) { if (live()) error(e.message); }
    finally {
      busy = polling = false;
      if (live()) { renderBatch(); await poll(); }
    }
  }
  action.onclick = () => command();
  const scope = () => $('input[name="scope"]:checked').value === "selected" ?
    [...people.keys()].filter(mrn => checked.has(mrn)) : [...people.keys()];
  function updateScope() {
    const mrns = scope(), missing = mrns.filter(mrn => people.get(mrn).status !== "ready").length;
    $("#scope-info").textContent = "將打包 " + mrns.length + " 位" + (task?.all_surgeries ? "，含全科手術" : "") + (missing ?
      "，其中 " + missing + " 位尚未完成或有缺漏。" : "。");
    $("#confirm-download").disabled = !mrns.length;
  }
  download.onclick = () => {
    // On phones the main navigation sits above the embedded tool. Bring the
    // frame into view before the browser centres the native dialog inside it.
    if (embedded && frameElement.getBoundingClientRect().bottom > parent.innerHeight)
      frameElement.scrollIntoView({block:"start",behavior:"instant"});
    $("#scope-all").textContent = "整批 " + people.size + " 位";
    $("#scope-checked").textContent = "僅勾選的 " + checked.size + " 位";
    $('input[value="selected"]').disabled = !checked.size;
    $('input[value="selected"]').checked = !!checked.size;
    $('input[value="all"]').checked = !checked.size;
    $("#contacts").checked = false;
    dialog.returnValue = ""; updateScope(); dialog.showModal();
  };
  dialog.onchange = updateScope;
  dialog.onclose = async () => {
    if (dialog.returnValue !== "download" || !live() || !visible || packing) return;
    const mrns = scope(), key = task?.id, status = $("#download-status");
    packing = true; error(); renderBatch();
    status.textContent = "正在核對並打包 " + mrns.length + " 位病人的本機資料…";
    try {
      const response = await request("/eye-export/download", {mrns, task_id:key, contacts:$("#contacts").checked},true);
      const blob = await response.blob();
      if (!live() || !visible || key !== task?.id) { status.textContent = ""; return; }
      const missing = Number(response.headers.get("X-VGHKS-Archive-Missing"));
      const filename = response.headers.get("Content-Disposition")?.match(/VGHKS-eye-\d{4}-\d{2}-\d{2}\.zip/)?.[0];
      ClinicalUI.saveBlob(blob, filename || "VGHKS-eye.zip", controller.signal);
      status.textContent = "已建立 " + mrns.length + " 位病人的 ZIP。" +
        (missing ? missing + " 位有缺漏，請查看 manifest.json。" : "");
    } catch (e) { if (live()) { status.textContent = ""; error(e.message); } }
    finally { packing = false; if (live()) renderBatch(); }
  };
  window.addEventListener("message", event => {
    const {data, source, origin} = event;
    if (origin !== location.origin || source !== parent || data?.account !== account) return;
    if (data.type === "bot:worklist-updated" && data.cohort === cohort) void poll();
    if (data.type === "bot:workspace-visibility" && visible !== data.visible) {
      visible = data.visible;
      if (visible) void poll();
      else { clearTimeout(timer); if (dialog.open) dialog.close("cancel"); }
    }
    if (data.type === "bot:workspace-status" && visible) {
      const status = data.status;
      const signature = JSON.stringify([status.revisions?.task,status.revisions?.set,status.online]);
      if (lastStatus !== signature) { lastStatus = signature; void poll(); }
    }
  });
  document.addEventListener("visibilitychange", () => { if (!document.hidden) void poll(); });
  window.addEventListener("pagehide", () => { clearTimeout(timer); controller.abort(); }, {once:true});
  try {
    config = await request("/bootstrap");
    if (!live()) return;
    ClinicalUI.configurePatientNames(config.patient_name_profile);
    search.value = view.search || "";
    collapse(view.collapsed ?? compact.matches);
    await poll();
  } catch (e) { if (live()) error(e.message); }
  finally { document.body.classList.remove("tool-starting"); }
})();
