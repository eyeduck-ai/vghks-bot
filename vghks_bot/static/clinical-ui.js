"use strict";
window.ClinicalUI = (() => {
  function renderVersion(target, {version, biometry_variant:variant, biometry_variant_label:label}) {
    target.replaceChildren(`v${version}`);
    if (label) target.title = label;
    if (variant === "full" || variant === "basic") {
      const badge = document.createElement("span");
      badge.className = "app-version-tag";
      badge.textContent = variant === "full" ? "OCR" : "基本版";
      target.append(badge);
    }
  }
  function zoomInput(className, label, applyScale) {
    const input = document.createElement("input");
    input.type = "text";input.inputMode = "decimal";input.enterKeyHint = "done";
    input.className = `clinical-zoom-input ${className}`;
    input.setAttribute("aria-label", label);
    input.autocomplete = "off";input.spellcheck = false;input.placeholder = "…";
    let scale = null, editing = false;
    const show = () => {input.value = scale === null ? "" : `${Number((scale * 100).toFixed(scale < .01 ? 6 : 2))}%`;};
    input.showScale = next => {scale = next;if (!editing) show();};
    function commit() {
      if (!editing) return;
      editing = false;
      const value = input.value.normalize("NFKC").trim();
      const percent = /^(?:\d+(?:\.\d*)?|\.\d+)\s*%?$/.test(value) ? parseFloat(value) : NaN;
      if (Number.isFinite(percent) && percent > 0) scale = applyScale(percent / 100) ?? scale;
      show();
    }
    input.addEventListener("focus", () => input.select());
    input.addEventListener("input", () => {editing = true;});
    input.addEventListener("blur", commit);
    input.addEventListener("keydown", event => {
      if (event.isComposing || !["Enter", "Escape"].includes(event.key)) return;
      if (event.key === "Escape" && !editing) return;
      event.preventDefault();event.stopPropagation();
      if (event.key === "Enter") commit();
      else {editing = false;show();}
    });
    return input;
  }
  let patientNames = {source: "", version: "", mapping: Object.freeze(Object.create(null))};
  function configurePatientNames(profile) {
    const mapping = Object.create(null), supplied = profile?.mapping;
    const privateUse = point => point >= 0xe000 && point <= 0xf8ff || point >= 0xf0000 && point <= 0xffffd || point >= 0x100000 && point <= 0x10fffd;
    if (supplied && typeof supplied === "object" && !Array.isArray(supplied)) {
      for (const [key, value] of Object.entries(supplied)) {
        if (Array.from(key).length === 1 && privateUse(key.codePointAt(0)) && typeof value === "string" && Array.from(value).length === 1)
          mapping[key] = value;
      }
    }
    patientNames = Object.freeze({source: typeof profile?.source === "string" ? profile.source : "",
      version: typeof profile?.version === "string" ? profile.version : "", mapping: Object.freeze(mapping)});
  }
  function patientName(value, {source = "vghks"} = {}) {
    const text = String(value ?? "");
    // The SDK supplies confirmed mappings. Rendering must not change stored
    // names or raw clinical text, and absent/other sources stay untouched.
    return source === "vghks" && patientNames.source === source
      ? Array.from(text, character => patientNames.mapping[character] ?? character).join("") : text;
  }
  const clocks = new Set();
  let clockTimer = null;
  const clockNow = () => typeof performance !== "undefined" && typeof performance.now === "function" ? performance.now() : Date.now();
  function updateClocks() {
    const now = clockNow();
    for (const clock of clocks) {
      const dialog = clock.node.closest?.("dialog");
      if (clock.node.isConnected === false || (dialog && !dialog.open)) {
        clocks.delete(clock);
        continue;
      }
      clock.node.textContent = Math.floor((clock.elapsed + Math.max(0, now - clock.anchor)) / 1000) + " 秒";
    }
    if (!clocks.size && clockTimer !== null) {
      clearInterval(clockTimer);
      clockTimer = null;
    }
  }
  function elapsed({startedAt = Date.now()} = {}) {
    const node = document.createElement("span");
    node.className = "clinical-loading-elapsed";
    node.setAttribute("aria-hidden", "true");
    const elapsed = Math.max(0, Date.now() - (Number.isFinite(startedAt) ? startedAt : Date.now()));
    node.textContent = Math.floor(elapsed / 1000) + " 秒";
    const clock = {node, elapsed, anchor:clockNow()};
    clocks.add(clock);
    node.dispose = () => {
      clocks.delete(clock);
      if (!clocks.size && clockTimer !== null) {clearInterval(clockTimer);clockTimer = null;}
    };
    if (clockTimer === null && typeof setInterval === "function") clockTimer = setInterval(updateClocks, 1000);
    return node;
  }
  function loading(label = "載入中", {startedAt} = {}) {
    const area = document.createElement("div"), icon = document.createElement("span"), text = document.createElement("span");
    area.className = "clinical-loading";area.setAttribute("role", "status");
    icon.className = "clinical-loading-icon";icon.setAttribute("aria-hidden", "true");
    text.className = "clinical-loading-label";text.textContent = label;
    const seconds = elapsed({startedAt});
    area.append(icon, text, seconds);area.dispose = () => seconds.dispose();return area;
  }
  function pdfURL(path, page) {
    const url = new URL(path, location.href);
    const options = new URLSearchParams(url.hash.slice(1));
    options.set("navpanes", "0"); options.set("toolbar", "1");
    if (Number.isSafeInteger(page) && page > 0) options.set("page", String(page));
    url.hash = options.toString();
    return url.href;
  }
  function copyButton(value, {label = "資料", text = value, className = "patient-copy-badge", announce = () => {}} = {}) {
    const content = String(value ?? "");
    const button = document.createElement("button");
    button.type = "button"; button.className = className;
    button.textContent = text; button.title = "點擊複製" + label;
    button.setAttribute("aria-label", "複製" + label + " " + text);
    button.addEventListener("click", async () => {
      try {
        await navigator.clipboard.writeText(content);
        announce("已複製" + label);
      } catch (_) {
        const input = document.createElement("input");
        input.className = "patient-mrn-fallback patient-copy-fallback"; input.readOnly = true; input.value = content;
        input.setAttribute("aria-label", label + "，請手動複製");
        button.replaceWith(input); input.focus(); input.select();
        announce("請複製已選取的" + label + "（Ctrl+C）");
      }
    });
    return button;
  }
  function mrnBadge(mrn, announce = () => {}) {
    return copyButton(mrn, {label:"病歷號", className:"patient-mrn-copy review-mrn-copy", announce});
  }
  const taipeiCalendar = new Intl.DateTimeFormat("en", {timeZone:"Asia/Taipei", calendar:"gregory",
    numberingSystem:"latn", year:"numeric", month:"2-digit", day:"2-digit"});
  function taipeiDay(now = new Date()) {
    const parts = Object.fromEntries(taipeiCalendar.formatToParts(now).map(part => [part.type, part.value]));
    return [parts.year, parts.month, parts.day].join("-");
  }
  function patientAge(patient, now = new Date()) {
    const records = (patient.records || []).filter(record => !record.mrn || record.mrn === patient.mrn);
    for (const source of [patient, ...records]) {
      const birthday = String(source.birthday ?? "").trim();
      const parts = birthday.match(/^(\d{4})-(\d{2})-(\d{2})$/);
      if (!parts) continue;
      const [year, month, day] = parts.slice(1).map(Number), born = new Date(Date.UTC(year, month - 1, day));
      if (born.toISOString().slice(0, 10) !== birthday) continue;
      const [thisYear, thisMonth, thisDay] = taipeiDay(now).split("-").map(Number);
      const age = thisYear - year - (thisMonth < month || thisMonth === month && thisDay < day ? 1 : 0);
      return age >= 0 && age <= 130 ? age + " 歲" : "未提供";
    }
    const supplied = [patient, ...records].map(source => source.age)
      .find(value => value != null && String(value).trim() !== "");
    const text = String(supplied ?? "").trim();
    return text ? (/^\d+$/.test(text) ? text + " 歲" : text) : "未提供";
  }
  function ageBadge(patient, {highlightBelow} = {}) {
    const age = patientAge(patient), years = age.match(/^(\d+)\s*歲?$/);
    const badge = document.createElement("span");
    badge.className = highlightBelow == null ? "patient-age-badge" : years && Number(years[1]) < highlightBelow
      ? "patient-age-badge patient-age-young" : "patient-age-label";
    badge.textContent = "年齡 " + age;
    return badge;
  }
  function patientFacts(container) {
    // Keep the focused copy button (or selected manual fallback) during polling.
    let signature, timer;
    return patient => {
      const key = JSON.stringify([patient?.mrn, patient?.birthday, patient?.age, patient?.sex]);
      if (key === signature) return;
      signature = key;
      clearTimeout(timer);
      container.replaceChildren();
      if (!patient?.mrn) return;
      const status = document.createElement("span"), sex = document.createElement("span");
      status.setAttribute("role", "status");
      const copy = mrnBadge(patient.mrn, message => {
        if (!status.isConnected) return;
        status.textContent = message;
        clearTimeout(timer);
        timer = setTimeout(() => {status.textContent = "";}, 4000);
      });
      sex.textContent = "性別 " + (String(patient.sex ?? "").trim() || "未提供");
      container.append(copy, ageBadge(patient, {highlightBelow:55}), sex, status);
    };
  }
  function fileName(name, mime) {
    const ext = {"application/pdf":"pdf", "image/jpeg":"jpg", "image/png":"png", "image/gif":"gif"}[mime] || "txt";
    let safe = String(name || "報告").replace(/[\x00-\x1f\x7f<>:"/\\|?*]/g, "_").trim().replace(/[. ]+$/, "");
    safe = safe.replace(new RegExp("\\." + ext + "$", "i"), "").slice(0, 120) || "報告";
    return safe + "." + ext;
  }
  function downloadLink(url, name, mime, compact = false) {
    const link = document.createElement("a"), path = new URL(url, location.href);
    const label = fileName(name, mime);
    path.searchParams.set("download", "1");path.searchParams.set("name", label);path.hash = "";
    link.href = path.href;link.download = label;
    link.textContent = compact ? "↓" : "下載原檔";
    link.title = "下載 " + label;link.setAttribute("aria-label", link.title);
    link.className = "attachment-control";
    link.addEventListener("click", async event => {
      if (event.button !== 0 || event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (link.dataset.busy) return;
      link.dataset.busy = "true";link.setAttribute("aria-busy", "true");
      try {
        // The same download path handles PDF and images, including embedded browsers.
        const response = await fetch(path.href, {credentials:"same-origin",cache:"no-store"});
        if (!response.ok) {const error = await response.json();throw new Error(error.error || "附件下載未完成。");}
        saveBlob(await response.blob(), label);
      } catch (error) {
        const message = document.createElement("span");message.className = "attachment-copy-status";
        message.setAttribute("role", "status");message.textContent = error.message;
        link.after(message);setTimeout(() => message.remove(), 8000);
      } finally {delete link.dataset.busy;link.removeAttribute("aria-busy");}
    });
    return link;
  }
  function saveBlob(blob, name, signal) {
    if (signal?.aborted) return;
    const url = URL.createObjectURL(blob), link = document.createElement("a");
    const release = () => {
      clearTimeout(timer);
      signal?.removeEventListener("abort", release);
      URL.revokeObjectURL(url);
    };
    const timer = setTimeout(release, 60000);
    signal?.addEventListener("abort", release, {once: true});
    link.href = url;link.download = name;document.body.append(link);link.click();link.remove();
  }
  function reportText(value) {
    const order = value.order || value;
    const parts = [[order.date, order.name, order.case_no].filter(Boolean).join(" · ")];
    for (const [label, rows] of [["文字報告", value.texts || []], ["醫囑明細", value.details || []]])
      for (const row of rows) {
        parts.push("\n" + label);
        if (row.text) parts.push(row.text);
        for (const [key, content] of Object.entries(row.fields || {})) parts.push(`${key}：${content ?? ""}`);
      }
    return parts.join("\n") + "\n";
  }
  function textDownload(value, name) {
    const button = document.createElement("button");button.type = "button";
    button.className = "attachment-control";button.textContent = "下載文字報告";
    button.addEventListener("click", () => saveBlob(new Blob(["\ufeff", reportText(value)],
      {type:"text/plain;charset=utf-8"}), fileName(name, "text/plain")));
    return button;
  }
  async function imagePNG(image, url) {
    const source = typeof image === "function" ? image() : image;
    const img = source?.tagName === "IMG" ? source : new Image();
    if (img !== source) img.src = url;
    await img.decode();
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth;canvas.height = img.naturalHeight;
    canvas.getContext("2d").drawImage(img, 0, 0);
    return await new Promise((resolve, reject) => canvas.toBlob(
      blob => blob ? resolve(blob) : reject(new Error("圖片無法複製。")), "image/png"));
  }
  function assetTools({url, asset, name, image, compact = false}) {
    const area = document.createElement("span");area.className = "attachment-actions";
    area.append(downloadLink(url, name, asset.mime, compact));
    if (asset.mime.startsWith("image/")) {
      const copy = document.createElement("button");copy.type = "button";
      copy.className = "attachment-control";copy.textContent = compact ? "⧉" : "複製圖片";
      copy.title = "複製圖片";copy.setAttribute("aria-label", "複製圖片 " + name);
      const status = document.createElement("span");status.className = "attachment-copy-status";
      status.setAttribute("role", "status");status.hidden = true;
      let timer;
      copy.addEventListener("click", async () => {
        copy.disabled = true;clearTimeout(timer);
        try {
          if (!navigator.clipboard?.write || !window.ClipboardItem ||
              ClipboardItem.supports && !ClipboardItem.supports("image/png")) throw new Error("unsupported");
          // Invoke write during the user's click; conversion finishes in the item's Promise.
          await navigator.clipboard.write([new ClipboardItem({"image/png": imagePNG(image, url)})]);
          status.textContent = "已複製圖片";
        } catch (_) {
          status.textContent = "請在圖片上按右鍵選「複製圖片」，或下載原檔。";
        } finally {
          copy.disabled = false;status.hidden = false;
          timer = setTimeout(() => {status.hidden = true;}, 8000);
        }
      });
      area.append(copy, status);
    }
    return area;
  }
  function syncComparison() {
    for (const checkbox of document.querySelectorAll("input[data-compare-digest]"))
      checkbox.checked = !!window.FileCompare?.has(checkbox.dataset.compareDigest);
  }
  function comparisonChoice(item) {
    const label = document.createElement("label");label.className = "attachment-compare";
    const input = document.createElement("input");input.type = "checkbox";input.dataset.compareDigest = item.digest;
    input.setAttribute("aria-label", "將 " + item.name + " 加入比較");
    input.checked = !!window.FileCompare?.has(item.digest);
    const message = document.createElement("span");message.className = "attachment-copy-status";
    message.setAttribute("role", "status");message.hidden = true;
    input.addEventListener("change", () => {
      try {
        if (input.checked) window.FileCompare.add(item);else window.FileCompare.remove(item.digest);
        message.hidden = true;
      } catch (error) {message.textContent = error.message;message.hidden = false;}
      syncComparison();
    });
    label.append(input, document.createTextNode("加入比較"), message);
    return label;
  }
  function comparisonName(item, collection = []) {
    const date = item.date || "日期未提供";
    const sameDate = collection.filter(peer => peer.date === item.date)
      .sort((a, b) => a.selectionOrder - b.selectionOrder);
    const multiple = sameDate.length > 1 || item.fileCount > 1;
    const sameReport = item.reportId && sameDate.every(peer => peer.reportId === item.reportId);
    const index = sameDate.length > 1 && !sameReport ? sameDate.findIndex(peer => peer.digest === item.digest) + 1 : item.fileIndex || 1;
    return date + (multiple ? ` · 檔案 ${index}` : "");
  }
  const pacsRequests = new Map();
  const pacsFeedback = new WeakMap();
  let pacsControlId = 0;
  function pacsControl({request, scope, enabled = true, current = () => true, buttonText = "開啟本地 PACS", compact = false, batch = false}) {
    const area = document.createElement("div"), button = document.createElement("button"),
      message = document.createElement("span"), selection = document.createElement("div"),
      label = document.createElement("label"), select = document.createElement("select"), icon = document.createElement("span");
    const id = ++pacsControlId;
    const title = batch ? "依序交接勾選醫囑的檢查至本地 PACS" : "使用本機已啟動的院方 PACS 檢閱器開啟這筆醫囑";
    area.className = compact ? "pacs-control is-compact" : "pacs-control";
    button.type = "button";button.className = batch ? "pacs-button" : "quiet attachment-control pacs-button";
    button.textContent = buttonText;button.disabled = !enabled;button.title = title;
    if (compact) {
      icon.className = "pacs-state-icon";icon.setAttribute("aria-hidden", "true");button.append(icon);
    }
    message.className = "caption pacs-message";message.setAttribute("role", "status");
    message.id = "pacs-message-" + id;button.setAttribute("aria-describedby", message.id);
    select.id = "pacs-study-" + id;select.name = "pacs_study";
    label.textContent = "PACS 檢查";label.htmlFor = select.id;
    selection.className = "pacs-selection";selection.append(label, select);selection.hidden = true;
    message.textContent = enabled || compact ? "" : "登入後可使用本機 PACS 檢閱器。";
    area.append(selection, button, message);
    const key = JSON.stringify(scope);
    const visible = () => area.isConnected !== false && current();
    let pending = false, revision = 0, stateTimer, feedbackTimer, feedbackOwner;
    function hideFeedback() {
      clearTimeout(feedbackTimer);
      message.classList.remove("is-visible");
      if (pacsFeedback.get(feedbackOwner) === hideFeedback) pacsFeedback.delete(feedbackOwner);
    }
    function setState(state = "", text = "", feedback = false) {
      clearTimeout(stateTimer);hideFeedback();
      message.textContent = text;message.classList.toggle("error", state === "error");
      if (!compact) return;
      button.dataset.state = state;button.title = text || title;
      icon.textContent = {busy:"…", sent:"✓", warning:"!", error:"!"}[state] || "";
      if (state === "sent") stateTimer = setTimeout(() => {
        delete button.dataset.state;icon.textContent = "";
      }, 1600);
      if (feedback) {
        feedbackOwner = area.closest("dialog") || document;
        pacsFeedback.get(feedbackOwner)?.();pacsFeedback.set(feedbackOwner, hideFeedback);
        message.classList.add("is-visible");
        feedbackTimer = setTimeout(hideFeedback, state === "sent" ? 5000 : 9000);
      }
    }
    function show(result) {
      const choosing = result.status === "SELECTION_REQUIRED";
      const state = result.status === "HANDOFF_SENT" ? "sent" :
        ["PARTIAL", "OUTCOME_UNKNOWN", "SELECTION_REQUIRED"].includes(result.status) ? "warning" : "error";
      setState(state, result.message || "PACS 交接未完成。", true);
      if (choosing) {
        select.replaceChildren();
        for (const choice of result.choices || []) {
          const option = document.createElement("option");option.value = choice.id;option.textContent = choice.label;select.append(option);
        }
        selection.hidden = false;select.focus();
      } else if (compact && state === "sent") selection.hidden = true;
    }
    async function follow(promise) {
      const started = revision, mayShow = () => visible() && started === revision;
      let completed = false;
      pending = true;button.disabled = true;button.setAttribute("aria-busy", "true");
      setState("busy", "正在準備並交接本地 PACS…");
      try {
        const result = await promise;
        if (mayShow() && result.status !== "CANCELLED") {show(result);completed = true;}
      } catch (error) {
        if (mayShow()) {
          setState("error", (error.message || "PACS 請求未完成。") + " 請先查看本地檢閱器；系統未自動重送。", true);
          completed = true;
        }
      } finally {
        pending = false;button.disabled = !enabled;button.removeAttribute("aria-busy");
        if (!completed) setState();
      }
    }
    area.refresh = ({enabled: available, reset}) => {
      enabled = available;button.disabled = !enabled || pending;
      if (reset) {
        revision++;selection.hidden = true;
        if (!pending) setState();
      }
    };
    button.addEventListener("click", () => {
      if (!enabled || !current() || pacsRequests.has(key)) return;
      // Only this user gesture may send a command. Rendering and polling only
      // observe an existing request; a lost response never triggers a retry.
      const started = revision;
      const promise = Promise.resolve().then(() => current() && started === revision ? request({...scope,
        ...(!selection.hidden ? {launch_id: select.value} : {})}) : {status: "CANCELLED"});
      pacsRequests.set(key, promise);
      void follow(promise);
      const cleanup = () => {if (pacsRequests.get(key) === promise) pacsRequests.delete(key);};
      promise.then(cleanup, cleanup);
    });
    if (pacsRequests.has(key)) void follow(pacsRequests.get(key));
    return area;
  }
  window.addEventListener("filecomparechange", syncComparison);
  return {renderVersion, zoomInput, configurePatientNames, patientName, loading, elapsed, pdfURL, copyButton, mrnBadge, taipeiDay, patientAge, ageBadge, patientFacts, fileName, downloadLink, saveBlob, reportText, textDownload, assetTools, comparisonChoice, comparisonName, pacsControl};
})();
