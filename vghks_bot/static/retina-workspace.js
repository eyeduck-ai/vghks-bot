"use strict";

(() => {
  const $ = selector => document.querySelector(selector);
  const frame = $("#moduleFrame");
  const patient = $("#toolEditSetup");
  const archive = $("#openArchive");
  const exit = $("#exit");
  const control = id => frame.contentDocument.getElementById(id);
  let launch = /^#[A-Za-z0-9_-]{43}$/.test(location.hash) ? location.hash.slice(1) : "";
  history.replaceState(null, "", location.pathname);
  window.WorkspaceSidebar($, () => "retina", {compactOnNarrow: true});

  // Only the same-origin viewer opens a session. Keep the launch token out of
  // iframe URLs, attributes and storage. A reload uses LocalSession as usual.
  window.OfflineWorkspace = {
    takeLaunchToken() {
      const value = launch;
      launch = "";
      return value;
    },
    ready() {
      exit.disabled = false;
    },
    update(count, canSelect, canImport) {
      $("#toolSelectedCount").textContent = count ? count + " 位病人" : "尚未匯入病人";
      patient.disabled = !canSelect;
      archive.disabled = !canImport;
    },
    closed(message) {
      document.body.textContent = message;
    }
  };
  $('[data-tool="retina"]').onclick = () => {
    frame.scrollIntoView({block: "nearest"});
    frame.focus();
  };
  patient.onclick = () => control("r-patient")?.click();
  archive.onclick = () => control("r-import")?.click();
  exit.onclick = () => control("r-close")?.click();
  frame.src = "/tools?module=retina";
})();
