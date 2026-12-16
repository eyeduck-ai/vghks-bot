"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const frame = $("#moduleFrame"), summary = $("#toolRunSummary"), exit = $("#exit");
  const retina = $("#retinaFrame"), toggle = $("#switchAnalysis");
  const tools = {glaucoma:frame,retina};
  let active = "glaucoma";
  const openers = [$("#openArchive"), $("#chooseZip")];
  const token = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
  WorkspaceSidebar($, () => active, {compactOnNarrow:true});
  let current, busy = false, timer;

  async function api(path, values) {
    const headers = LocalSession.headers();
    const options = {headers, cache:"no-store", redirect:"error"};
    if (values) {
      Object.assign(headers, {"Content-Type":"application/json"});
      if (current) {
        headers["X-CSRF-Token"] = current.csrf;
        headers["X-Database-Context"] = current.context;
      }
      options.method = "POST";
      options.body = JSON.stringify(values);
    }
    const res = await fetch("/api/" + path, options);
    const data = await res.json();
    if (!res.ok) throw new Error(data.error || "無法讀取本機資料。");
    return data;
  }
  function controls(disabled) {
    busy = disabled;
    for (const control of [...openers, toggle, exit, $("#toolEditSetup")]) control.disabled = disabled;
    frame.inert = retina.inert = disabled;
  }
  function showTool(name) {
    if (!current || (name==="retina" && !current.retina_count)) return;
    active = name;
    const ivi = active === "retina";
    const title = tools[name].title;
    // Keep both documents and their independent patient, zoom, drafts and page
    // positions alive. Switch only the visible panel and the file-comparison UI.
    for (const [key,panel] of Object.entries(tools)) {
      const selected = key===active, nav = document.querySelector('[data-tool="'+key+'"]');
      panel.hidden = !selected;
      nav.classList.toggle("active",selected);
      if (selected) nav.setAttribute("aria-current","page"); else nav.removeAttribute("aria-current");
    }
    if (ivi && !retina.hasAttribute("src")) retina.src = "/tools?module=retina";
    FileCompare.visibility(ivi ? "retina" : "module");
    $("#toolWorkspaceLabel").textContent = title;
    document.title = title+" · VGHKS-bot 離線版";
    $("#toolSelectedCount").textContent = (ivi ? current.retina_count : current.count)+" 位病人";
    summary.textContent = ivi ? "原檔唯讀 · 核對變更僅保留到結束程式" :
      (current.demo ? "合成示範" : "本機 ZIP") +
      (current.retina_count ? " · 原檔唯讀，補登僅保留至結束程式" : " · 唯讀") +
      (current.partial ? " · " + current.partial + " 位有缺漏或已略過" : "");
    toggle.textContent = ivi ? "切換至青光眼分析" : "切換至 IVI 分析";
    toggle.setAttribute("aria-controls",ivi ? frame.id : retina.id);
  }
  // The parent has already established the local session for both modules.
  window.OfflineWorkspace = {
    takeLaunchToken:()=>"",
    ready() {},
    update() {},
    closed:message=>close(message)
  };
  function show(data) {
    const changed = current?.context !== data.context;
    current = data;
    $(".app-version").textContent = "離線版 " + data.version;
    $('[data-tool="retina"]').hidden = toggle.hidden = !data.retina_count;
    for (const control of openers) control.hidden = !!data.retina_count;
    showTool(active);
    if (!changed) return;
    FileCompare.context(data.account, "");
    UtilityDock.context(data.account);
    frame.dataset.account = data.account;
    frame.dataset.cohort = data.cohort;
    frame.src = "/tools?" + new URLSearchParams({module:"glaucoma", account:data.account, cohort:data.cohort});
  }
  function close(message) {
    clearInterval(timer);
    FileCompare.clear();
    document.body.textContent = message;
  }
  for (const control of openers) control.onclick = async () => {
    if (busy) return;
    controls(true);
    summary.textContent = "請在 Windows 選取 ZIP，開啟前會逐檔校驗…";
    try {show(await api("open", {}));}
    catch (e) {
      show(current);
      summary.textContent += " · " + e.message;
    } finally {controls(false);}
  };
  $("#toolEditSetup").onclick = () => tools[active].contentDocument?.getElementById("r-name")?.click();
  for (const key of Object.keys(tools)) {
    $('[data-tool="'+key+'"]').onclick = () => {
      if (busy) return;
      showTool(key);
      if (matchMedia("(max-width:780px)").matches && !$("#featureSidebar").hidden) $("#sidebarCollapse").click();
      tools[active].focus();
    };
  }
  toggle.onclick = () => showTool(active==="glaucoma" ? "retina" : "glaucoma");
  exit.onclick = async () => {
    if (busy) return;
    controls(true);
    try {await api("shutdown", {});}
    finally {close("已結束單機檢閱，可以關閉此分頁。");}
  };
  window.addEventListener("message",event => {
    if (event.origin !== location.origin || event.source !== frame.contentWindow || !current) return;
    if (event.data?.type === "bot:compare-open") {if (active === "glaucoma") FileCompare.open();}
    else FileCompare.receive(event,frame,current.account);
  });
  try {
    if (token) LocalSession.accept(await api("session", {token}));
    show(await api("bootstrap"));
    controls(false);
    timer = setInterval(async () => {
      if (busy) return;
      try {
        const data = await api("bootstrap");
        if (data.context !== current.context && !busy) show(data);
      } catch {close("本機檢閱已結束。請重新開啟檢閱器。");}
    }, 45000);
  } catch {close("無法建立本機工作階段。請用檢閱器開啟的網址進入。");}
})();
