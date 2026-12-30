"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const query = new URLSearchParams(location.search);
  const account = query.get("account"), cohort = query.get("cohort");
  const embedded = window.parent !== window;
  const dialog = $("#download-dialog"), action = $("#batch-action"), download = $("#download");
  const selection = EyeOptions.mount($("#download-options"), {prefix:"zip", onChange:updateSelection});
  function updateSelection() {
    const contacts = $("#contacts");
    contacts.disabled = !selection.read().profile;
    if (contacts.disabled) contacts.checked = false;
    $("#confirm-download").disabled = !selection.valid();
  }
  const labels = {queued:"等候中", running:"抓取中", cancelling:"暫停中", paused:"已暫停",
    partial:"部分完成", failed:"未完成", error:"未完成", cancelled:"已停止", interrupted:"已中斷",
    completed:"已完成", ready:"已完成", forbidden:"無權限"};
  const parts = {profile:"基本資料", visits:"就診清單", soap:"門診 SOAP", numeric:"單次數值",
    numeric_history:"歷年數值", surgery:"手術清單", surgery_files:"手術 PDF", order_index:"醫囑清單",
    orders:"醫囑", report:"醫囑報告", order_files:"醫囑附件", patient:"病人資料",
    non_eye_numeric:"其他科門診單次數值", inpatient_visits:"住院就診清單",
    inpatient_scans:"住院／入院病歷 PDF", discharge_scans:"出院病歷／摘要 PDF", progress_scans:"病程紀錄 PDF",
    scans:"掃描病歷", scan_files:"掃描 PDF", approvals:"IVI 事審"};
  const reasons = {MISSING:"本機無完整紀錄", PARTIAL:"來源內容不完整", FILE_UNAVAILABLE:"檔案遺失或核對失敗",
    UNVERIFIED:"資料核對失敗", UNVERIFIED_PATIENT:"病人不符", UNVERIFIED_VISIT:"就診身分未確認",
    AMBIGUOUS_VISIT:"同次就診資料有衝突", INCOMPLETE_VISIT:"缺少就診日期或就診號",
    PDF_BINARY_INVALID:"PDF 格式異常", READ_FAILED:"讀取失敗", DEMOGRAPHICS_ID_MISMATCH:"身分核對不符",
    CLEARED:"本批資料曾經清除，請重新抓取或核對本機檔案"};
  const controller = new AbortController();
  let config, batch, task, taskId = query.get("task") || "";
  let timer, polling = false, busy = false, packing = false, sequence = 0, lastStatus = "";
  let visible = true, first = true;
  const active = () => ["running","queued","cancelling"].includes(task?.status);
  const writable = () => batch?.online && !batch.read_only;
  const live = () => !controller.signal.aborted && (!embedded ||
    (window.frameElement?.isConnected && frameElement.dataset.account === account &&
     frameElement.dataset.cohort === cohort && frameElement.contentDocument === document));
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
  function renderCounts() {
    const {counts, issues} = batch.stats;
    const body = $("#breakdown");
    const count = (key, unit) => (counts[key] ?? 0) + unit;
    const line = (title, text, note) => {
      const term = document.createElement("dt"), value = document.createElement("dd");
      term.textContent = title;
      value.textContent = text;
      if (note) {
        const detail = document.createElement("span");
        detail.textContent = note;
        value.append(detail);
      }
      body.append(term,value);
    };
    body.replaceChildren();
    body.hidden = !task;
    if (task) {
      const chosen = (key, title, text, note) => batch.options[key] ? line(title,text,note) : line(title,"未選取");
      chosen("profile","基本資料",count("profile"," 位"));
      chosen("soap","眼科門診 SOAP",count("soap"," 份"),"來源空白 " + count("empty_soap"," 次"));
      chosen("numeric","眼科門診單次數值",count("numeric"," 次"),count("numeric_tables"," 張表"));
      if (batch.options.non_eye_numeric) line(parts.non_eye_numeric,count("non_eye_numeric"," 次"),count("non_eye_numeric_tables"," 張表"));
      chosen("numeric_history","歷年數值",count("history_tables"," 張表"),"全科");
      chosen("scans","眼科掃描病歷",count("scan_files"," 份"),count("scans"," 筆紀錄"));
      if (batch.options.inpatient_visits) line(parts.inpatient_visits,count("inpatient_visits"," 次"));
      for (const key of ["inpatient_scans","discharge_scans","progress_scans"]) {
        if (batch.options[key]) line(parts[key],count(key," 份"),"限已分類上傳檔");
      }
      chosen("approvals","IVI 事審",count("approvals"," 件"),counts.approvals_skipped ? "非數字病歷號略過 " + count("approvals_skipped"," 位") : "");
      chosen("surgeries",task.all_surgeries ? "全科手術" : "眼科手術",count("surgeries"," 筆"),
        task.surgery_files === false ? "未選取 PDF" : "PDF " + count("surgery_files"," 份"));
      const other = batch.options.order_non_eye_text || batch.options.order_non_eye_files;
      const exams = other ? {...EyeOptions.exams,non_eye:"其他醫囑"} : EyeOptions.exams;
      const hasOrders = Object.keys(exams).some(key =>
        batch.options["order_"+key+"_text"] || batch.options["order_"+key+"_files"]);
      if (!hasOrders) line("眼科醫囑","未選取");
      else {
        line(other ? "醫囑合計" : "眼科醫囑合計",count("orders"," 筆"),"文字報告 " + count("reports"," 筆") +
          "・附件 " + count("order_files"," 份") + "・無連結 " + count("no_links"," 筆"));
        if (batch.order_breakdown) for (const [key,title] of Object.entries(exams)) {
          const text = batch.options["order_"+key+"_text"], files = batch.options["order_"+key+"_files"];
          if (!text && !files) line(title,"未選取");
          else line(title,count(key+"_orders"," 筆"),
            (text ? "文字報告 " + count(key+"_reports"," 筆") : "未選文字報告") + "・" +
            (files ? "附件 " + count(key+"_files"," 份") : "未選附件"));
        }
      }
    }
    $("#gaps").hidden = !issues.length;
    $("#gaps ul").replaceChildren(...issues.map(({part, code, count}) => {
      const item = document.createElement("li");
      item.textContent = (parts[part] || "紀錄") + " · " + (reasons[code] || code || "未取得") + "（" + count + " 項）";
      return item;
    }));
  }
  function renderBatch() {
    const bar = $("#batch progress"), {total, done} = batch.stats;
    bar.hidden = !task;
    bar.max = total || 1;
    bar.value = done;
    $("#batch-state").textContent = task ? (labels[task.status] || "等候中") + " · 已處理 " + done + " / " + total + " 位" :
      "本機資料 · " + total + " 位";
    $("#summary").hidden = !task;
    for (const key of ["ready","partial","error","forbidden"]) $("#" + key).textContent = batch.stats[key] + " 位";
    const message = task?.message?.replace(/^[A-Za-z0-9]+ · /, "");
    $("#batch-stage").textContent = batch.changed ? "清單已變更為 " + batch.roster_count +
      " 位。下載只包含原批次。更新清單會以眼科手術範圍抓取新一批。" :
      batch.cleared ? "部分本機資料已清除，下載時只會收錄仍可核對的資料。" :
      !writable() ? "目前只讀取本機資料，下載時會再次核對檔案。" :
      task?.status === "cancelling" ? "目前的讀取結束後就會暫停。" :
      active() ? (message || "依 SDK 限速抓取中") + "。切換頁面後會繼續執行。" :
      task?.status === "completed" ? "已存入本機，可以下載整批資料。" :
      message || "只會補查缺漏或需要更新的資料。";
    action.hidden = !writable();
    action.disabled = busy || packing || task?.status === "cancelling";
    action.textContent = active() ? "暫停" : batch.changed ? "更新清單" : batch.cleared ? "重新抓取" :
      task?.status === "paused" ? "繼續抓取" : !task ? "開始批次抓取" :
      task.status === "completed" ? "檢查新紀錄" : "重試缺漏";
    download.disabled = busy || packing || !total || active();
    download.textContent = packing ? "正在打包…" : "下載整批 ZIP";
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
      if (result.revision !== batch?.revision) {
        if (dialog.open) dialog.close("cancel");
        $("#download-status").textContent = "";
      }
      batch = result; task = batch.task;
      if (embedded) parent.ToolWorkspace?.rememberEyeBatch(account,cohort,task?.id || "");
      renderBatch(); renderCounts();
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
          kind:"eye_export", auto, roster_revision:batch.roster_revision, ...batch.options,
          all_surgeries:!batch.changed && !!task?.all_surgeries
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
  download.onclick = () => {
    // On phones the main navigation sits above the embedded tool. Bring the
    // frame into view before the browser centres the native dialog inside it.
    if (embedded && frameElement.getBoundingClientRect().bottom > parent.innerHeight)
      frameElement.scrollIntoView({block:"start",behavior:"instant"});
    const {total, ready} = batch.stats;
    $("#scope-info").textContent = "將打包整批 " + total + " 位" +
      (task && ready < total ? "，其中 " + (total - ready) + " 位尚未完成或有缺漏。" : "。");
    $("#contacts").checked = false;
    selection.reset(batch.options,true);
    updateSelection();
    dialog.returnValue = "";
    dialog.showModal();
    // Keep the patient count and scope visible even when the browser focuses Cancel.
    dialog.scrollTop = 0;
  };
  dialog.onclose = async () => {
    if (dialog.returnValue !== "download" || !live() || !visible || download.disabled) return;
    const {stats, revision} = batch, status = $("#download-status");
    packing = true; error(); renderBatch();
    status.textContent = "正在核對並打包 " + stats.total + " 位病人的本機資料…";
    try {
      const source = task ? {task_id:task.id} : {roster_revision:batch.roster_revision};
      const response = await request("/eye-export/download", {...source, contacts:$("#contacts").checked,
        categories:selection.read()},true);
      const blob = await response.blob();
      if (!live() || !visible || revision !== batch.revision) { status.textContent = ""; return; }
      const missing = Number(response.headers.get("X-VGHKS-Archive-Missing"));
      const filename = response.headers.get("Content-Disposition")?.match(/VGHKS-eye-\d{4}-\d{2}-\d{2}\.zip/)?.[0];
      ClinicalUI.saveBlob(blob, filename || "VGHKS-eye.zip", controller.signal);
      status.textContent = "已建立整批 " + stats.total + " 位病人的 ZIP。" +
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
    await poll();
  } catch (e) { if (live()) error(e.message); }
  finally { document.body.classList.remove("tool-starting"); }
})();
