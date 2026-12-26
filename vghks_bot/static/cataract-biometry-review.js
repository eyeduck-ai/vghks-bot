"use strict";

window.CataractBiometryReview = (() => {
  const labels = {biometry: "biometry", iol: "IOL data", all: "All"};
  const eyes = ["OD", "OS"];
  const measurements = [
    ["AL 眼軸長", "al"], ["ACD 前房深度", "acd"], ["LT 水晶體厚度", "lt"],
    ["WTW 角膜水平直徑", "wtw"], ["平均角膜屈光度", "mean_k"],
    ["散光度數", "corneal_astigmatism"], ["散光軸度", "corneal_astigmatism_axis"],
    ...["k1", "k2", "tk1", "tk2"].flatMap(key => [
      [`${key.toUpperCase()} 屈光度`, key, "power"], [`${key.toUpperCase()} 軸度`, key, "axis"]]),
    ["CCT 中央角膜厚度", "cct"], ["瞳孔直徑", "pupil"]];
  const measurementKeys = new Set(measurements.flatMap(([, ...path]) => [path[0], path.join("_")]));
  const rowFields = [["水晶體度數", "iol_power", "D"], ["預測屈光度", "predicted_refraction", "D"],
    ["散光水晶體度數", "toric_power", "D"], ["軸度", "axis", "°"]];
  const units = {um: "µm", degree: "°"};
  const has = (category, kind) => category === kind || category === "all";
  let nextId = 0;

  function finiteValue(text) {
    const normalized = text.normalize("NFKC").trim().replaceAll("−", "-");
    if (!normalized) return null;
    return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(normalized) && Number.isFinite(Number(normalized))
      ? Number(normalized) : undefined;
  }

  function field(path, label, value, options = {}) {
    return {path, key: path.join("."), label, value: value ?? null, kind: path[0] === "eyes" ? "biometry" : "iol",
      type: "number", unit: "", warning: "", page: null, ...options};
  }

  function measurementWarning(result, evidence) {
    const status = result.status || result.data_status;
    if (status === "conflict" || result.data_status === "conflict") return "辨識結果不一致";
    if (["error", "unreadable"].includes(status) || result.data_status === "unreadable") return "來源數值無法辨識";
    const low = typeof evidence?.confidence === "number" && evidence.confidence >= 0 && evidence.confidence < 0.8 &&
      /^0\.\.1(?:\s|$)/.test(evidence.confidence_scale || "");
    if (low) return "辨識信心偏低";
    if (result.candidate_value != null && result.verification_status !== "cross_checked" && result.status !== "verified")
      return "辨識值待核對";
    return "";
  }

  function model(doc, capture) {
    const data = doc.data || {};
    const bio = !data.eyes || !has(capture, "biometry") ? [] : measurements.map(([label, ...path]) => ({label,
      items: eyes.map(eye => {
        const result = path.reduce((parent, key) => parent?.[key], data.eyes[eye]) || {};
        const evidence = doc.review?.eyes?.[eye]?.[path.join("_")];
        return field(["eyes", eye, ...path], `${eye} ${label}`, result.value ?? result.candidate_value,
          {unit: units[result.unit] || result.unit || "", page: evidence?.pages?.[0], bbox: evidence?.bbox,
            warning: measurementWarning(result, evidence)});
      })}));
    const tables = !has(capture, "iol") ? [] : (data.iol_calculations || []).map((table, index) => {
      const path = ["iol_calculations", index];
      const flags = new Set(table.flags || []);
      const eyeChoices = [["", "未辨識"], ["OD", "OD"], ["OS", "OS"]];
      const lensChoices = [["unknown", "未辨識"], ["non_toric", "非散光"], ["toric", "散光"]];
      const keratometryChoices = [["unknown", "未辨識"], ["K", "K"], ["TK", "TK"]];
      const general = [
        field([...path, "eye"], "眼別", table.eye, {choices: eyeChoices, type: "text", warning: flags.has("eye_unresolved") ? "眼別無法辨識" : ""}),
        field([...path, "lens_model"], "水晶體型號", table.lens_model, {type: "text"}),
        field([...path, "formula"], "公式", table.formula, {type: "text"}),
        field([...path, "lens_type"], "水晶體類型", table.lens_type, {choices: lensChoices, type: "text"}),
        field([...path, "keratometry_source"], "角膜屈光度來源", table.keratometry_source, {choices: keratometryChoices, type: "text"}),
        field([...path, "target_refraction"], "目標屈光度", table.target_refraction,
          {unit: "D", warning: flags.has("target_refraction_unreadable") ? "來源數值無法辨識" : ""})];
      const constants = (table.constants || []).map((constant, number) =>
        field([...path, "constants", number, "value"], constant.name, constant.value, {type: "text"}));
      const rows = (table.rows || []).map((row, number) => ({row, items: rowFields.map(([label, key, unit]) =>
        field([...path, "rows", number, key], `第 ${number + 1} 列 ${label}`, row[key], {
          unit, warning: (row.flags || []).includes(`${key}_unreadable`) ? "來源數值無法辨識" :
            key === "axis" && (row.flags || []).includes("axis_out_of_range") ? "來源軸度超出解析範圍" : ""
        }))}));
      const evidence = doc.review?.iol_calculations?.[index];
      const source = evidence?.table_id === table.table_id && evidence?.page_number === table.page_number ? evidence : null;
      function locate(item, region) {
        item.page = table.page_number;
        item.bbox = region?.bbox;
      }
      general.forEach(item => locate(item, source));
      constants.forEach((item, i) => locate(item, source?.constants?.[i]));
      rows.forEach(({items}, i) => items.forEach(item => locate(item, source?.rows?.[i])));
      return {table, general, constants, rows};
    });
    return {doc, bio, tables, items: [...bio.flatMap(row => row.items), ...tables.flatMap(table =>
      [...table.general, ...table.constants, ...table.rows.flatMap(row => row.items)])]};
  }

  function setValue(record, path, value) {
    const parent = path.slice(0, -1).reduce((current, key, index) =>
      current[key] ??= typeof path[index + 1] === "number" ? [] : {}, record);
    parent[path.at(-1)] = value;
  }

  const iolIssue = issue => issue.code?.startsWith("iol_") || issue.code === "invalid_iol_cell";
  const biometryIssue = issue => !iolIssue(issue) && (measurementKeys.has(issue.field) ||
    ["no_biometry", "unpaired_keratometry"].includes(issue.code));

  function filteredData(source, category) {
    const data = {...source};
    if (!has(category, "iol")) {
      delete data.iol_calculations;
      if (data.issues) data.issues = data.issues.filter(issue => !iolIssue(issue));
    }
    if (!has(category, "biometry")) {
      for (const key of ["eyes", "completeness", "verification_state"]) delete data[key];
      if (data.issues) data.issues = data.issues.filter(issue => !biometryIssue(issue));
      if (data.metadata) {
        data.metadata = {...data.metadata};
        delete data.metadata.merge_policy_version;
        delete data.metadata.source_state_counts;
      }
    }
    // Older stored results may include provider-level observations for both categories.
    if (category !== "all" && data.runs) data.runs = data.runs.map(sourceRun => {
      const run = {...sourceRun};
      if (category === "biometry") delete run.iol_calculations;
      else delete run.observations;
      if (run.issues) run.issues = run.issues.filter(category === "biometry" ? issue => !iolIssue(issue) : issue => !biometryIssue(issue));
      return run;
    });
    return data;
  }

  function identityIssue(data, mrn) {
    const field = data?.patient_id;
    if (field?.status === "conflict" || field?.data_status === "conflict" ||
        data?.issues?.some(issue => issue.code === "multiple_sessions")) {
      return "報告中的病歷號或量測日期有衝突";
    }
    const reported = String(field?.value ?? field?.candidate_value ?? "").trim();
    return reported && reported !== mrn ? `病歷號不符（報告 ${reported}）` : "";
  }

  function create({result, mrn, draft = new Map(), documentIndex = 0, onPageChange = () => {}, current = () => true,
    readonly = false, onDraftChange, retryDraft, useSavedDraft}) {
    const capture = ["biometry", "iol"].includes(result.category) ? result.category : "all";
    const kinds = ["biometry", "iol"].filter(kind => has(capture, kind));
    const records = (result.documents || []).map(doc => model(doc, capture));
    const identityIssues = records.map(record => identityIssue(record.doc.data, mrn));
    const states = records.map((_, index) => {
      if (!draft.has(index)) draft.set(index, {edits: new Map(), confirmed: false});
      return draft.get(index);
    });
    const baseId = `biometry-review-${++nextId}`;
    let index = -1, view = kinds[0], recoveryIndex = -1;
    const element = el("section", undefined, "cataract-biometry-review");
    element.setAttribute("aria-label", "核對擷取結果");
    const tabs = el("div", undefined, "cataract-biometry-review-tabs");
    tabs.setAttribute("role", "group");
    tabs.setAttribute("aria-label", "核對資料類型");
    const body = el("div", undefined, "cataract-biometry-review-fields");
    body.tabIndex = 0;
    body.setAttribute("role", "region");
    body.setAttribute("aria-label", "擷取資料欄位");
    const footer = el("footer", undefined, "cataract-biometry-review-footer");
    const options = el("select");
    options.setAttribute("aria-label", "JSON 輸出範圍");
    for (const kind of capture === "all" ? ["all", ...kinds] : kinds) {
      const option = el("option", labels[kind]);
      option.value = kind;
      options.append(option);
    }
    options.value = capture;
    options.addEventListener("change", updateFooter);
    const copy = button("複製 JSON", () => void exportResult(true), "primary");
    const save = button("下載 JSON", () => void exportResult(false), "quiet-button");
    const controls = el("div", undefined, "cataract-biometry-review-actions");
    controls.append(options, copy, save);
    const identity = el("p", undefined, "cataract-biometry-identity");
    identity.setAttribute("role", "alert");
    const status = el("p", undefined, "small muted");
    status.setAttribute("role", "status");
    const storage = el("p", undefined, "small muted");
    storage.setAttribute("role", "status");
    const recovery = button("重試儲存", recoverDraft, "quiet-button");
    recovery.hidden = storage.hidden = true;
    footer.append(identity, controls, status, storage, recovery);
    element.append(tabs, body, footer);

    const available = (record, category = capture) => !!record?.items.some(item =>
      has(category, item.kind) && (item.value != null || item.warning));
    const included = (record, i) => available(record, options.value) || record.items.some(item =>
      has(options.value, item.kind) && states[i].edits.get(item.key)?.value != null);
    const valueOf = (state, item) => state.edits.has(item.key) ? state.edits.get(item.key).value : item.value;
    const labelText = item => [item.label, item.unit && `(${item.unit})`].filter(Boolean).join(" ");
    const pageLabel = page => `第 ${page} 頁`;
    const blocked = state => ["changed", "conflict"].includes(state?.storage);

    function identityWarning() {
      // Batch export does not require opening every report.
      const flagged = identityIssues.flatMap((issue, i) =>
        issue && (i === index || included(records[i], i)) ? [i] : []);
      if (!mrn || !flagged.length) return "";
      const focus = identityIssues[index] ? index : flagged[0];
      const prefix = records.length > 1 ? `第 ${focus + 1} 份` : "";
      const others = flagged.filter(i => i !== focus).map(i => i + 1);
      const more = others.length > 3 ? `另有 ${others.length} 份待核對。` :
        others.length ? `另請核對第 ${others.join("、")} 份。` : "";
      return `${prefix}${identityIssues[focus]}。請核對原圖，JSON 採用主程式病歷號 ${mrn}。${more}`;
    }

    function updateFooter() {
      const invalid = states.findIndex(state => [...state.edits.values()].some(edit => edit.value === undefined));
      const count = records.filter(included).length;
      options.disabled = options.options.length <= 1;
      const unsaved = states.findIndex(state => state.storage && state.storage !== "saved");
      copy.disabled = save.disabled = !mrn || !count || invalid >= 0 || unsaved >= 0;
      const message = !mrn ? "請重新選取病人。" : invalid >= 0 ? `請修正第 ${invalid + 1} 份文件的數值格式。` : count
        ? `輸出 ${count} 份${count < records.length ? `，略過 ${records.length - count} 份無此資料的文件` : ""}`
        : "所選範圍沒有可輸出的資料。";
      if (status.textContent !== message) status.textContent = message;
      const alert = identityWarning();
      if (identity.textContent !== alert) identity.textContent = alert;
      identity.hidden = !alert;
      recoveryIndex = unsaved >= 0 ? unsaved : index;
      const pending = states[recoveryIndex];
      const label = pending?.storage === "saving" ? "正在儲存核對資料…" : pending?.storage === "error"
        ? `未能儲存核對資料。${pending.storageError}` : pending?.storage === "changed"
          ? "原始 PDF 或擷取結果已變更，請重新開啟 PDF 核對。" : pending?.storage === "conflict"
            ? "此核對資料已由另一個畫面更新。可採用本機已儲存的版本。" : pending?.storage === "saved"
              ? "已儲存於本機。" : "";
      const storageMessage = label && recoveryIndex !== index ? `第 ${recoveryIndex + 1} 份：${label}` : label;
      if (storage.textContent !== storageMessage) storage.textContent = storageMessage;
      storage.hidden = !label;
      storage.classList.toggle("form-error", ["changed", "conflict", "error"].includes(pending?.storage));
      recovery.hidden = !["conflict", "error"].includes(pending?.storage);
      recovery.textContent = pending?.storage === "conflict" ? "採用本機版本" : "重試儲存";
    }

    function draftChanged(position) {
      const state = states[position];
      const promise = onDraftChange?.(position, state);
      updateFooter();
      if (promise) void promise.then(() => {
        if (!current()) return;
        if (position === index && blocked(state)) refresh();
        else updateFooter();
      });
    }

    async function recoverDraft() {
      if (!current() || recovery.hidden) return;
      const target = recoveryIndex;
      if (states[target]?.storage === "conflict") useSavedDraft?.(target);
      else {
        const saving = retryDraft?.(target);
        updateFooter();
        await saving;
      }
      if (current()) refresh();
    }

    function pageButton(page) {
      return button(pageLabel(page), () => current() && onPageChange(page), "cataract-biometry-review-page quiet-button");
    }

    function inputFor(item, state, {compact = false, label = labelText(item)} = {}) {
      const box = el("div", undefined, "cataract-biometry-review-field");
      const input = el(item.choices ? "select" : "input");
      if (item.choices) input.disabled = readonly || blocked(state);
      else input.readOnly = readonly || blocked(state);
      const raw = state.edits.get(item.key)?.raw ?? String(item.value ?? "");
      const warning = el("span", undefined, "cataract-biometry-review-warning");
      warning.id = `${baseId}-${item.key.replaceAll(".", "-")}-warning`;
      input.setAttribute("aria-label", labelText(item));
      if (item.choices) {
        for (const [value, label] of item.choices) {
          const option = el("option", label);
          option.value = value;
          input.append(option);
        }
      } else {
        input.type = "text";
        input.inputMode = item.type === "number" ? "decimal" : "text";
        input.autocomplete = "off";
      }
      input.value = raw;
      if (!compact) box.append(el("span", label, "cataract-biometry-review-label"));
      box.append(input, warning);
      const locate = () => {
        if (current()) onPageChange(item.page, item.bbox, item.page ? item.label : "無來源頁碼");
      };
      input.addEventListener("focus", locate);
      input.addEventListener("click", locate);
      function renderWarning() {
        const edit = state.edits.get(item.key);
        const invalid = edit && edit.value === undefined;
        const text = invalid ? "請輸入數值" : edit ? "已手動修正" : item.warning;
        warning.textContent = text || "";
        warning.hidden = !text;
        input.classList.toggle("review-attention", Boolean(invalid || !edit && item.warning));
        warning.classList.toggle("is-attention", Boolean(invalid || !edit && item.warning));
        if (text) input.setAttribute("aria-describedby", warning.id); else input.removeAttribute("aria-describedby");
        if (invalid) input.setAttribute("aria-invalid", "true"); else input.removeAttribute("aria-invalid");
      }
      function edit() {
        if (!current() || input.disabled || input.readOnly || blocked(state)) return;
        const value = item.type === "number" ? finiteValue(input.value) : input.value.trim() || null;
        if (value === item.value) state.edits.delete(item.key);
        else state.edits.set(item.key, {raw: input.value, value});
        state.confirmed = false;
        renderWarning();
        draftChanged(index);
      }
      input.addEventListener(item.choices ? "change" : "input", edit);
      renderWarning();
      return box;
    }

    function renderBiometry(record, state) {
      if (!record.bio.length) return el("p", "這份文件沒有 biometry 資料。", "small muted");
      const table = el("table", undefined, "cataract-biometry-review-measurements");
      const head = el("thead"), header = el("tr"), rows = el("tbody");
      table.append(el("caption", "雙眼生物測量", "sr-only"));
      for (const label of ["測量項目", "右眼 OD", "左眼 OS"]) {
        const cell = el("th", label);
        cell.scope = "col";
        header.append(cell);
      }
      head.append(header);
      for (const row of record.bio) {
        const line = el("tr"), unit = row.items.find(item => item.unit)?.unit;
        const title = el("th", [row.label, unit && `(${unit})`].filter(Boolean).join(" "));
        title.scope = "row";
        line.append(title);
        for (const item of row.items) {
          const cell = el("td");
          cell.append(inputFor(item, state, {compact: true}));
          line.append(cell);
        }
        rows.append(line);
      }
      table.append(head, rows);
      return table;
    }

    function renderIol(record, state) {
      const section = el("div", undefined, "cataract-biometry-review-iol");
      if (!record.tables.length) section.append(el("p", "這份文件沒有 IOL data。", "small muted"));
      for (const [number, model] of record.tables.entries()) {
        const group = el("section", undefined, "cataract-biometry-review-table");
        const title = el("div", undefined, "cataract-biometry-review-source");
        title.append(el("h4", [model.table.eye, model.table.lens_model || `水晶體度數表 ${number + 1}`].filter(Boolean).join(" · ")));
        if (model.table.page_number) title.append(pageButton(model.table.page_number));
        group.append(title);
        if (model.table.verification_status !== "cross_checked") group.append(el("p", "此表為原報告的辨識結果，請對照來源核對。", "small muted"));
        const fields = el("div", undefined, "cataract-biometry-review-grid");
        fields.append(...model.general.map(item => inputFor(item, state)));
        group.append(fields);
        if (model.constants.length) {
          const constants = el("details"), grid = el("div", undefined, "cataract-biometry-review-grid");
          constants.append(el("summary", "公式常數"), grid);
          grid.append(...model.constants.map(item => inputFor(item, state)));
          group.append(constants);
        }
        for (const [position, row] of model.rows.entries()) {
          const rowGroup = el("fieldset", undefined, "cataract-biometry-review-row");
          const sourceLabels = [row.row.row_kind === "emmetropia" ? "正視預測" : "", row.row.selection === "marked" ? "原報告選取標記" : "",
            row.row.highlight_status === "highlighted" ? "原報告重點標示" : ""].filter(Boolean);
          rowGroup.append(el("legend", [`第 ${position + 1} 列`, ...sourceLabels].join(" · ")));
          const grid = el("div", undefined, "cataract-biometry-review-grid");
          grid.append(...row.items.map(item => inputFor(item, state, {label: labelText(item).replace(/^第 \d+ 列 /, "")})));
          rowGroup.append(grid);
          group.append(rowGroup);
        }
        section.append(group);
      }
      return section;
    }

    function renderFields() {
      const record = records[index];
      for (const tab of tabs.children) if (tab.dataset.kind) tab.setAttribute("aria-pressed", String(tab.dataset.kind === view));
      body.scrollTop = 0;
      if (!available(record)) {
        const message = record?.doc.pages?.length
          ? "所選頁面沒有可用的擷取資料。請確認報告版型，或改選其他頁面再擷取。"
          : "這份文件沒有可用的擷取資料。";
        body.replaceChildren(el("p", record?.doc.error || message, "small muted"));
        return;
      }
      const fields = view === "biometry" ? renderBiometry(record, states[index]) : renderIol(record, states[index]);
      const uncertain = record.doc.data?.issues?.some(issue => issue.code === "report_template_unconfirmed");
      if (uncertain) {
        const warning = el("p", "無法確認報告版型，請對照原圖核對眼別及數值。", "cataract-biometry-review-warning is-attention");
        body.replaceChildren(warning, fields);
      } else body.replaceChildren(fields);
    }

    function setDocument(next) {
      if (!Number.isSafeInteger(next) || next < 0 || next >= records.length || next === index) return;
      index = next;
      if (!available(records[index], view)) view = kinds.find(kind => available(records[index], kind)) || kinds[0];
      refresh();
    }

    function refresh() {
      renderFields();
      updateFooter();
    }

    function switchView(kind) {
      if (!current() || view === kind) return;
      view = kind;
      renderFields();
      // Clear any highlight from the other tab before the user selects a field.
      const record = records[index];
      const page = kind === "iol" ? record?.tables[0]?.table.page_number :
        record?.items.find(item => item.kind === kind && item.page)?.page;
      onPageChange(page);
    }

    for (const kind of kinds) {
      const tab = button(labels[kind], () => switchView(kind), "quiet-button");
      tab.dataset.kind = kind;
      tabs.append(tab);
    }
    if (kinds.length === 1) tabs.replaceChildren(el("h2", labels[kinds[0]]));

    function reviewedDocument(record, position, category) {
      const {doc} = record, state = states[position];
      const {data, ...identity} = doc;
      delete identity.review;
      delete identity.capture_id;
      delete identity.saved_review;
      const review = {confirmed: state.confirmed};
      if (has(category, "iol")) review.iol_calculations = record.tables.map(({table}) => ({
        table_id: table.table_id, page_number: table.page_number,
        constants: (table.constants || []).map(({name}) => ({name})),
        rows: (table.rows || []).map(({row_kind, selection, highlight_status}) => ({row_kind, selection, highlight_status}))
      }));
      for (const item of record.items)
        if (has(category, item.kind)) setValue(review, item.path, valueOf(state, item));
      return {...identity, data: filteredData(data, category), review};
    }

    async function exportResult(toClipboard) {
      if (!current()) return;
      updateFooter();
      if (copy.disabled) return;
      const category = options.value;
      const omitted = records.filter((record, i) => !included(record, i)).map(({doc}) => ({
        id: doc.id, date: doc.date, label: doc.label, pages: doc.pages, error: doc.error || "無擷取資料。"
      }));
      const documents = records.flatMap((record, position) => included(record, position)
        ? [reviewedDocument(record, position, category)] : []);
      const scope = {source: result.source, mrn};
      const json = JSON.stringify(window.CataractBiometryExchange.exportResult(scope, documents, category, omitted), null, 2);
      if (!toClipboard) {
        download(`vghks-biometry-${result.source}-${category}.json`, json, "application/json;charset=utf-8");
        status.textContent = "已下載 JSON。";
        return;
      }
      try {
        await navigator.clipboard.writeText(json);
        if (current() && element.isConnected) status.textContent = "已複製 JSON。";
      } catch (_) {
        if (current() && element.isConnected) status.textContent = "無法存取剪貼簿，可使用下載 JSON。";
      }
    }

    if (records.length) setDocument(Number.isSafeInteger(documentIndex) && records[documentIndex] ? documentIndex : 0);
    else refresh();
    return {element, setDocument, refresh};
  }

  return {create, labels};
})();
