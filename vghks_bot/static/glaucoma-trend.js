"use strict";

// One UTC calendar axis for measurements, performed exams and prescription coverage.
window.GlaucomaTrend = (() => {
  const dayNumber = iso => Date.parse(iso) / 86400000;
  const eyes = ["OD", "OS"];
  const label = {oct:"OCT", vf:"VF", color:"Color"};
  const eyeLabel = eye => eye || "眼別未明";
  const secondary = exam => exam === "IOP-recheck" || exam === "VAcC";
  const rxLabel = m => [m.drug, eyeLabel(m.eye), m.frequency, m.chronic && "慢箋"].filter(Boolean).join(" · ");
  const period = m => m.start + (m.end ? " 至 " + m.end : " 開立，天數未明");
  const intersects = (m, date) => m.start <= date && date <= (m.end || m.start);
  const examName = m => m.exam === "Va" ? "VA" : m.exam;
  const rawText = m => [eyeLabel(m.side), examName(m), m.raw, m.unit].filter(Boolean).join(" ");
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
  function examLinks(report, filter) {
    const sides = report.kind === "vf" ? [...new Set(report.images.map(image => image.eye || ""))] : [];
    return (sides.length ? sides.sort() : [""]).filter(side => !eyes.includes(filter) || !eyes.includes(side) || side === filter)
      .map(eye => ({report, eye, title:label[report.kind] + (report.kind === "vf" ? " " + (eye || "未分眼") : "")}));
  }
  function project(data) {
    const days = new Map();
    function getDay(date) {
      if (!days.has(date)) days.set(date, {date, readings:[], links:[], row:false});
      return days.get(date);
    }
    for (const row of data.dates) {
      const day = getDay(row.date);
      day.row = true;
      day.readings.push(...row.measurements.map(reading));
      day.links.push(...row.reports.flatMap(report => examLinks(report, data.eye)));
    }
    const drugs = new Map();
    let last = "";
    for (const m of data.medications) {
      if (!m.start || (data.start && (m.end || m.start) < data.start) || (data.end && m.start > data.end)) continue;
      const date = data.start && data.start > m.start ? data.start : m.start;
      const end = data.end && data.end < m.end ? data.end : m.end || m.start;
      if (end > last) last = end;
      if (!drugs.has(m.drug)) drugs.set(m.drug, []);
      drugs.get(m.drug).push({day:getDay(date), end, m});
    }
    const rows = [...days.values()].sort((a,b) => a.date.localeCompare(b.date));
    const start = data.start || rows[0]?.date, end = data.end || (last > rows.at(-1)?.date ? last : rows.at(-1)?.date);
    return {days, rows, drugs, start, end};
  }
  function scale(values, pressure, log) {
    const floor = pressure ? Math.min(...values) : Math.min(0, ...values);
    const ceiling = pressure ? Math.max(...values) : Math.max(1, ...values);
    const span = Math.max(pressure ? 6 : 1, ceiling - floor);
    const low = pressure ? Math.max(0, (floor + ceiling - span) / 2) : floor;
    const high = low + span;
    const unit = 10 ** Math.floor(Math.log10(span / 5));
    const step = unit * [1, 2, 2.5, 5, 10].find(v => v * unit >= span / 5);
    const first = Math.floor(low / step), last = Math.ceil(high / step);
    const ticks = [];
    for (let i = first; i <= last; i++) ticks.push(+(i * step).toFixed(4));
    return log ? ticks : ticks.reverse();
  }
  function mount(root, data, callbacks, state = {}) {
    let model, selected, zoom = state.zoom || 1, log = !!state.log, width = 0, position, cursor, guide;
    const picker = el("select", "");
    picker.setAttribute("aria-label", "趨勢圖日期");
    picker.onchange = () => select(model.rows[picker.selectedIndex], true);
    const prev = button("‹", "上一個日期", () => step(-1)), next = button("›", "下一個日期", () => step(1));
    const jump = button("查看當日時間軸", "查看當日時間軸", () => callbacks.day(selected.date));
    const detail = box("gt-detail");
    const aside = box("gt-aside", box("gt-nav", prev, picker, next), jump, detail);
    const decimal = button("小數", "小數視力", () => setUnits(false));
    const logMar = button("logMAR", "logMAR 視力，正值向下", () => setUnits(true));
    const minus = button("−", "縮小時間軸", () => magnify(zoom / 2));
    const plus = button("＋", "放大時間軸", () => magnify(zoom * 2));
    const fit = button("全期", "顯示完整期間", () => magnify(1));
    const legend = box("gt-legend", el("strong", "gt-od", "● OD"), el("strong", "gt-os", "■ OS"),
      el("span", "", "空心標記為 IOP 複測、VAcC"));
    const toolbar = box("gt-toolbar", legend, box("gt-group", decimal, logMar), box("gt-group", minus, fit, plus));
    const axis = svg("svg", {class:"gt-axis", width:94, "aria-hidden":true});
    const plot = svg("svg", {class:"gt-plot", role:"group", "aria-label":"眼壓、視力、檢查與處方區間"});
    const scroll = box("gt-scroll", plot), tooltip = box("gt-tip");
    const stage = box("gt-stage", axis, scroll, tooltip);
    const note = box("gt-note", "處方區間依藥囑推算，實際用藥須核對。◇ 表示天數未明。點選藥物可看 SOAP。");
    const content = box("gt-content", box("gt-chart", toolbar, stage, note), aside);
    const empty = box("gt-empty", "目前範圍沒有可顯示的數值、檢查或藥囑。");
    const view = box("gt-view", content, empty);
    root.replaceChildren(view);

    function setUnits(value) {
      state.log = log = value;
      draw();
      select(selected);
    }
    function magnify(factor) {
      state.zoom = zoom = Math.max(1, Math.min(16, factor));
      draw();
      center();
    }
    function center() { scroll.scrollLeft = position(selected.date) - scroll.clientWidth / 2; }
    function step(delta) { select(model.rows[picker.selectedIndex + delta], true); }
    function select(day, bringIntoView = false) {
      if (!day) return;
      selected = day;
      state.date = picker.value = day.date;
      prev.disabled = day === model.rows[0];
      next.disabled = day === model.rows.at(-1);
      jump.hidden = !day.row;
      if (cursor) {
        cursor.setAttribute("x", position(day.date) - 7);
        if (bringIntoView) center();
      }
      const nodes = [];
      for (const m of day.readings) {
        const value = el("strong", "", m.raw);
        if (log && !m.exam.startsWith("IOP") && m.numeric !== null)
          value.append(" (" + (+(-Math.log10(m.numeric)).toFixed(2)) + " logMAR)");
        const line = box("gt-reading", el("b", "", eyeLabel(m.side)), el("span", "", examName(m)), value, m.unit || "");
        line.dataset.eye = m.side;
        nodes.push(line);
      }
      if (day.links.length) {
        const links = box("gt-links");
        for (const link of day.links)
          links.append(button(link.title + " ›", "開啟 " + link.title + " 報告", () => callbacks.report(link.report, link.eye)));
        nodes.push(links);
      }
      const active = data.medications.filter(m => intersects(m, day.date) || m.date === day.date);
      if (active.length) nodes.push(el("h4", "", "當日開立或涵蓋當日的處方"));
      for (const m of active) {
        const item = button(rxLabel(m), m.name + " " + period(m) + " · 查看 SOAP", () => callbacks.soap(m.visit_id));
        item.className = "gt-prescription";
        item.append(el("small", "", period(m)));
        nodes.push(item);
      }
      if (!nodes.length) nodes.push(el("small", "", "這一天在目前範圍內沒有數值、報告或辨識出的處方。"));
      detail.replaceChildren(...nodes);
    }
    function draw() {
      tooltip.hidden = true;
      decimal.setAttribute("aria-pressed", String(!log));
      logMar.setAttribute("aria-pressed", String(log));
      minus.disabled = fit.disabled = zoom === 1;
      plus.disabled = zoom === 16 || model.start === model.end;
      width = scroll.clientWidth;
      if (content.hidden || !width) return;
      const {rows, drugs, start, end} = model;
      const w = Math.max(width, 184) * zoom, t0 = dayNumber(start), span = dayNumber(end) - t0;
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
      function series(pressure) {
        const metric = pressure ? "IOP" : "VA";
        const values = new Map();
        const transform = m => !pressure && log ? -Math.log10(m.numeric) : m.numeric;
        for (const day of rows) for (const m of day.readings) {
          if (m.exam.startsWith("IOP") !== pressure || !eyes.includes(m.side)) continue;
          const key = m.side + ":" + m.exam;
          if (!values.has(key)) values.set(key, new Map());
          const byDay = values.get(key);
          if (!byDay.has(day)) byDay.set(day, []);
          byDay.get(day).push(m);
        }
        const readings = [...values.values()].flatMap(group => [...group.values()].flat()).filter(m => m.numeric !== null);
        if (!readings.length) return;
        const ticks = scale(readings.map(transform), pressure, !pressure && log);
        const height = Math.max(pressure ? 130 : 108, (ticks.length - 1)*19);
        const y = v => top + (v - ticks[0]) / (ticks.at(-1) - ticks[0]) * height;
        text(axis, 3, top + 4, metric, "gt-heading");
        text(axis, 3, top + 21, pressure ? "mmHg" : log ? "logMAR" : "小數");
        for (const tick of ticks) {
          rule(y(tick));
          text(axis, 85, y(tick)+4, tick, "gt-tick");
        }
        // The smaller OS square must remain visible when both eyes have the same reading.
        for (const key of [...values.keys()].sort()) {
          let previous;
          for (const [day, batch] of values.get(key)) {
            // Never bridge an ambiguous day, mix exams, average repeats or infer an eye.
            if (batch.length !== 1 || batch[0].numeric === null) previous = null;
            for (const m of batch) {
              if (m.numeric === null) continue;
              const cx = x(day.date), cy = y(transform(m)), variant = secondary(m.exam) ? " gt-secondary" : "";
              const attrs = {"data-eye":m.side, "data-exam":m.exam};
              if (previous) lines.append(svg("line", {class:"gt-series" + variant, ...attrs,
                x1:previous.cx, y1:previous.cy, x2:cx, y2:cy}));
              if (batch.length === 1) previous = {cx, cy};
              const shape = m.side === "OD" ? svg("circle", {r:6}) : svg("rect", {x:-3.5,y:-3.5,width:7,height:7,rx:1});
              mark(day, cx, cy, "gt-point" + variant, day.date + " " + rawText(m), {...attrs, "data-value":m.numeric},
                null, svg("circle", {class:"gt-hit", r:9}), shape);
            }
          }
        }
        top += height + 27;
      }
      series(true);
      series(false);

      // Keep each event at its true date; use additional rows for colliding targets.
      function lane(name, entries, paint) {
        if (!entries.length) return;
        const ends = [];
        text(axis, 3, top + 17, name, "gt-lane");
        for (const entry of entries.sort((a,b) => a.day.date.localeCompare(b.day.date))) {
          const cx = x(entry.day.date), right = entry.end ? x(entry.end) : cx;
          const pad = entry.m ? 6 : 14;
          let track = ends.findIndex(end => end <= cx - pad);
          if (track < 0) track = ends.length;
          ends[track] = right + pad + 3;
          paint(entry, cx, top + 13 + track*26, right - cx);
        }
        top += ends.length*26 + 2;
        rule(top-1, "gt-divider");
      }
      const raw = rows.filter(day => day.readings.some(m => m.numeric === null)).map(day => ({day}));
      lane("未繪數值", raw, ({day}, cx, cy) => {
        const hint = day.readings.filter(m => m.numeric === null).map(rawText).join("、");
        mark(day, cx, cy, "gt-raw", day.date + " " + hint, {}, null,
          svg("rect", {x:-14,y:-10,width:28,height:20,rx:4}), svg("text", {y:4}, "原值"));
      });
      for (const kind of ["oct", "vf", "color"]) {
        const links = rows.flatMap(day => day.links.filter(link => link.report.kind === kind).map(link => ({day,...link})));
        lane(label[kind], links, ({day, report, title, eye}, cx, cy) => {
          const icon = kind === "oct" ? "M-8 -4Q-4 -6 -2 -3T2 -3Q4 -6 8 -4 M-8 0Q0 4 8 0 M-8 4H8"
            : "M-8 -4H-4L-2 -6H2L4 -4H8V6H-8Z M3 1a3 3 0 1 1 -6 0a3 3 0 1 1 6 0";
          mark(day, cx, cy, "gt-report", day.date + " 開啟 " + title + " 報告", {"data-kind":kind, "data-eye":eye},
            () => callbacks.report(report, eye), svg("rect", {x:-14,y:-11,width:28,height:22,rx:4}),
            kind === "vf" ? svg("text", {y:4}, eye || "未分") : svg("path", {d:icon}));
        });
      }
      if (drugs.size) top += 5;
      for (const [drug, items] of drugs) lane(drug, items, ({day, m}, cx, cy, length) => {
        const title = [m.name, rxLabel(m), period(m), "查看 SOAP"].join("\n");
        const bar = mark(day, cx, cy, "gt-rx", title, {"data-drug":drug,"data-start":m.start,"data-end":m.end},
          () => callbacks.soap(m.visit_id), svg("rect", {x:-6,y:-11,width:length+12,height:22,class:"gt-hit"}),
          m.end ? svg("rect", {x:length < 4 ? -2 : 0,y:-9,width:Math.max(length,4),height:18,rx:3})
            : svg("path", {d:"M0 -7L6 0L0 7L-6 0Z"}));
        if (length >= 30) text(bar, length/2, 4, (m.eye || "?") + (m.chronic && length >= 64 ? " 慢箋" : ""));
      });
      note.hidden = !drugs.size;
      let edge = -Infinity;
      for (const date of new Set([start, ...rows.map(day => day.date), end])) {
        const cx = x(date);
        if (date !== end && (cx - edge < 85 || x(end) - cx < 85)) continue;
        grid.append(svg("line", {class:"gt-date-rule", x1:cx, x2:cx, y1:3, y2:top}));
        text(grid, cx, top + 17, date, "gt-date");
        edge = cx;
      }
      cursor = svg("rect", {class:"gt-cursor", width:14, height:top, rx:4});
      guide = svg("line", {class:"gt-guide", y1:1, y2:top, visibility:"hidden"});
      grid.prepend(cursor, guide);
      axis.setAttribute("height", top + 26);
      plot.setAttribute("height", top + 26);
      plot.setAttribute("width", w);
      cursor.setAttribute("x", x(selected.date) - 7);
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
      const hit = event.target.closest(".gt-rx,.gt-report");
      const drugs = data.medications.filter(m => intersects(m, day.date)).map(rxLabel);
      tooltip.textContent = hit?.getAttribute("aria-label") ||
        [day.date, ...day.readings.map(rawText), day.links.map(link => link.title).join(" / "), ...drugs]
          .filter(Boolean).join("\n");
      tooltip.hidden = false;
      const rect = stage.getBoundingClientRect(), mx = event.clientX - rect.left, my = event.clientY - rect.top;
      const left = mx + tooltip.offsetWidth + 14 > rect.width ? mx - tooltip.offsetWidth - 10 : mx + 10;
      tooltip.style.left = Math.max(0, left) + "px";
      tooltip.style.top = Math.max(0, Math.min(my+10, rect.height-tooltip.offsetHeight)) + "px";
    };
    plot.onpointerleave = scroll.onscroll = hideTip;
    view.onkeydown = event => {
      if (event.target === picker || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      step(event.key === "ArrowLeft" ? -1 : 1);
    };
    function update(nextData) {
      data = nextData;
      model = project(data);
      const visible = model.drugs.size || model.rows.some(day => day.links.length || day.readings.length);
      content.hidden = !visible;
      empty.hidden = !!visible;
      picker.replaceChildren(...model.rows.map(day => new Option(day.date, day.date)));
      cursor = null;
      if (!visible) {
        selected = null;
        plot.replaceChildren();
        detail.replaceChildren();
        return;
      }
      select(model.days.get(state.date) || model.rows.at(-1));
      draw();
      if (!width) {
        // A hidden tab can reopen at the same width before the next resize delivery.
        // Retire stale report callbacks now and request an initial size for this view.
        plot.replaceChildren();
        axis.replaceChildren();
        observer.unobserve(scroll);
        observer.observe(scroll);
      } else if (zoom > 1) center();
    }
    const observer = new ResizeObserver(() => {
      if (width !== scroll.clientWidth) {
        draw();
        if (width && zoom > 1) center();
      }
    });
    observer.observe(scroll);
    update(data);
    return {update, destroy() {observer.disconnect(); view.remove();}};
  }
  return {mount};
})();
