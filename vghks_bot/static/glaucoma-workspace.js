"use strict";
(async () => {
  const $ = selector => document.querySelector(selector);
  const frame = $("#moduleFrame"), summary = $("#toolRunSummary"), exit = $("#exit");
  const openers = [$("#openArchive"), $("#chooseZip")];
  const token = location.hash.slice(1);
  history.replaceState(null, "", location.pathname);
  WorkspaceSidebar($, () => "glaucoma", {compactOnNarrow:true});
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
    for (const control of [...openers, exit, $("#toolEditSetup")]) control.disabled = disabled;
    frame.inert = disabled;
  }
  function show(data) {
    const changed = current?.context !== data.context;
    current = data;
    $(".app-version").textContent = "離線版 " + data.version;
    $("#toolSelectedCount").textContent = data.count + " 位病人";
    summary.textContent = (data.demo ? "合成示範" : "本機 ZIP") + " · 唯讀" +
      (data.partial ? " · " + data.partial + " 位有缺漏或已略過" : "");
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
  $("#toolEditSetup").onclick = () => frame.contentDocument?.getElementById("r-patient")?.click();
  $('[data-tool="glaucoma"]').onclick = () => frame.focus();
  exit.onclick = async () => {
    if (busy) return;
    controls(true);
    try {await api("shutdown", {});}
    finally {close("已結束單機檢閱，可以關閉此分頁。");}
  };
  window.addEventListener("message",event => {
    if (event.origin !== location.origin || event.source !== frame.contentWindow || !current) return;
    if (event.data?.type === "bot:compare-open") FileCompare.open();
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
