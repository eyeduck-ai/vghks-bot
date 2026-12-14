"use strict";

// One UTC calendar axis for measurements, performed exams and prescription coverage.
window.GlaucomaTrend = (() => {
  const dayNumber = iso => Date.parse(iso) / 86400000;
  const eyes = ["OD", "OS"];
  const label = {oct:"OCT", vf:"VF", color:"Color"};
  const classes = new Map([
    ["prostaglandin","Prostaglandin"], ["beta","β-blocker"], ["alpha","α-agonist"],
    ["cai","CAI"], ["other","其他"]
  ]);
  const classOrder = [...classes.keys()];
  const classKeys = m => m.mechanisms?.length ? m.mechanisms.filter(key => classes.has(key)) : ["other"];
  const routeLabel = m => m.oral ? "口服" : eyeLabel(m.eye);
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
  function rxTitle(m) {
    const names = classKeys(m).map((key,i) => [classLabel(key,m),m.ingredients?.[i]].filter(Boolean).join(" · "));
    return [m.name, rxLabel(m), ...names, period(m), m.oral && "口服藥用途請核對病歷",
      "查看" + (m.date ? " " + m.date : "") + " SOAP"].filter(Boolean).join("\n");
  }
  function compareDrugs(a,b) {
    const left = classKeys(a), right = classKeys(b);
    return classOrder.indexOf(left[0]) - classOrder.indexOf(right[0]) ||
      classOrder.indexOf(left[1]) - classOrder.indexOf(right[1]) || a.drug.localeCompare(b.drug);
  }
  const eyeLabel = eye => eye || "眼別未明";
  const secondary = exam => exam === "IOP-recheck" || exam === "VAcC";
  const rxLabel = m => [m.drug, routeLabel(m), m.frequency, m.chronic && "慢箋"].filter(Boolean).join(" · ");
  const period = m => m.start + (m.end ? " 至 " + m.end : " 開立，天數未明");
  const intersects = (m, date) => m.start <= date && date <= (m.end || m.start);
  const examName = m => (m.exam === "Va" ? "VA" : m.exam) + (m.correction === "glasses" ? " · 戴鏡" : "");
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
      day.links.push(...row.reports.map(report => ({report, title:label[report.kind]})));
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
    const plot = svg("svg", {class:"gt-plot", role:"group", "aria-label":"眼壓、視力、檢查與處方區間"});
    const scroll = box("gt-scroll", plot), tooltip = box("gt-tip");
    const stage = box("gt-stage", axis, scroll, tooltip);
    const note = box("gt-note");
    const content = box("gt-content", box("gt-chart", toolbar, classFilter, stage, note), aside);
    const empty = box("gt-empty", "目前範圍沒有可顯示的數值、檢查或藥囑。");
    const view = box("gt-view", content, empty);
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
      // Keep one interval per source row, even when both ingredients match the visible groups.
      model.lanes = all.filter(items => !state.mechanism || classKeys(items[0].m).includes(state.mechanism));
      model.visibleRx = model.lanes.flatMap(items => items.map(item => item.m));
      count.textContent = model.visibleRx.length + " 筆處方";
      count.setAttribute("aria-live","polite");
      note.textContent = [
        model.visibleRx.some(m => classKeys(m).length === 2) && "雙色為複方，每筆只計一次。",
        model.visibleRx.some(m => !m.end) && "◇ 期限未明。",
        "點選區間可看 SOAP。處方涵蓋期間不代表實際用藥。"
      ].filter(Boolean).join(" ");
    }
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
      for (const bar of plot.querySelectorAll(".gt-rx")) {
        const {start,end} = bar.dataset;
        bar.classList.toggle("gt-covered", start <= day.date && day.date <= (end || start));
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
          links.append(button(link.title + " ›", "開啟 " + link.title + " 報告", () => callbacks.report(link.report)));
        nodes.push(links);
      }
      const active = model.visibleRx.filter(m => intersects(m, day.date) || m.date === day.date);
      if (active.length) nodes.push(el("h4", "", state.mechanism ?
        "當日處方 · " + classes.get(state.mechanism) : "當日開立或涵蓋當日的處方"));
      for (const m of active) {
        const item = button("", rxTitle(m), () => callbacks.soap(m.visit_id));
        item.className = "gt-prescription";
        item.append(el("strong", "", rxLabel(m)), badges(m), el("small", "", period(m)));
        if (m.oral) item.append(el("small","","口服藥用途請核對病歷"));
        nodes.push(item);
      }
      if (!active.length && state.mechanism)
        nodes.push(el("small","","當日未見符合篩選的處方。"));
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
          const cx = x(entry.day.date);
          let track = ends.findIndex(end => end <= cx - 14);
          if (track < 0) track = ends.length;
          ends[track] = cx + 17;
          paint(entry, cx, top + 13 + track*26);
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
      const icons = {
        oct:"M-8 -4Q-4 -6 -2 -3T2 -3Q4 -6 8 -4 M-8 0Q0 4 8 0 M-8 4H8",
        vf:"M0 -8V8M-8 0H8M-7 0A7 7 0 1 0 7 0A7 7 0 1 0 -7 0M-3 -3h.1M3 3h.1",
        color:"M-8 -4H-4L-2 -6H2L4 -4H8V6H-8Z M3 1a3 3 0 1 1 -6 0a3 3 0 1 1 6 0"
      };
      for (const kind of Object.keys(label)) {
        const links = rows.flatMap(day => day.links.filter(link => link.report.kind === kind).map(link => ({day,...link})));
        lane(label[kind], links, ({day, report, title}, cx, cy) => {
          mark(day, cx, cy, "gt-report", day.date + " 開啟 " + title + " 報告", {"data-kind":kind},
            () => callbacks.report(report), svg("rect", {x:-14,y:-11,width:28,height:22,rx:4}),
            svg("path", {d:icons[kind]}));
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
        const tracks = [];
        for (const item of items.sort((a,b) => a.day.date.localeCompare(b.day.date))) {
          const left = x(item.day.date), right = x(item.end);
          // End-to-start refills can touch. Preserve each endpoint and separate actual overlaps.
          let track = tracks.find(row => row.at(-1).limit <= left);
          if (!track) tracks.push(track = []);
          track.push({...item, left, right, limit:Math.max(left+12, right+(item.m.end ? 0 : 6))});
        }
        const height = Math.max(38, tracks.length*24 + 4);
        const mid = top + height/2;
        const caption = svg("g", {class:"gt-drug-label", "data-drug":rx.drug});
        axis.append(caption);
        text(caption, 10, mid-2, rx.drug, "gt-lane");
        const classNames = keys.map(key => classLabel(key,rx));
        if (split && keys[1] === "beta") classNames[1] = "β";
        if (split && keys[1] === "alpha") classNames[1] = "α";
        text(caption, 10, mid+12, classNames.join(" + ") + (rx.oral ? " · 口服" : ""), "gt-drug-sub");
        keys.forEach((key,i) => caption.append(svg("rect", {x:1,y:mid-13+i*14,width:4,
          height:split ? 12 : 26,rx:2,"data-mechanism":key})));
        for (const [row, track] of tracks.entries()) {
          const cy = mid + (row-(tracks.length-1)/2)*24;
          for (const [index,{day,m,left,right}] of track.entries()) {
            const length = right-left;
            const before = index ? Math.min(6,(left-track[index-1].right)/2) : 6;
            const after = index+1 < track.length ? Math.min(6,(track[index+1].left-right)/2) : 6;
            const bar = mark(day,left,cy,"gt-rx",rxTitle(m),{"data-drug":m.drug,"data-start":m.start,
              "data-end":m.end,"data-mechanisms":keys.join(" "),"data-oral":!!m.oral},
              () => callbacks.soap(m.visit_id),svg("rect",{x:-before,y:-11,width:length+before+after,height:22,class:"gt-hit"}));
            bar.classList.toggle("gt-covered",intersects(m,selected.date));
            keys.forEach((key,i) => {
              const attrs = {class:"gt-band","data-mechanism":key};
              bar.append(m.end ? svg("rect",{...attrs,x:length < 4 ? (length-4)/2 : 0,
                y:split ? i*10-9 : -9,width:Math.max(4,length),height:split ? 8 : 18,rx:2})
                : svg("path",{...attrs,d:!split ? "M0 -8L7 0L0 8L-7 0Z" :
                  i ? "M-7 1L0 9L7 1Z" : "M-7 -1L0 -9L7 -1Z"}));
            });
            if (length >= 32) {
              const tag = (m.oral ? "口服" : m.eye || "?") + (m.chronic && length >= 66 ? " 慢箋" : "");
              text(bar, length/2, 4, tag);
            }
          }
        }
        top += height;
        rule(top, "gt-divider");
      }
      note.hidden = !model.lanes.length;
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
      const drugs = model.visibleRx.filter(m => intersects(m, day.date)).map(rxLabel);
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
      filterDrugs();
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
  return {mount, badges, rxLabel, rxTitle, compareDrugs};
})();
