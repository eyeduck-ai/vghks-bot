"use strict";
// Share the proven comparison and sheet editors inside the account workbench.
if (toolWorkspace) {
  document.body.classList.add("tool-embedded", "tool-starting");
  document.documentElement.dataset.density = "compact";
  window.addEventListener("message", event => {
    if(event.origin===location.origin&&event.source===parent&&event.data?.type==="bot:soap-updated")action(()=>loadSurgery());
    const data = event.data;
    if (event.origin !== location.origin || event.source !== parent || data?.account !== embeddedAccount ||
        !["bot:worklist-updated","bot:tool-focus"].includes(data.type) ||
        data.cohort !== new URLSearchParams(location.search).get("cohort")) return;
    const focus = data.type === "bot:tool-focus";
    loadAnalysis(data.cohort, focus ? data.mrn : "").then(() => {
      if (focus && currentCohort?.id === data.cohort && $("#analysisView").value === "cataract")
        return window.CataractUI.autoStart();
    }).catch(error => notify(error.message, true));
  });
}

async function initializeToolWorkspace() {
  const query = new URLSearchParams(location.search);
  const module = ["retina", "cataract", "surgery"].includes(query.get("module")) ? query.get("module") : "retina";
  const names = {retina:"IVI 分析", cataract:"白內障術前分析", surgery:"刀表更新"};
  document.body.dataset.analysisModule = module;
  document.title = names[module] + " · VGHKS-bot";
  $("#analysisTitle").textContent = names[module];
  $("#googleSettingsButton").hidden = $("#sheetHistoryButton").hidden = module !== "surgery";
  $(".analysis-run-controls").previousElementSibling.textContent = "檢查期間與資料更新";
  for (const input of $$("input[name=analysisModule]")) {
    input.checked = input.value === module;
    input.parentElement.lastChild.textContent = names[input.value];
  }
  for (const option of $("#analysisView").options) option.textContent = names[option.value];
  $("#analysisView").value = module;
  $("#analysisView").disabled = true;
  $("#analysisView").closest("label").hidden = true;
  $("#startAnalysis").textContent = "抓取並比較";
  if (module === "surgery") $("#startAnalysis").textContent = "補充院內手術資料";
  if (config.eye_offline && module === "surgery") {
    $("#googleSettingsButton").hidden = $("#sheetHistoryButton").hidden = $("#previewSheet").hidden = true;
    $(".analysis-run-controls").hidden = true;
    $(".analysis-hint").textContent = "離線檢閱只顯示本機 SOAP 解析的候選，不會連線或更新線上刀表。";
  }
  if (module === "cataract") {
    document.body.classList.add("cataract-embedded");
    $("#analysisStart").value = $("#analysisEnd").value = "";
    for (const id of ["analysisStart", "analysisEnd", "analysisRefresh"])
      $("#" + id).closest(id === "analysisRefresh" ? "fieldset" : "label").hidden = true;
    $("#startAnalysis").hidden = true;
    $(".analysis-hint").hidden = true;
    $(".analysis-run-controls").previousElementSibling.hidden = true;
    $(".analysis-run-controls").hidden = true;
  }
  $("#saveCohort").textContent = "儲存清單";
  for (const heading of $$(".analysis-step-heading")) heading.hidden = true;
  showPane("analysis");
  await action(async () => {
    try {
      await loadAnalysis(query.get("cohort"), query.get("focus") || "");
    } finally {
      document.body.classList.remove("tool-starting");
    }
    if (module === "cataract") await window.CataractUI.autoStart();
  });
}
