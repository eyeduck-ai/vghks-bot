"use strict";

window.CataractBiometry = (() => {
  const active = new Set(["queued", "running"]);
  const jobLabels = {
    queued: "擷取排隊中", running: "擷取中", completed: "擷取完成", partial: "部分擷取完成",
    failed: "擷取失敗", cancelled: "擷取已停止", interrupted: "擷取已中斷"
  };
  const unsaved = new Set();
  let nextWorkspace = 0;

  function applyReview(state, saved) {
    state.revision = saved.revision;
    state.confirmed = saved.confirmed;
    state.edits = new Map(saved.edits);
    state.storage = "saved";
    state.storageError = "";
  }

  async function flushAll() {
    while (unsaved.size) {
      const results = await Promise.all([...unsaved].map(entry => entry.flush()));
      if (!results.every(Boolean)) return false;
    }
    return true;
  }

  // The browser's built-in PDF viewer cannot align an overlay with a specific page.
  // Keep one locally rendered page and its mark in the same coordinate system.
  function reportViewer(load, current) {
    const tools = el("div", undefined, "cataract-biometry-page-tools");
    const element = el("div", undefined, "cataract-biometry-source-preview");
    element.tabIndex = 0;
    element.setAttribute("role", "region");
    element.setAttribute("aria-label", "原始報告");
    const select = el("select");
    select.setAttribute("aria-label", "來源頁碼");
    select.addEventListener("change", () => show(Number(select.value)));
    const less = button("−", () => resize(-25), "quiet-button");
    const more = button("＋", () => resize(25), "quiet-button");
    const fit = button("100%", () => resize(0), "quiet-button");
    less.setAttribute("aria-label", "縮小報告");
    more.setAttribute("aria-label", "放大報告");
    fit.setAttribute("aria-label", "符合欄寬");
    fit.title = "符合欄寬";
    const note = el("span", undefined, "small muted");
    tools.append(select, less, fit, more, note);
    let doc, page, location, sheet, sequence = 0, zoom = 100;

    function resize(delta) {
      zoom = delta ? Math.min(300, Math.max(75, zoom + delta)) : 100;
      fit.textContent = zoom + "%";
      less.disabled = zoom === 75;
      more.disabled = zoom === 300;
      if (sheet) {
        sheet.style.width = zoom + "%";
        center();
      }
    }

    function center() {
      const mark = sheet?.querySelector(".cataract-biometry-highlight");
      if (!mark) return;
      const box = mark.getBoundingClientRect(), area = element.getBoundingClientRect();
      element.scrollTop += box.top - area.top + (box.height - element.clientHeight) / 2;
      element.scrollLeft += box.left - area.left + (box.width - element.clientWidth) / 2;
    }

    function highlight() {
      sheet.querySelector(".cataract-biometry-highlight")?.remove();
      if (!location) return;
      const {x0, x1, y0, y1} = location;
      if (![x0, x1, y0, y1].every(Number.isFinite) || !(0 <= x0 && x0 < x1 && x1 <= 1 &&
        0 <= y0 && y0 < y1 && y1 <= 1)) return;
      const mark = el("div", undefined, "cataract-biometry-highlight");
      Object.assign(mark.style, {left: x0 * 100 + "%", top: y0 * 100 + "%",
        width: (x1 - x0) * 100 + "%", height: (y1 - y0) * 100 + "%"});
      sheet.append(mark);
      center();
    }

    async function show(number, bbox, label = "") {
      if (!doc || !current()) return;
      location = bbox;
      note.textContent = label ? label + (number && !bbox ? " · 僅頁碼" : "") : "點選欄位查看來源";
      if (!number || number === page) {
        if (sheet) highlight();
        return;
      }
      if (!Number.isSafeInteger(number) || number < 1) return;
      const token = ++sequence;
      page = number;
      select.value = String(number);
      sheet = null;
      element.replaceChildren(el("p", "正在載入原始報告…", "small muted"));
      try {
        if (!/^[a-f0-9]{64}$/.test(doc.digest || "")) throw new Error("找不到可預覽的原始 PDF。");
        const png = await load(doc, page);
        if (!current() || token !== sequence) return;
        const image = el("img");
        image.alt = `${doc.label || "原始報告"} · 第 ${page} 頁`;
        image.src = "data:image/png;base64," + png;
        await image.decode();
        if (!current() || token !== sequence) return;
        sheet = el("div", undefined, "cataract-biometry-paper");
        sheet.style.width = zoom + "%";
        sheet.append(image);
        element.replaceChildren(sheet);
        element.scrollTop = element.scrollLeft = 0;
        highlight();
      } catch (error) {
        if (!current() || token !== sequence) return;
        page = null;
        element.replaceChildren(el("p", error.message || "無法開啟來源頁面。", "form-error"),
          button("重試載入", () => show(number, location, label), "quiet-button"));
      }
    }

    function clear() {
      sequence++;
      doc = page = sheet = location = null;
      element.replaceChildren();
    }

    function selectDocument(next) {
      clear();
      doc = next;
      const pages = doc.data?.metadata?.selected_pages || doc.pages;
      const available = pages?.length ? pages : [1];
      select.replaceChildren(...available.map(value => {
        const option = el("option", `第 ${value} 頁`);
        option.value = String(value);
        return option;
      }));
      select.disabled = available.length === 1;
      resize(0);
      void show(available[0]);
    }
    return {tools, element, select: selectDocument, clear, show, resume(next) { if (!doc) selectDocument(next); }};
  }

  function create({account, cohortId, mrn, source, request, range = () => ({}), readonly = false,
    canStart = true, prepareDocument, textOnly = false, current = () => true,
    mountWorkspace = () => null}) {
    const id = `cataract-biometry-${++nextWorkspace}`;
    const scope = {cohort_id: cohortId, mrn, source};
    const selected = new Map(), pageCounts = new Map(), listeners = new Set();
    const localDocuments = new Map(), captures = new Map(), resultDrafts = new WeakMap();
    let documents = new Map(), rows = new Map(), allowAll = false, nextRow = 0;
    let job = null, error = "", starting = false, checking = false, statusKnown = false, timer = 0, revision = 0;
    let currentStatus, draft = new Map(), detachWorkspace = null, choosing = false;
    let reviewedResult = null, editor = null, shownDocument = 0, singleResult = null;
    let single = null, clock = null, startedAt = 0;
    const attached = () => element.isConnected && current(account, cohortId, mrn);
    const keyOf = doc => [doc.id, source === "orders" ? doc.digest : ""].join(":");
    const reference = (doc, digest = doc.digest) => digest ? {id: doc.id, digest} : {id: doc.id};
    const send = values => request({...scope, ...values});
    const busy = () => starting || checking || active.has(job?.state);
    const cannotStart = () => !attached() || readonly || !canStart || busy();

    // Each batch shares one capture_id. Edits and revisions belong to individual PDFs.
    const captureKey = doc => JSON.stringify([doc.capture_id, doc.id, doc.digest]);
    function captureState(doc) {
      if (!doc.capture_id || !doc.saved_review) return null;
      let capture = captures.get(captureKey(doc));
      if (!capture) {
        const state = {};
        applyReview(state, doc.saved_review);
        capture = {doc, state, pending: null, writing: null, conflict: null};
        capture.flush = () => flushCapture(capture);
        captures.set(captureKey(doc), capture);
      } else if (!capture.pending && doc.saved_review.revision > capture.state.revision) {
        applyReview(capture.state, doc.saved_review);
      }
      return capture;
    }

    function flushCapture(capture) {
      if (capture.writing) return capture.writing;
      if (capture.conflict) return Promise.resolve(false);
      if (!capture.pending) return Promise.resolve(true);
      const {doc, state} = capture;
      const store = async () => {
        state.storage = "saving";
        state.storageError = "";
        while (capture.pending) {
          const review = capture.pending;
          try {
            const response = await send({action: "save_review", documents: [reference(doc)],
              capture_id: doc.capture_id, revision: state.revision, review});
            if (response.state === "changed") {
              state.storage = "changed";
              capture.pending = null;
              unsaved.delete(capture);
              return true;
            }
            if (response.state === "conflict") {
              state.storage = "conflict";
              capture.conflict = response.saved_review;
              return false;
            }
            if (response.state !== "saved" || !response.saved_review) throw new Error("未收到儲存確認。");
            state.revision = response.saved_review.revision;
            if (capture.pending === review) capture.pending = null;
          } catch (failure) {
            state.storage = "error";
            state.storageError = failure.message || "無法儲存核對資料。";
            return false;
          }
        }
        state.storage = "saved";
        unsaved.delete(capture);
        return true;
      };
      capture.writing = store().finally(() => {capture.writing = null;});
      return capture.writing;
    }

    function reviewOptions(result) {
      let fields = resultDrafts.get(result);
      if (!fields) {
        fields = result === job?.result ? draft : new Map();
        result.documents.forEach((doc, index) => {
          const capture = captureState(doc);
          if (capture) fields.set(index, capture.state);
        });
        resultDrafts.set(result, fields);
      }
      const captureAt = index => captures.get(captureKey(result.documents[index]));
      return {draft: fields, readonly,
        onDraftChange(index, state) {
          const capture = captureAt(index);
          if (!capture || readonly || state.storage === "changed") return Promise.resolve(!capture);
          capture.pending = {confirmed: state.confirmed, edits: [...state.edits].map(([key, value]) => [key, {...value}])};
          unsaved.add(capture);
          return capture.flush();
        },
        retryDraft(index) {
          const capture = captureAt(index);
          return capture ? capture.flush() : Promise.resolve(false);
        },
        useSavedDraft(index) {
          const capture = captureAt(index);
          if (!capture?.conflict) return false;
          applyReview(capture.state, capture.conflict);
          capture.pending = capture.conflict = null;
          unsaved.delete(capture);
          return true;
        }};
    }

    const element = el("div", undefined, "cataract-biometry");
    const launcher = button("批次數據擷取", () => open(), "cataract-biometry-launcher quiet-button");
    const summary = el("span", undefined, "small muted");
    const workspace = el("dialog", undefined, "cataract-biometry-workspace");
    workspace.addEventListener("close", () => { if (!workspace.open) dismiss(); });
    workspace.id = id;
    launcher.setAttribute("aria-controls", id);
    launcher.setAttribute("aria-haspopup", "dialog");
    const heading = el("h1", source === "orders" ? "醫囑 PDF 數據擷取" : "掃描病歷 PDF 數據擷取");
    heading.append(el("span", mrn, "cataract-biometry-mrn"));
    heading.id = `${id}-title`;
    heading.tabIndex = -1;
    workspace.setAttribute("aria-labelledby", heading.id);
    const top = el("div", undefined, "cataract-biometry-heading");
    const back = button("關閉", dismiss, "quiet-button");
    const revise = button("重新選擇 PDF", () => {
      choosing = true;
      preview.clear();
      renderStatus();
      mode.focus();
    }, "quiet-button");
    const showResult = button("查看核對結果", () => { choosing = false; renderStatus(); heading.focus(); }, "quiet-button");
    const topActions = el("div", undefined, "cataract-biometry-actions");
    topActions.append(revise, showResult);
    top.append(heading, topActions, back);

    const mode = el("select");
    for (const [value, label] of [["selected", "勾選 PDF／頁面"], ["all", "全部 PDF"]]) {
      const option = el("option", label);
      option.value = value;
      mode.append(option);
    }
    mode.addEventListener("change", renderSelection);
    const modeLabel = el("label", "擷取範圍");
    modeLabel.append(mode);
    const catalogTools = el("div", undefined, "cataract-biometry-catalog-tools");
    const search = el("input");
    search.type = "search";
    search.placeholder = "搜尋 PDF 名稱或日期";
    search.setAttribute("aria-label", search.placeholder);
    search.addEventListener("input", renderSelection);
    catalogTools.append(modeLabel, search);
    const catalog = el("div", undefined, "cataract-biometry-catalog");
    const singlePages = el("div", undefined, "cataract-biometry-single");
    const empty = el("p", undefined, "small muted");
    const selectionStatus = el("span", undefined, "small muted");
    const submit = button("開始背景擷取", () => void startSelection(), "primary");
    const actions = el("div", undefined, "cataract-biometry-actions");
    actions.append(submit, selectionStatus);
    const progress = el("progress");
    progress.setAttribute("aria-label", "PDF 擷取進度");
    const status = el("p", undefined, "small muted");
    status.setAttribute("role", "status");
    const retry = button("重讀擷取進度", () => void readStatus({latest: true}), "quiet-button");
    const selection = el("section", undefined, "cataract-biometry-selection");
    const selectionTitle = el("h2", "PDF 清單");
    selectionTitle.id = `${id}-selection`;
    selection.setAttribute("aria-labelledby", selectionTitle.id);
    const hint = el("p", "預設擷取全部數據。頁數較多時，可指定頁面以縮短處理時間。", "small muted");
    selection.append(selectionTitle, hint, singlePages, catalogTools, empty, catalog, actions);
    const jobStatus = el("div", undefined, "cataract-biometry-job-status");
    const duration = el("span", undefined, "small cataract-biometry-duration");
    const background = el("p", "可關閉視窗，擷取會在背景繼續。", "small muted");
    jobStatus.append(status, duration, progress, background, retry);

    const review = el("div", undefined, "cataract-biometry-workspace-review");
    const sourcePanel = el("section", undefined, "cataract-biometry-source");
    const sourceHeading = el("h2", "原始 PDF");
    sourceHeading.id = `${id}-source`;
    sourcePanel.setAttribute("aria-labelledby", sourceHeading.id);
    const sourceTools = el("div", undefined, "cataract-biometry-source-tools");
    const documentSelect = el("select");
    documentSelect.setAttribute("aria-label", "核對檔案");
    documentSelect.addEventListener("change", () => selectDocument(Number(documentSelect.value)));
    const previous = button("上一份", () => selectDocument(shownDocument - 1));
    const next = button("下一份", () => selectDocument(shownDocument + 1));
    sourceTools.append(previous, documentSelect, next);
    const preview = reportViewer(async (doc, page) => {
      const response = await send({action: "preview", documents: [reference(doc)], page});
      if (!response.png) throw new Error("原始 PDF 已變更，請重新開啟。");
      return response.png;
    }, () => attached() && !!detachWorkspace && !review.hidden);
    sourcePanel.append(sourceHeading, sourceTools, preview.tools, preview.element);
    const reviewFields = el("div", undefined, "cataract-biometry-workspace-fields");
    review.append(sourcePanel, reviewFields);
    workspace.append(top);
    if (textOnly) {
      const description = el("p", "此版本從 PDF 文字層擷取資料。純影像掃描請使用離線 OCR 版。", "small muted");
      description.id = `${id}-description`;
      workspace.setAttribute("aria-describedby", description.id);
      workspace.append(description);
    }
    workspace.append(jobStatus, selection, review);
    element.append(launcher, summary);
    renderSelection();
    renderStatus();

    function updateSubmit() {
      const all = mode.value === "all";
      submit.disabled = cannotStart() || (single ? !single.inputs.size || !single.chosen.size
        : all ? !allowAll || !documents.size : !selected.size);
    }

    function pageLabel(pages) {
      if (!pages) return "整份 PDF";
      return pages.length > 8 ? `已選 ${pages.length} 頁` : `第 ${pages.join("、")} 頁`;
    }

    function renderSelection() {
      const all = mode.value === "all", query = search.value.trim().toLocaleLowerCase();
      let shown = 0;
      catalogTools.hidden = !!single;
      singlePages.hidden = !single;
      selectionTitle.textContent = single ? `目前這份 PDF · ${single.title}` : "批次選擇 PDF";
      catalog.hidden = !!single || all;
      if (single) {
        empty.hidden = true;
        const pages = single.chosen.get(single.key);
        if (single.whole) single.whole.checked = pages === null;
        for (const [page, input] of single.inputs) input.checked = !!pages?.has(page);
        selectionStatus.textContent = !single.inputs.size ? "" : single.chosen.size
          ? `擷取範圍 · ${pageLabel(pages && [...pages].sort((a, b) => a - b))}` : "請至少選擇一頁。";
        updateSubmit();
        return;
      }
      search.hidden = all || documents.size < 12;
      mode.options[1].disabled = !allowAll;
      for (const [key, row] of rows) {
        const visible = search.hidden || row.text.includes(query);
        row.element.hidden = !visible;
        if (visible) shown++;
        row.check.checked = selected.has(key);
        const pages = selected.get(key);
        row.caption.textContent = pages ? `已選 ${pages.size} 頁` : selected.has(key) ? "整份 PDF" : "";
        for (const [page, input] of row.inputs) input.checked = !!pages?.has(page);
      }
      empty.hidden = all || shown > 0;
      empty.textContent = documents.size ? "沒有符合搜尋條件的 PDF。" : "目前沒有可擷取的 PDF。";
      selectionStatus.textContent = readonly || !canStart ? "目前可查看擷取結果。" : all
        ? source === "orders" ? `擷取此日期範圍內的 ${documents.size} 份已保存 PDF` : `擷取索引中的 ${documents.size} 份 PDF`
        : `已選 ${selected.size} 份 PDF`;
      updateSubmit();
    }

    function stopClock() {
      clock?.dispose();
      clock = null;
      duration.replaceChildren();
    }

    function renderStatus() {
      const running = active.has(job?.state), processed = job?.processed || 0;
      const position = running && processed < job.total
        ? ` · 第 ${processed + 1} / ${job.total} 份 PDF · ${pageLabel(job.current_pages)}`
        : job?.total > 0 ? ` · ${processed} / ${job.total} 份 PDF` : "";
      const elapsed = Number.isFinite(job?.elapsed_ms) ? ` · 已用 ${Math.floor(job.elapsed_ms / 1000)} 秒` : "";
      const label = jobLabels[job?.state] || "";
      summary.textContent = starting ? "正在送出…" : running ? label + elapsed : label;
      const message = error || (starting ? "正在送出擷取工作…" :
        [label + position + (running ? "" : elapsed), job?.message].filter(Boolean).join("。"));
      if (status.textContent !== message) status.textContent = message;
      status.className = error ? "small form-error" : "small muted";
      status.hidden = !status.textContent;
      retry.hidden = !error || starting || checking;
      progress.hidden = duration.hidden = background.hidden = !running || !!error;
      if (!duration.hidden && detachWorkspace) {
        if (!clock) {
          clock = window.ClinicalUI.elapsed({startedAt});
          duration.replaceChildren(el("span", "已用 "), clock);
        }
      } else if (clock) stopClock();
      if (job?.total > 1) {
        progress.max = job.total;
        progress.value = processed;
      } else progress.removeAttribute("value");
      const resultData = starting ? undefined : job?.result;
      jobStatus.hidden = !!singleResult || (choosing && !starting && !error && !running) ||
        status.hidden && progress.hidden && retry.hidden;
      renderWorkspace(singleResult || (!single && resultData));
      updateSubmit();
      currentStatus = {busy: busy(), running, error, state: job?.state || "idle",
        message: running && !error ? message + elapsed : message, hasResult: !!resultData,
        origin: job?.view || "", jobId: job?.job_id || "", result: resultData};
      for (const listener of listeners) listener(currentStatus);
    }

    function renderWorkspace(result) {
      const available = !!result?.documents?.length && !!window.CataractBiometryReview;
      const reviewing = available && !choosing;
      const moveFocus = (reviewing || starting) && !selection.hidden && selection.contains(document.activeElement);
      selection.hidden = reviewing || starting || active.has(job?.state);
      review.hidden = !reviewing;
      workspace.classList.toggle("is-reviewing", reviewing);
      revise.hidden = !reviewing || !!singleResult;
      showResult.hidden = reviewing || !available;
      if (moveFocus) heading.focus({preventScroll: true});
      if (!detachWorkspace || !reviewing) return;
      if (reviewedResult === result) {
        preview.resume(result.documents[shownDocument]);
        return;
      }
      reviewedResult = result;
      shownDocument = 0;
      documentSelect.replaceChildren(...result.documents.map((doc, index) => {
        const label = [doc.date, doc.label || `PDF ${index + 1}`].filter(Boolean).join(" · ");
        const option = el("option", `${index + 1} / ${result.documents.length} · ${label}`);
        option.value = String(index);
        return option;
      }));
      sourceTools.hidden = result.documents.length === 1;
      editor = window.CataractBiometryReview.create({result, mrn, ...reviewOptions(result), documentIndex: shownDocument,
        onPageChange: preview.show, current: () => !!detachWorkspace && attached() && !review.hidden && reviewedResult === result});
      reviewFields.replaceChildren(editor.element);
      selectDocument(shownDocument);
    }

    function selectDocument(index) {
      const doc = reviewedResult?.documents[index];
      if (!doc) return;
      shownDocument = index;
      documentSelect.value = String(index);
      sourceHeading.textContent = [doc.date, doc.label || "原始 PDF"].filter(Boolean).join(" · ");
      sourceHeading.classList.toggle("sr-only", !sourceTools.hidden);
      previous.disabled = index === 0;
      next.disabled = index === reviewedResult.documents.length - 1;
      editor?.setDocument(index);
      preview.select(doc);
    }

    function acceptJob(nextJob) {
      if (nextJob?.job_id !== job?.job_id) {
        draft = new Map();
        stopClock();
        choosing = !starting && !active.has(nextJob?.state) &&
          (!!single || nextJob?.view === "inline" && !!nextJob.result && !singleResult);
        reviewedResult = editor = null;
        shownDocument = 0;
        preview.clear();
        reviewFields.replaceChildren();
      } else if (job?.result && nextJob?.result) {
        // Completed results are immutable for a job; keep the editor and its focus.
        nextJob = {...nextJob, result: job.result};
      }
      if (active.has(nextJob?.state)) {
        startedAt = Date.now() - (nextJob.elapsed_ms || 0);
        choosing = false;
      }
      if (single && (starting || active.has(nextJob?.state))) {
        single = null;
        singlePages.replaceChildren();
        renderSelection();
      }
      job = nextJob;
      statusKnown = true;
      for (const doc of job?.result?.documents || []) {
        if (!doc.id || !doc.digest) continue;
        const entry = localEntry(doc);
        if (doc.capture_id || !entry.result) {
          setLocalResult(entry, doc, job.result.category, false, job.job_id);
          if (doc.capture_id) entry.checked = true;
        }
      }
    }

    function schedule() {
      if (attached() && active.has(job?.state) && !error) {
        if (!timer) timer = setTimeout(() => { timer = 0; return readStatus(); }, 1200);
      } else if (timer) {
        clearTimeout(timer);
        timer = 0;
      }
    }

    async function readStatus({latest = false} = {}) {
      if (!attached() || starting || checking) return;
      const requestRevision = revision;
      checking = true;
      error = "";
      renderStatus();
      try {
        const next = await send({action: "status", ...(!latest && job?.job_id ? {job_id: job.job_id} : {})});
        if (revision === requestRevision && attached()) acceptJob(next);
      } catch (failure) {
        if (revision === requestRevision && attached()) error = failure.message || "無法讀取擷取進度。";
      } finally {
        if (revision === requestRevision) {
          checking = false;
          renderStatus();
          schedule();
        }
      }
    }

    function open(result = null, refresh = true) {
      if (!attached()) return;
      singleResult = result;
      choosing = !!single || (!result && job?.view === "inline" && !!job.result);
      if (!detachWorkspace) detachWorkspace = mountWorkspace(workspace);
      if (!detachWorkspace) return;
      renderSelection();
      renderStatus();
      editor?.refresh?.();
      heading.focus();
      if (refresh) void readStatus({latest: !active.has(job?.state)});
    }

    function dismiss() {
      const detach = detachWorkspace;
      detachWorkspace = null;
      singleResult = null;
      single = null;
      singlePages.replaceChildren();
      stopClock();
      preview.clear();
      detach?.();
    }

    function startSelection() {
      if (submit.disabled) return;
      if (single) {
        const pages = single.chosen.get(single.key);
        return startDocument(single.doc, pages ? [...pages] : undefined);
      }
      const values = {mode: mode.value, category: "all", view: "batch"};
      if (mode.value === "selected") values.documents = [...selected].map(([key, pages]) => ({
        ...reference(documents.get(key), pages ? pageCounts.get(key)?.digest : undefined),
        ...(pages ? {pages: [...pages].sort((a, b) => a - b)} : {})}));
      return startJob(values);
    }

    function startDocument(doc, pages, category = "all") {
      if (!doc?.id || pages && !pages.length) return Promise.resolve(false);
      const file = reference(doc);
      if (pages) file.pages = [...new Set(pages)].sort((a, b) => a - b);
      return startJob({mode: "selected", category, view: "inline", documents: [file]});
    }

    async function startJob(values) {
      if (cannotStart()) return false;
      const requestRevision = revision;
      starting = true;
      statusKnown = false;
      error = "";
      if (values.view === "inline" && !detachWorkspace) open(null, false);
      renderStatus();
      try {
        const next = await send({action: "start", ...range(), ...values});
        if (revision === requestRevision && attached()) {
          acceptJob(next);
          if (embedded && account === embeddedAccount && next.job_id) {
            parent.postMessage({type: "bot:capture-started", account: embeddedAccount}, location.origin);
          }
          return true;
        }
      } catch (failure) {
        if (revision === requestRevision && attached()) {
          // A failed single-file submission must not display the previous file as its result.
          choosing = true;
          error = failure.message || "無法安排背景擷取。";
        }
      } finally {
        if (revision === requestRevision) {
          starting = false;
          renderStatus();
          schedule();
        }
      }
      return false;
    }

    function subscribe(listener) {
      listeners.add(listener);
      listener(currentStatus);
      if (!statusKnown) void readStatus({latest: true});
      return () => listeners.delete(listener);
    }

    function localEntry(doc) {
      const key = [doc.id, doc.digest].join(":");
      if (!localDocuments.has(key)) localDocuments.set(key, {doc: reference(doc), subscribers: new Set()});
      return localDocuments.get(key);
    }

    function setLocalResult(entry, doc, category, saved, jobId) {
      const id = doc.capture_id || jobId;
      if (entry.id !== id || !entry.result) {
        entry.id = id;
        entry.result = {schema_version: 1, source, category, documents: [doc]};
      }
      captureState(doc);
      entry.saved = saved;
      entry.changed = false;
      entry.error = "";
    }

    async function restoreDocument(entry, retry = false) {
      if ((!retry && entry.checked) || entry.restoring || !attached()) return;
      const requestRevision = revision, before = entry.result;
      const publish = () => {for (const listener of entry.subscribers) listener(currentStatus);};
      entry.restoring = true;
      entry.error = "";
      publish();
      try {
        const saved = await send({...range(), action: "load", documents: [entry.doc]});
        if (requestRevision !== revision || !attached() || entry.result !== before) return;
        if (saved.state === "saved" && saved.document?.id === entry.doc.id && saved.document.digest === entry.doc.digest) {
          setLocalResult(entry, saved.document, saved.category, true);
        } else {
          entry.changed = saved.state === "changed";
          if (entry.changed || saved.state === "missing") entry.result = undefined;
        }
        entry.checked = true;
      } catch (failure) {
        if (requestRevision === revision && attached() && entry.result === before)
          entry.error = failure.message || "無法讀取本機核對資料。";
      } finally {
        entry.restoring = false;
        if (requestRevision === revision) publish();
      }
    }

    function subscribeDocument(doc, listener) {
      const entry = localEntry(doc);
      const publish = status => listener({...status, result: entry.result, jobId: entry.id || "",
        hasResult: !!entry.result, changed: !!entry.changed, saved: !!entry.saved,
        restoring: !!entry.restoring, restoreError: entry.error || ""});
      entry.subscribers.add(publish);
      const detach = subscribe(publish);
      void restoreDocument(entry);
      return () => {entry.subscribers.delete(publish); detach();};
    }

    function reloadDocument(doc) {
      return restoreDocument(localEntry(doc), true);
    }

    async function readPages(doc, currentRequest = attached) {
      if (!doc?.id || !attached()) return null;
      const requestRevision = revision;
      const valid = () => revision === requestRevision && attached() && currentRequest();
      const key = keyOf(doc);
      const prepared = !doc.digest && prepareDocument ? await prepareDocument(doc, valid) : null;
      if (!valid()) return null;
      const file = reference(doc, prepared?.digest);
      const cached = pageCounts.get(key);
      if (cached && cached.digest === file.digest) return cached;
      const pages = await send({action: "pages", ...range(), documents: [file]});
      if (!valid()) return null;
      if (!Number.isSafeInteger(pages.page_count) || pages.page_count < 1) throw new Error("無法讀取此 PDF 的頁數。");
      const result = {count: pages.page_count, digest: pages.digest || file.digest};
      pageCounts.set(key, result);
      return result;
    }

    function renderPages(row, key, count) {
      const group = el("fieldset", undefined, "cataract-biometry-page-group");
      const numbers = el("div", undefined, "cataract-biometry-page-numbers");
      group.append(el("legend", `勾選要擷取的頁碼（共 ${count} 頁）`), numbers);
      for (let page = 1; page <= count; page++) {
        const input = el("input");
        input.type = "checkbox";
        input.setAttribute("aria-label", `第 ${page} 頁`);
        input.addEventListener("change", () => {
          const pages = row.chosen.get(key) || new Set();
          if (input.checked) pages.add(page);
          else pages.delete(page);
          if (pages.size) row.chosen.set(key, pages);
          else row.chosen.delete(key);
          renderSelection();
        });
        const label = el("label", undefined, "check-label");
        label.append(input, el("span", String(page)));
        numbers.append(label);
        row.inputs.set(page, input);
      }
      if (row === single) {
        const label = el("label", undefined, "check-label");
        row.whole = el("input");
        row.whole.type = "checkbox";
        row.whole.addEventListener("change", () => {
          if (row.whole.checked) row.chosen.set(key, null);
          else row.chosen.delete(key);
          renderSelection();
        });
        label.append(row.whole, el("span", "整份 PDF"));
        row.pages.replaceChildren(label, group);
      } else {
        const whole = button("選取整份 PDF", () => {
          selected.set(key, null);
          renderSelection();
        }, "quiet-button");
        row.pages.replaceChildren(group, whole);
      }
      renderSelection();
    }

    async function loadPages(doc, row, key) {
      const stillCurrent = () => attached() && (row === single || rows.get(key) === row);
      if (!stillCurrent() || row.inputs.size || row.loading) return;
      row.loading = true;
      const waiting = el("p", "正在讀取 PDF 頁數…", "small muted");
      waiting.setAttribute("role", "status");
      row.pages.replaceChildren(waiting);
      try {
        const pages = await readPages(doc, stillCurrent);
        if (pages && stillCurrent()) renderPages(row, key, pages.count);
      } catch (failure) {
        if (stillCurrent()) {
          waiting.textContent = failure.message || "無法讀取此 PDF 的頁數。";
          waiting.className = "small form-error";
          row.pages.append(button("重讀頁數", () => void loadPages(doc, row, key), "quiet-button"));
        }
      } finally {
        row.loading = false;
      }
    }

    function chooseDocument(doc) {
      if (!attached() || !doc?.id || readonly || !canStart) return;
      if (active.has(job?.state)) return open();
      if (busy()) return;
      const key = keyOf(doc);
      const item = documents.get(key) || doc;
      const title = [item.date, item.label || item.name || "PDF"].filter(Boolean).join(" · ");
      // Keep the current attachment and its page selection independent of the batch.
      single = {doc, key, title, chosen: new Map([[key, null]]), inputs: new Map(), pages: singlePages};
      open();
      if (detachWorkspace) void loadPages(doc, single, key);
    }

    function documentRow(doc, key) {
      const row = {inputs: new Map(), loading: false, chosen: selected};
      row.element = el("div", undefined, "cataract-biometry-document");
      row.check = el("input");
      row.check.type = "checkbox";
      row.check.addEventListener("change", () => {
        if (rows.get(key) !== row || !attached()) return;
        if (row.check.checked) selected.set(key, null);
        else selected.delete(key);
        renderSelection();
      });
      const title = [doc.date, doc.label || doc.name || "PDF"].filter(Boolean).join(" · ");
      row.text = title.toLocaleLowerCase();
      const label = el("label", undefined, "check-label");
      label.append(row.check, el("span", title));
      row.caption = el("span", undefined, "small muted");
      row.toggle = button("指定頁面", () => {
        row.pages.hidden = !row.pages.hidden;
        row.toggle.setAttribute("aria-expanded", String(!row.pages.hidden));
        if (!row.pages.hidden) void loadPages(documents.get(key), row, key);
      }, "quiet-button");
      row.pages = el("div", undefined, "cataract-biometry-pages");
      row.pages.id = `${id}-pages-${++nextRow}`;
      row.pages.hidden = true;
      row.toggle.setAttribute("aria-controls", row.pages.id);
      row.toggle.setAttribute("aria-expanded", "false");
      row.toggle.setAttribute("aria-label", `${title}，指定頁面`);
      const line = el("div", undefined, "cataract-biometry-document-line");
      const info = el("div", undefined, "cataract-biometry-document-info");
      info.append(label, row.caption);
      line.append(info, row.toggle);
      row.element.append(line, row.pages);
      return row;
    }

    function setDocuments(items, {allowAll: all = true} = {}) {
      allowAll = all;
      if (!allowAll && mode.value === "all") mode.value = "selected";
      const nextDocuments = new Map(items.map(doc => [keyOf(doc), doc]));
      if (single) {
        const next = nextDocuments.get(single.key);
        if ((!next && documents.has(single.key)) || (next?.digest && next.digest !== single.doc.digest)) dismiss();
      }
      for (const key of rows.keys()) {
        if (!nextDocuments.has(key)) {
          selected.delete(key);
          pageCounts.delete(key);
        }
      }
      const nextRows = new Map();
      for (const [key, doc] of nextDocuments) {
        const prior = documents.get(key);
        const previousDigest = prior?.digest || pageCounts.get(key)?.digest;
        const sameFile = prior && (prior.digest === doc.digest || previousDigest === doc.digest);
        if (prior && !sameFile) {
          pageCounts.delete(key);
          if (selected.get(key)) selected.delete(key);
        }
        const unchanged = sameFile && prior.label === doc.label &&
          prior.name === doc.name && prior.date === doc.date;
        nextRows.set(key, unchanged ? rows.get(key) : documentRow(doc, key));
      }
      for (const [key, row] of rows) if (nextRows.get(key) !== row) row.element.remove();
      documents = nextDocuments;
      rows = nextRows;
      let index = 0;
      for (const {element} of rows.values()) {
        const before = catalog.children[index++] || null;
        if (before !== element) catalog.insertBefore(element, before);
      }
      renderSelection();
      schedule();
    }

    function clear() {
      revision++;
      clearTimeout(timer);
      timer = 0;
      dismiss();
      acceptJob(null);
      error = "";
      checking = starting = statusKnown = false;
      search.value = "";
      mode.value = "selected";
      selected.clear();
      pageCounts.clear();
      localDocuments.clear();
      captures.clear();
      setDocuments([], {allowAll: false});
      renderStatus();
    }

    const reviewDraft = jobId => jobId && jobId === job?.job_id ? draft : null;
    return {element, setDocuments, readPages, startDocument, chooseDocument, openDocument: result => open(result, false),
      subscribe, subscribeDocument, reloadDocument,
      reviewOptions, reviewDraft, dismiss, clear};
  }

  return {create, flushAll, hasUnsaved: () => unsaved.size > 0};
})();
