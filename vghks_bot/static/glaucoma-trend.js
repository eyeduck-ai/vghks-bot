"use strict";

// One UTC calendar axis for measurements, performed exams and prescription coverage.
window.GlaucomaTrend = (() => {
  const dayNumber = iso => Date.parse(iso) / 86400000;
  const eyes = ["OD", "OS"];
  const label = {oct:"OCT", vf:"VF", color:"Color", pachometry:"Pachometry"};
  const rnflLabels = {RNFL:"平均","RNFL Superior":"上方","RNFL Inferior":"下方"};
  const rnflNames = Object.keys(rnflLabels);
  const differenceSide = "OD−OS", differenceToggle = "雙眼差值 OD−OS";
  const reportUnits = {...Object.fromEntries(rnflNames.map(name=>[name,"µm"])), MD:"dB", PSD:"dB", VFI:"%", Fovea:"dB"};
  const reportNames = Object.keys(reportUnits);
  const reportToggles = [...reportNames,differenceToggle];
  const metricUnit = m => m.value==="Off" ? "" : reportUnits[m.name];
  const signed = n => (n>0 ? "+" : "")+n;
  const metricValue = m => m.eye===differenceSide ? signed(m.value) : String(m.value);
  const metricText = m => [m.eye,m.name,metricValue(m),metricUnit(m)].filter(v=>v!=="").join(" ");
  function reportMetrics(report, file, eye = "OU") {
    const kind = report.kind;
    return (file.capture?.metrics || []).filter(m => eyes.includes(m.eye) && (eye === "OU" || eye === m.eye) &&
      reportNames.includes(m.name) && kind === (rnflNames.includes(m.name) ? "oct" : "vf") &&
      m.unit === reportUnits[m.name] && (Number.isFinite(m.value) ||
        (m.name === "Fovea" && (m.value === "Off" || m.value === "<0"))));
  }
  // Pair one filtered attachment at a time, before collapsing observations by date.
  // A difference is a view of two readings, never an editable or persisted observation.
  function withDifferences(metrics) {
    const groups = new Map();
    for (const m of metrics) {
      if (!rnflNames.includes(m.name) || !Number.isSafeInteger(m.page) || m.page<1) continue;
      const key = m.page+":"+m.name;
      if (!groups.has(key)) groups.set(key,[]);
      groups.get(key).push(m);
    }
    const result = [...metrics];
    for (const pair of groups.values()) {
      if (pair.length!==2 || !pair.every(m=>Number.isInteger(m.value) && m.value>=1 && m.value<=999)) continue;
      const od = pair.find(m=>m.eye==="OD"), os = pair.find(m=>m.eye==="OS");
      if (od && os) result.push({eye:differenceSide,name:od.name,unit:od.unit,page:od.page,
        value:od.value-os.value,verified:!!(od.verified && os.verified),source:od});
    }
    return result;
  }
  const procedures = {iridotomy:"Iridotomy", trabeculectomy:"Trabeculectomy", other:"其他手術"};
  function eventLabel(item) {
    const source = item.manual ? "手動" : item.source === "order" ? "醫囑" : item.source === "surgery" ? "手術紀錄" : "";
    return [source, item.label || procedures[item.kind], eyeLabel(item.eye)].filter(Boolean).join(" · ");
  }
  const classes = new Map([
    ["prostaglandin","Prostaglandin"], ["beta","β-blocker"], ["alpha","α-agonist"],
    ["cai","CAI"], ["hyperosmotic","高滲透壓藥物"], ["other","其他"]
  ]);
  const classOrder = [...classes.keys()];
  const classKeys = m => m.mechanisms?.length ? m.mechanisms.filter(key => classes.has(key)) : ["other"];
  // An eye does not apply to a systemic drug. Keep unknown eye-drop routes distinct.
  const routeLabel = (m, unknown = "眼別未明") =>
    m.oral ? "口服" : m.mechanisms?.includes("hyperosmotic") ? "" : m.eye || unknown;
  const classLabel = (key, m) => key !== "other" ? classes.get(key) :
    m.drug === "Eybelis" ? "其他 · EP2" : m.drug === "Pilocarpine" ? "其他 · 縮瞳劑" : "其他";
  function badges(m) {
    const group = el("span", "g-classes");
    for (const key of classKeys(m)) {
      const tag = el("span", "g-class", classLabel(key,m));
      tag.dataset.mechanism = key;
      group.append(tag);
    }
    return group;
  }
  function rxTitle(m, dateLabel = String, soap = true) {
    const names = classKeys(m).map((key,i) => [classLabel(key,m),m.ingredients?.[i]].filter(Boolean).join(" · "));
    return [m.name !== m.drug && m.name, rxLabel(m), ...names, period(m,dateLabel), m.estimated && "慢箋期數依期限與每期天數推估",
      m.oral && "口服藥用途請核對病歷", !m.manual && soap && "查看" + (m.date ? " " + dateLabel(m.date) : "") + " SOAP"]
      .filter(Boolean).join("\n");
  }
  function compareDrugs(a,b) {
    const left = classKeys(a), right = classKeys(b);
    return classOrder.indexOf(left[0]) - classOrder.indexOf(right[0]) ||
      classOrder.indexOf(left[1]) - classOrder.indexOf(right[1]) || a.drug.localeCompare(b.drug);
  }
  const eyeLabel = eye => eye || "眼別未明";
  const secondary = exam => exam === "IOP-recheck" || exam === "VAcC";
  // A same-visit +1 keeps its dates on the chronic item. Both source rows remain in SOAP.
  const issued = medications => medications.filter(m => !m.supplement);
  const rxTag = m => !m.chronic ? "" :
    (m.months ? m.months + "M" : "慢箋") + (m.double ? "X2" : m.extra ? "+1" : "");
  const rxLabel = m => [m.manual && "手動", m.drug, routeLabel(m), m.frequency, rxTag(m)].filter(Boolean).join(" · ");
  function period(m, dateLabel) {
    const dates = item => dateLabel(item.start) + (item.end ? " 至 " + dateLabel(item.end) : " 開立，天數未明");
    return dates(m) + (m.extra ? " · 加開 " + dates(m.extra) : "");
  }
  const intersects = (m, date) => m.start <= date && date <= (m.end || m.start);
  // Join the paint layer only. Never infer coverage for a gap, an unresolved
  // route or a missing end date. A nested refill cannot shorten a longer course.
  function prescriptionTracks(items, x) {
    const latest = new Map(), runs = [], tracks = [];
    for (const item of [...items].sort((a,b) => a.m.start.localeCompare(b.m.start))) {
      const {m} = item, route = routeLabel(m,"");
      const previous = latest.get(route);
      if (m.end && previous && dayNumber(m.start) - dayNumber(previous.end) <= 7) {
        previous.items.push(item);
        if (m.end > previous.end) previous.end = m.end;
        previous.right = Math.max(previous.right,x(item.end));
      } else {
        const run = {items:[item], end:m.end, left:x(item.day.date), right:x(item.end)};
        runs.push(run);
        if (route && m.end) latest.set(route,run);
      }
    }
    for (const run of runs) {
      let track = tracks.find(row => row.at(-1).limit <= run.left);
      if (!track) tracks.push(track = []);
      run.limit = Math.max(run.left+12, run.right+2);
      track.push(run);
    }
    return tracks;
  }
  // Adjacent hit regions share an edge at the next issue date. Reserve some
  // space even for same-day starts and intervals clipped by the date filter.
  function targets({items,left,right}, x) {
    // A one-day filter can clip several overlapping intervals to the same
    // pixel. Divide the usual hit padding so each remains independently usable.
    if (items.length > 1 && left === right) {left -= 6; right += 6;}
    const min = Math.min(10, (right-left) / items.length);
    return items.map(({m,day,end},i) => {
      const next = items[i+1], room = right - (items.length-i-1)*min;
      const boundary = next ? x(next.day.date) : right;
      const edge = Math.min(room, Math.max(left+min, (boundary + Math.min(boundary,x(end)))/2));
      const hit = {day, m, left, right:next ? edge : right};
      left = edge;
      return hit;
    });
  }
  const examName = m => (m.exam === "Va" ? "VA" : m.exam) + (m.correction === "glasses" ? " · 戴鏡" : "");
  const originState = m => m.origin && (m.origin.metric.verified ? "已核對" : "待核對");
  const rawText = m => [eyeLabel(m.side), examName(m), m.raw, m.unit, originState(m),
    (m.origin?.file.page || m.origin?.file.mime === "application/pdf") && "· 第 "+m.origin.metric.page+" 頁"
  ].filter(Boolean).join(" ");
  const groupOf = m => m.origin ? m.exam : m.exam.startsWith("IOP") ? "IOP" : "VA";
  function el(tag, cls, ...children) {
    const node = document.createElement(tag);
    node.className = cls;
    node.append(...children);
    return node;
  }
  function box(cls, ...children) { return el("div", cls, ...children); }
  function button(text, title, action) {
    const control = el("button", "", text);
    control.type = "button";
    control.title = title;
    control.setAttribute("aria-label", title);
    control.onclick = action;
    return control;
  }
  function svg(tag, attrs, text) {
    const node = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [key, value] of Object.entries(attrs)) node.setAttribute(key, value);
    if (text != null) node.textContent = text;
    return node;
  }

  // As in IVI, qualitative VA, limits, and unknown laterality retain their source text.
  function reading(m) {
    const value = {...m, numeric:null};
    if (!eyes.includes(m.side)) return value;
    const raw = String(m.raw).normalize("NFKC").trim();
    if (m.exam.startsWith("IOP")) {
      if (m.unit && !/^mm\s*hg$/i.test(m.unit.trim())) return value;
      const match = /^(\d+(?:\.\d+)?)\s*mm\s*hg$/i.exec(raw);
      const n = match ? +match[1] : m.value;
      if (Number.isFinite(n) && n >= 0 && n < Number.MAX_SAFE_INTEGER) value.numeric = n;
    } else {
      if (m.unit && !/^(?:decimal|snellen|小數視力|小數)$/i.test(m.unit.trim())) return value;
      const text = raw.replace(/\s+c\s+glasses$/i, "");
      const fraction = /^(20|6|3)\s*\/\s*(\d+(?:\.\d+)?)$/.exec(text);
      const n = fraction ? +fraction[1]/+fraction[2] : /^(?:\d+(?:\.\d+)?|\.\d+)$/.test(text) ? +text : NaN;
      if (Number.isFinite(n) && n > 0 && n < Number.MAX_SAFE_INTEGER) value.numeric = n;
    }
    return value;
  }
  function project(data) {
    const days = new Map();
    function getDay(date) {
      if (!days.has(date)) days.set(date, {date, readings:[], links:[], events:[], row:false});
      return days.get(date);
    }
    for (const row of data.dates) {
      const day = getDay(row.date);
      day.row = true;
      day.readings.push(...row.measurements.map(reading));
      // A progression report may repeat today's single-field reading. Keep
      // every source report, but plot an identical observation only once.
      const observations = new Map();
      for (const report of row.reports) for (const file of report.images || []) {
        for (const metric of withDifferences(reportMetrics(report,file,data.eye))) {
          const key = [metric.eye,metric.name,metric.value].join(":");
          if (observations.has(key) && !metric.verified) continue;
          observations.set(key,{side:metric.eye, exam:metric.name, unit:metricUnit(metric),
            raw:metricValue(metric), numeric:Number.isFinite(metric.value) ? metric.value : null,
            origin:{report,file,metric}});
        }
      }
      day.readings.push(...observations.values());
      day.links.push(...row.reports.map(report => ({report, title:label[report.kind]})));
      day.events.push(...(row.events || []));
    }
    const drugs = new Map();
    let last = "";
    for (const m of issued(data.medications)) {
      if (!m.start || (data.start && (m.end || m.start) < data.start) || (data.end && m.start > data.end)) continue;
      const date = data.start && data.start > m.start ? data.start : m.start;
      const end = data.end && data.end < m.end ? data.end : m.end || m.start;
      if (end > last) last = end;
      // A manually entered name can coincide with a different drug or route.
      const key = JSON.stringify([m.drug, !!m.oral, ...classKeys(m)]);
      if (!drugs.has(key)) drugs.set(key, []);
      drugs.get(key).push({day:getDay(date), end, m});
    }
    const rows = [...days.values()].sort((a,b) => a.date.localeCompare(b.date));
    const start = data.start || rows[0]?.date, end = data.end || (last > rows.at(-1)?.date ? last : rows.at(-1)?.date);
    return {days, rows, drugs, start, end};
  }
  function scale(values, metric, log, difference) {
    if (difference) values.push(0);
    const acuity = metric === "VA";
    const floor = acuity ? Math.min(0,...values) : Math.min(...values);
    const ceiling = acuity ? Math.max(1,...values) : Math.max(...values);
    const span = Math.max(acuity ? 1 : 6, ceiling - floor);
    const centered = (floor + ceiling - span) / 2;
    const low = acuity ? floor : metric === "MD" || difference ? centered :
      Math.max(0, metric === "VFI" ? Math.min(100-span,centered) : centered);
    const high = low + span;
    const unit = 10 ** Math.floor(Math.log10(span / 5));
    const step = unit * [1, 2, 2.5, 5, 10].find(v => v * unit >= span / 5);
    const first = Math.floor(low / step), last = Math.ceil(high / step);
    const ticks = [];
    for (let i = first; i <= last; i++) ticks.push(+(i * step).toFixed(4));
    return log ? ticks : ticks.reverse();
  }
  function mount(root, data, callbacks, state = {}) {
    let model, selected, log = !!state.log, width = 0, position, cursor, guide;
    const dateLabel = callbacks.dateLabel || (iso => iso);
    const dayLabel = callbacks.dayLabel || dateLabel;
    const hintFor = m => rxTitle(m, dayLabel, !!callbacks.soap);
    const openRx = m => m.manual ? callbacks.event?.(m) :
      callbacks.soap?.(m.visit_id, rxLabel(m) + " · " + period(m,dateLabel));
    const metrics = state.metrics ||= {IOP:true, VA:true};
    const visibleReading = m => metrics[groupOf(m)] && (m.side!==differenceSide || metrics[differenceToggle]);
    const openMetric = ({report,file,metric}) => callbacks.metric ?
      callbacks.metric(report,file,metric.source || metric) : callbacks.report(report);
    const unplotted = m => !m.origin && visibleReading(m) && m.numeric === null;
    const classFilter = box("gt-classes");
    classFilter.setAttribute("role","group");
    classFilter.setAttribute("aria-label","依機轉篩選趨勢圖處方");
    const classButtons = new Map();
    const count = el("span", "gt-rx-count");
    for (const [key,name] of [["", "全部"], ...classes]) {
      const control = button(name, key ? "只看含 " + name + " 的處方，再按一次顯示全部" : "顯示全部處方", () => {
        state.mechanism = state.mechanism === key ? "" : key;
        filterDrugs();
        draw();
        select(selected);
      });
      control.className = "gt-class-filter";
      control.dataset.mechanism = key;
      classButtons.set(key,control);
      classFilter.append(control);
    }
    classFilter.append(count);
    const axis = svg("svg", {class:"gt-axis", width:116, "aria-hidden":true});
    const plot = svg("svg", {class:"gt-plot", role:"group", "aria-label":"眼壓、視力、檢查數據、處置與處方區間"});
    const scroll = box("gt-scroll", plot), tooltip = box("gt-tip");
    const stage = box("gt-stage", axis, scroll, tooltip);
    const empty = box("gt-empty", "目前範圍沒有可顯示的數值、檢查、處置或藥囑。");
    const view = box("gt-view");
    const windowControl = ClinicalTimeWindow.mount({
      root:view, scroll, padding:40, draw, state, selected:()=>dayNumber(selected.date),
      format:t=>dateLabel(ClinicalTimeWindow.iso(t))
    });
    const secondaryKey = el("span",""), reportKey = el("span","","OCT／VF 空心待核對，實心已核對");
    for (const name of reportToggles) metrics[name] ??= true;
    const ui = ClinicalTimeWindow.layout({
      prefix:"gt",viewport:windowControl,stage,metrics,dateLabel,dayLabel,
      filters:[classFilter],keys:[secondaryKey,reportKey],
      onMetric:()=>{ draw(); select(selected); },onScale:setUnits,
      onPick:i=>select(model.rows[i],true),onDay:callbacks.day && (()=>callbacks.day(selected.date))
    });
    const {detail, content} = ui;
    const measures = ui.toolbar.querySelector(".ctw-measures");
    const toggles = new Map([...measures.children].map(node=>[node.textContent,node]));
    view.append(ui.toolbar,content,empty);
    view.onkeydown = ui.navigate;
    root.replaceChildren(view);

    function filterDrugs() {
      const all = [...model.drugs.values()].sort((a,b) => compareDrugs(a[0].m,b[0].m));
      const available = new Set(all.flatMap(items => classKeys(items[0].m)));
      if (!classes.has(state.mechanism)) state.mechanism = "";
      for (const [key, control] of classButtons) {
        control.setAttribute("aria-pressed",String(key === state.mechanism));
        control.disabled = !!key && key !== state.mechanism && !available.has(key);
      }
      classFilter.hidden = !all.length;
      // Fixed combinations match both ingredients. Count each source prescription just once.
      model.lanes = all.filter(items => !state.mechanism || classKeys(items[0].m).includes(state.mechanism));
      model.visibleRx = model.lanes.flatMap(items => items.map(item => item.m));
      count.textContent = model.visibleRx.reduce((n,m) => n + (m.extra ? 2 : 1), 0) + " 筆處方";
      count.setAttribute("aria-live","polite");
    }
    function setUnits(value) {
      state.log = log = value;
      draw();
      select(selected);
    }
    function select(day, bringIntoView = false) {
      if (!day) return;
      selected = day;
      state.date = day.date;
      ui.select(model.rows.indexOf(day),day.row);
      if (cursor) {
        cursor.setAttribute("x", position(day.date) - 7);
        if (bringIntoView) windowControl.reveal(dayNumber(day.date));
      }
      for (const bar of plot.querySelectorAll(".gt-rx")) {
        const {start,end} = bar.dataset;
        bar.classList.toggle("gt-covered", start <= day.date && day.date <= (end || start));
      }
      const nodes = [];
      for (const m of day.readings) {
        if (!visibleReading(m)) continue;
        if (m.origin) {
          const item = button(rawText(m),rawText(m)+" · 開啟來源",()=>openMetric(m.origin));
          item.className = "gt-reading gt-metric";
          item.dataset.eye = m.side;
          nodes.push(item);
          continue;
        }
        const value = el("strong", "", m.raw);
        if (log && !m.exam.startsWith("IOP") && m.numeric !== null)
          value.append(" (" + (+(-Math.log10(m.numeric)).toFixed(2)) + " logMAR)");
        const line = box("ctw-reading gt-reading", el("b", "", eyeLabel(m.side)), el("span", "", examName(m)), value, m.unit || "");
        line.dataset.eye = m.side;
        nodes.push(line);
      }
      if (nodes.length) nodes.unshift(el("h4","","量測"));
      if (day.links.length) {
        nodes.push(el("h4","","檢查報告"));
        for (const {report,title} of day.links) {
          const count = report.images?.length;
          const text = title+(count ? " · "+count+" 張" : "");
          const control = button(text,"開啟 "+text+" 報告",()=>callbacks.report(report));
          control.className = "gt-link";
          nodes.push(control);
        }
      }
      if (day.events.length) nodes.push(el("h4","","手術與處置"));
      for (const event of day.events) {
        const text = eventLabel(event);
        nodes.push(callbacks.event ? button(text,text,()=>callbacks.event(event)) : box("gt-procedure",text));
      }
      const active = model.visibleRx.filter(m => intersects(m, day.date) || m.date === day.date);
      if (active.length) nodes.push(el("h4", "", state.mechanism ?
        "當日處方 · " + classes.get(state.mechanism) : "當日開立或涵蓋當日的處方"));
      for (const m of active) {
        const item = (m.manual ? callbacks.event : callbacks.soap) ? button("", hintFor(m), () => openRx(m)) : box("");
        item.className = "gt-prescription";
        item.append(el("strong", "", rxLabel(m)), badges(m), el("small", "", period(m,dateLabel)));
        if (m.oral) item.append(el("small","","口服藥用途請核對病歷"));
        nodes.push(item);
      }
      if (!active.length && state.mechanism)
        nodes.push(el("small","","當日未見符合篩選的處方。"));
      if (!nodes.length) nodes.push(el("small", "", "這一天沒有符合顯示條件的數值、報告或處方。"));
      detail.replaceChildren(...nodes);
    }
    function draw() {
      tooltip.hidden = true;
      ui.scale(log);
      secondaryKey.hidden = !(metrics.IOP || metrics.VA);
      reportKey.hidden = !reportNames.some(name=>metrics[name] && toggles.get(name).isConnected);
      secondaryKey.textContent = "空心標記為 "+[metrics.IOP && "IOP 複測",metrics.VA && "VAcC"].filter(Boolean).join("、");
      width = scroll.clientWidth;
      if (content.hidden || !width) return;
      const {rows, drugs, start, end} = model;
      const w = windowControl.width(), t0 = dayNumber(start), span = dayNumber(end) - t0;
      const x = position = iso => span ? 40 + (dayNumber(iso)-t0) / span * (w-80) : w/2;
      const grid = svg("g", {}), lines = svg("g", {}), marks = svg("g", {});
      plot.replaceChildren(grid, lines, marks);
      axis.replaceChildren();
      const text = (parent, cx, y, value, cls = "") => parent.append(svg("text", {x:cx, y, class:cls}, value));
      const rule = (y, cls = "gt-rule") => grid.append(svg("line", {class:cls, x1:0, x2:w, y1:y, y2:y}));
      function mark(day, cx, cy, cls, hint, attrs, action, ...children) {
        const node = svg("g", {class:cls, role:"button", tabindex:0, "aria-label":hint, "data-date":day.date,
          transform:"translate(" + cx + " " + cy + ")", ...attrs});
        node.append(...children);
        node.onclick = event => {
          event.stopPropagation();
          hideTip();
          select(day);
          action?.();
        };
        node.onkeydown = event => {
          if (event.key === "Enter" || event.key === " ") {event.preventDefault(); node.onclick(event);}
        };
        node.onfocus = () => select(day);
        marks.append(node);
        return node;
      }

      let top = 14;
      function series(metric, difference = false) {
        const pressure = metric === "IOP", logScale = metric === "VA" && log;
        const values = new Map();
        const transform = m => logScale ? -Math.log10(m.numeric) : m.numeric;
        for (const day of rows) for (const m of day.readings) {
          if (groupOf(m) !== metric || (difference ? m.side!==differenceSide : !eyes.includes(m.side))) continue;
          const key = m.side + ":" + m.exam;
          if (!values.has(key)) values.set(key, new Map());
          const byDay = values.get(key);
          if (!byDay.has(day)) byDay.set(day, []);
          byDay.get(day).push(m);
        }
        const readings = [...values.values()].flatMap(group => [...group.values()].flat()).filter(m => m.numeric !== null);
        if (!readings.length) return;
        const ticks = scale(readings.map(transform), metric, logScale, difference);
        const height = Math.max(pressure ? 130 : 108, (ticks.length - 1)*19);
        const y = v => top + (v - ticks[0]) / (ticks.at(-1) - ticks[0]) * height;
        const title = rnflLabels[metric] ? "RNFL "+rnflLabels[metric] : metric;
        text(axis, 3, top + 4, title, "gt-heading");
        if (difference) text(axis, 3, top + 21, "◆ OD−OS");
        text(axis, 3, top + (difference ? 38 : 21), reportUnits[metric] || (pressure ? "mmHg" : logScale ? "logMAR" : "小數"));
        for (const tick of ticks) {
          rule(y(tick),difference && tick===0 ? "gt-zero" : "gt-rule");
          text(axis, 105, y(tick)+4, tick, "gt-tick");
        }
        // The smaller OS square must remain visible when both eyes have the same reading.
        for (const key of [...values.keys()].sort()) {
          let previous;
          for (const [day, batch] of values.get(key)) {
            // Never bridge an ambiguous day, mix exams, average repeats or infer an eye.
            if (batch.length !== 1 || batch[0].numeric === null) previous = null;
            for (const m of batch) {
              if (m.numeric === null) continue;
              const cx = x(day.date), cy = y(transform(m));
              const tentative = m.origin && !m.origin.metric.verified;
              const variant = secondary(m.exam) || tentative ? " gt-secondary" : "";
              const attrs = {"data-eye":m.side, "data-exam":m.exam};
              if (difference) attrs["data-difference"]="true";
              if (previous) lines.append(svg("line", {class:"gt-series" + (previous.tentative ? " gt-secondary" : variant), ...attrs,
                x1:previous.cx, y1:previous.cy, x2:cx, y2:cy}));
              if (batch.length === 1) previous = {cx, cy, tentative};
              const shape = difference ? svg("path",{d:"M0 -6 L6 0 L0 6 L-6 0Z"}) :
                m.side === "OD" ? svg("circle", {r:6}) : svg("rect", {x:-3.5,y:-3.5,width:7,height:7,rx:1});
              mark(day, cx, cy, "gt-point" + variant, dayLabel(day.date) + " " + rawText(m), {...attrs, "data-value":m.numeric},
                m.origin && (()=>openMetric(m.origin)), svg("circle", {class:"gt-hit", r:9}), shape);
            }
          }
        }
        top += height + 27;
      }
      for (const metric of Object.keys(metrics)) if (metrics[metric] && metric!==differenceToggle) {
        series(metric);
        if (metrics[differenceToggle] && rnflNames.includes(metric)) series(metric,true);
      }

      // Keep each event at its true date; use additional rows for colliding targets.
      function lane(name, entries, paint) {
        if (!entries.length) return;
        const ends = [];
        text(axis, 3, top + 17, name, "gt-lane");
        for (const entry of entries.sort((a,b) => a.day.date.localeCompare(b.day.date))) {
          const cx = x(entry.day.date);
          let track = ends.findIndex(end => end <= cx - 14);
          if (track < 0) track = ends.length;
          ends[track] = cx + 17;
          paint(entry, cx, top + 13 + track*26);
        }
        top += ends.length*26 + 2;
        rule(top-1, "gt-divider");
      }
      const raw = rows.filter(day => day.readings.some(unplotted)).map(day => ({day}));
      lane("未繪數值", raw, ({day}, cx, cy) => {
        const hint = day.readings.filter(unplotted).map(rawText).join("、");
        mark(day, cx, cy, "gt-raw", dayLabel(day.date) + " " + hint, {}, null,
          svg("rect", {x:-14,y:-10,width:28,height:20,rx:4}), svg("text", {y:4}, "原值"));
      });
      // Off and <0 are reported states, never inferred zeroes on the dB axis.
      const states = rows.flatMap(day => day.readings.filter(m => m.origin && m.numeric===null &&
        visibleReading(m)).map(m => ({day,m})));
      lane("Fovea 狀態", states, ({day,m}, cx, cy) => {
        const cls = m.origin.metric.verified ? "gt-raw gt-state" : "gt-raw gt-state gt-secondary";
        mark(day,cx,cy,cls,dayLabel(day.date)+" "+rawText(m),{"data-eye":m.side,"data-exam":m.exam},
          ()=>openMetric(m.origin),svg("rect",{x:-14,y:-10,width:28,height:20,rx:4}),svg("text",{y:4},m.raw));
      });
      const icons = {
        oct:"M-8 -4Q-4 -6 -2 -3T2 -3Q4 -6 8 -4 M-8 0Q0 4 8 0 M-8 4H8",
        vf:"M0 -8V8M-8 0H8M-7 0A7 7 0 1 0 7 0A7 7 0 1 0 -7 0M-3 -3h.1M3 3h.1",
        color:"M-8 -4H-4L-2 -6H2L4 -4H8V6H-8Z M3 1a3 3 0 1 1 -6 0a3 3 0 1 1 6 0",
        pachometry:"M-8 1Q0 -9 8 1M-8 6Q0 -4 8 6M0 -4V1M-2 -4H2M-2 1H2"
      };
      for (const kind of Object.keys(label)) {
        const links = rows.flatMap(day => day.links.filter(link => link.report.kind === kind).map(link => ({day,...link})));
        lane(label[kind], links, ({day, report, title}, cx, cy) => {
          mark(day, cx, cy, "gt-report", dayLabel(day.date) + " 開啟 " + title + " 報告", {"data-kind":kind},
            () => callbacks.report(report), svg("rect", {x:-14,y:-11,width:28,height:22,rx:4}),
            svg("path", {d:icons[kind]}));
        });
      }
      for (const [kind,name] of Object.entries(procedures)) {
        const events = rows.flatMap(day => day.events.filter(item => item.kind === kind).map(item => ({day,item})));
        lane(name, events, ({day,item},cx,cy) => {
          mark(day, cx, cy, "gt-event", dayLabel(day.date) + " " + eventLabel(item),
            {"data-kind":kind,"data-eye":item.eye,"data-manual":!!item.manual},
            () => callbacks.event?.(item), svg("rect",{x:-14,y:-11,width:28,height:22,rx:6}), svg("text",{y:4},item.eye || "?"));
        });
      }
      if (drugs.size) top += 4;
      let previousClass = "";
      for (const items of model.lanes) {
        const rx = items[0].m, keys = classKeys(rx), split = keys.length === 2;
        const group = state.mechanism || keys[0];
        if (previousClass && group !== previousClass) {
          top += 3;
          rule(top, "gt-section");
          top += 3;
        }
        previousClass = group;
        const tracks = prescriptionTracks(items,x);
        const height = Math.max(38, tracks.length*24 + 4);
        const mid = top + height/2;
        const caption = svg("g", {class:"gt-drug-label", "data-drug":rx.drug});
        axis.append(caption);
        const classNames = keys.map(key => classLabel(key,rx));
        if (split && keys[1] === "beta") classNames[1] = "β";
        if (split && keys[1] === "alpha") classNames[1] = "α";
        // Keep long manual drug names inside the fixed axis. The full name
        // remains available on hover and in the prescription details.
        const subtitle = classNames.join(" + ") + (rx.oral ? " · 口服" : "");
        const copy = svg("foreignObject",{x:10,y:mid-15,width:104,height:30});
        copy.append(box("gt-lane",rx.drug),box("gt-drug-sub",subtitle));
        caption.append(svg("title",{},rx.drug+" · "+subtitle),copy);
        keys.forEach((key,i) => caption.append(svg("rect", {x:1,y:mid-13+i*14,width:4,
          height:split ? 12 : 26,rx:2,"data-mechanism":key})));
        for (const [row, track] of tracks.entries()) {
          const cy = mid + (row-(tracks.length-1)/2)*24;
          for (const [index,run] of track.entries()) {
            const length = run.right-run.left, joined = run.items.length > 1;
            const bands = keys.map((key,i) => {
              const attrs = {class:"gt-band","data-mechanism":key};
              return run.end ? svg("rect",{...attrs,x:length < 4 ? (length-4)/2 : 0,
                y:split ? i*10-9 : -9,width:Math.max(4,length),height:split ? 8 : 18,rx:2})
                : svg("path",{...attrs,d:!split ? "M0 -8L7 0L0 8L-7 0Z" :
                  i ? "M-7 1L0 9L7 1Z" : "M-7 -1L0 -9L7 -1Z"});
            });
            if (joined) {
              const strip = svg("g",{class:"gt-run",transform:"translate("+run.left+" "+cy+")"});
              strip.append(...bands);
              marks.append(strip);
            }
            const regions = targets(run,x);
            for (const [n,{day,m,left,right}] of regions.entries()) {
              const size = right-left;
              const before = n || left !== run.left ? 0 : index ? Math.min(6,(left-track[index-1].right)/2) : 6;
              const after = n+1 < regions.length || right !== run.right ? 0 :
                track[index+1] ? Math.min(6,(track[index+1].left-right)/2) : 6;
              const bar = mark(day,left,cy,"gt-rx",hintFor(m),{"data-drug":m.drug,"data-start":m.start,
                "data-end":m.end,"data-mechanisms":keys.join(" "),"data-oral":!!m.oral,"data-manual":!!m.manual},
                () => openRx(m),svg("rect",{x:-before,y:-11,width:size+before+after,height:22,class:"gt-hit"}));
              bar.classList.toggle("gt-covered",intersects(m,selected.date));
              if (joined) bar.append(svg("rect",{class:"gt-part",y:-9,width:size,height:18,rx:2}));
              else bar.append(...bands);
              const tag = rxTag(m), route = routeLabel(m,"?");
              const full = [route,tag].filter(Boolean).join(" ");
              const short = tag || route;
              if (short && size >= short.length*8+12) text(bar,size/2,4,size >= full.length*8+12 ? full : short);
            }
          }
        }
        top += height;
        rule(top, "gt-divider");
      }
      let edge = -Infinity;
      for (const date of new Set([start, ...rows.map(day => day.date), end])) {
        const cx = x(date);
        if (date !== end && (cx - edge < 85 || x(end) - cx < 85)) continue;
        grid.append(svg("line", {class:"gt-date-rule", x1:cx, x2:cx, y1:3, y2:top}));
        text(grid, cx, top + 17, dateLabel(date), "gt-date");
        edge = cx;
      }
      cursor = svg("rect", {class:"gt-cursor", width:14, height:top, rx:4});
      guide = svg("line", {class:"gt-guide", y1:1, y2:top, visibility:"hidden"});
      grid.prepend(cursor, guide);
      axis.setAttribute("height", top + 26);
      plot.setAttribute("height", top + 26);
      plot.setAttribute("width", w);
      // Both SVGs are indivisible when printed. Keep the time axis and all
      // active tracks on the same portrait page even with six RNFL tracks.
      stage.style.setProperty("--gt-print-scale",Math.min(1,880/(top+26)));
      cursor.setAttribute("x", x(selected.date) - 7);
      windowControl.align();
    }
    function hideTip() {
      tooltip.hidden = true;
      guide?.setAttribute("visibility", "hidden");
    }
    function nearest(event) {
      const mark = event.target.closest("[data-date]");
      if (mark) return model.days.get(mark.dataset.date);
      const px = event.clientX - plot.getBoundingClientRect().left, {rows} = model;
      let low = 0, high = rows.length - 1;
      while (low < high) {
        const mid = Math.floor((low + high) / 2);
        const boundary = (position(rows[mid].date) + position(rows[mid + 1].date)) / 2;
        if (px <= boundary) high = mid;
        else low = mid + 1;
      }
      return rows[low];
    }
    plot.onclick = event => select(nearest(event));
    plot.onpointermove = event => {
      if (event.pointerType === "touch") return;
      const day = nearest(event), cx = position(day.date);
      guide.setAttribute("x1", cx);
      guide.setAttribute("x2", cx);
      guide.setAttribute("visibility", "visible");
      const hit = event.target.closest(".gt-rx,.gt-report,.gt-event");
      const drugs = model.visibleRx.filter(m => intersects(m, day.date)).map(rxLabel);
      tooltip.textContent = hit?.getAttribute("aria-label") ||
        [dayLabel(day.date), ...day.readings.filter(visibleReading).map(rawText), day.links.map(link => link.title).join(" / "),
          ...day.events.map(eventLabel), ...drugs]
          .filter(Boolean).join("\n");
      tooltip.hidden = false;
      const rect = stage.getBoundingClientRect(), mx = event.clientX - rect.left, my = event.clientY - rect.top;
      const left = mx + tooltip.offsetWidth + 14 > rect.width ? mx - tooltip.offsetWidth - 10 : mx + 10;
      tooltip.style.left = Math.max(0, left) + "px";
      tooltip.style.top = Math.max(0, Math.min(my+10, rect.height-tooltip.offsetHeight)) + "px";
    };
    plot.onpointerleave = scroll.onscroll = hideTip;
    function update(nextData) {
      data = nextData;
      model = project(data);
      const available = new Set(model.rows.flatMap(day=>day.readings.map(groupOf)));
      if (model.rows.some(day=>day.readings.some(m=>m.side===differenceSide))) available.add(differenceToggle);
      for (const name of reportToggles) {
        const toggle = toggles.get(name);
        if (available.has(name)) measures.append(toggle);
        else toggle.remove();
      }
      filterDrugs();
      const visible = model.drugs.size || model.rows.some(day => day.links.length || day.readings.length || day.events.length);
      ui.dates(visible ? model.rows : [],model.start,model.end);
      empty.hidden = !!visible;
      cursor = null;
      if (!visible) {
        selected = null;
        plot.replaceChildren();
        detail.replaceChildren();
        return;
      }
      windowControl.set(dayNumber(model.start),dayNumber(model.end),model.rows.map(day=>dayNumber(day.date)));
      select(model.days.get(state.date) || (state.initialDay === "first" ? model.rows[0] : model.rows.at(-1)));
      draw();
      if (!width) {
        // A hidden tab can reopen at the same width before the next resize delivery.
        // Retire stale report callbacks now and request an initial size for this view.
        plot.replaceChildren();
        axis.replaceChildren();
        observer.unobserve(scroll);
        observer.observe(scroll);
      }
    }
    const observer = new ResizeObserver(() => {
      if (width !== scroll.clientWidth) draw();
    });
    observer.observe(scroll);
    update(data);
    return {update, destroy() {observer.disconnect(); windowControl.destroy(); view.remove();}};
  }
  return {mount, reportMetrics, metricText, metricValue, withDifferences, rnflNames, rnflLabels, signed, badges, issued,
    rxLabel, rxTitle, compareDrugs, eventLabel, procedures, labels:label, mechanisms:classes};
})();
