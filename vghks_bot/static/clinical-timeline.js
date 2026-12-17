"use strict";

// Both specialties mount the same sticky grid. The caller owns the rows,
// column content, dates and export selection for the current patient.
window.ClinicalTimeline = (() => {
  function el(tag, cls = "", text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function box(cls, ...items) {
    const div = el("div", cls);
    div.append(...items);
    return div;
  }
  function action(text, run, cls, title) {
    const button = el("button", cls, text);
    button.type = "button";
    button.onclick = run;
    if (title) {
      button.title = title;
      button.setAttribute("aria-label", title);
    }
    return button;
  }
  function select(values, current, title) {
    const field = el("select");
    field.setAttribute("aria-label", title);
    for (const [value, name] of Object.entries(values)) field.add(new Option(name, value));
    field.value = current;
    return field;
  }
  function jumpTo(timeline,index) {
    const heads = timeline.querySelectorAll(".rt-column"), target = heads[index];
    if (!target) return;
    timeline.querySelector(".rt-scroll").scrollLeft = target.offsetLeft-heads[0].offsetLeft;
    target.querySelector(".rt-column-head").focus({preventScroll:true});
  }
  function layout(timeline,columns,reconcile,left=0,targetKey) {
    const body = timeline.querySelector(".rt-scroll"), heads = columns.map(c=>c.head);
    // Both grids use the same tracks. Only the body scrolls horizontally, leaving
    // the header sticky in the document without nesting a second vertical viewport.
    const tracks = columns.map(c=>c.collapsed ? "var(--rt-fold)" : "var(--rt-width)");
    if (!tracks.length) tracks.push("1fr");
    timeline.style.setProperty("--rt-tracks", ["var(--rt-rail)",...tracks].join(" "));
    timeline.classList.toggle("rt-only",columns.filter(c=>!c.collapsed).length===1);
    timeline.querySelector(".rt-head-viewport")?.remove();
    timeline.querySelector(":scope > .rt-blank")?.remove();
    reconcile();
    if (columns.length) {
      const step = direction => {
        const offset = body.scrollLeft;
        const stops = heads.map(h=>h.offsetLeft-heads[0].offsetLeft);
        const to = direction>0 ? stops.find(x=>x>offset+2) : stops.findLast(x=>x<offset-2);
        body.scrollLeft = to ?? (direction>0 ? body.scrollWidth : 0);
      };
      const prev = action("",()=>step(-1),"rt-shift","上一欄");
      const next = action("",()=>step(1),"rt-shift","下一欄");
      const jump = select({"":"滾輪橫移",...Object.fromEntries(columns.map((c,i)=>
        ["c"+i,c.caption]))},"","跳至檢查欄");
      jump.title = "在欄標上使用滾輪橫移，或選擇檢查快速定位";
      jump.onchange = ()=>{
        if (!jump.value) return;
        jumpTo(timeline,Number(jump.value.slice(1)));
        jump.value = "";
      };
      const control = box("rt-navigate",prev,jump,next);
      const row = box("rt-head-row",control,...heads);
      const head = box("rt-head-viewport",row);
      timeline.prepend(head);
      const sync = ()=>{head.scrollLeft = body.scrollLeft;};
      body.onscroll = sync;
      head.addEventListener("focusin",e=>{
        const target = e.target.closest(".rt-column");
        if (!target) return;
        const start = target.offsetLeft-heads[0].offsetLeft;
        const end = start+target.offsetWidth+control.offsetWidth-body.clientWidth;
        if (start<body.scrollLeft) body.scrollLeft = start;
        else if (end>body.scrollLeft) body.scrollLeft = end;
        sync();
      });
      const pan = event=>{
        if (event.ctrlKey || event.metaKey || event.altKey) return;
        const amount = Math.abs(event.deltaX)>Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
        const before = body.scrollLeft;
        body.scrollLeft += amount*(event.deltaMode===1 ? 32 : event.deltaMode===2 ? body.clientWidth : 1);
        if (before!==body.scrollLeft) {
          event.preventDefault();
          sync();
        }
      };
      head.addEventListener("wheel",pan,{passive:false});
      body.onwheel=event=>{if (event.shiftKey) pan(event);};
      body.scrollLeft = left;
      const target = columns.find(c=>c.key===targetKey);
      if (target) jumpTo(timeline,columns.indexOf(target));
      sync();
    } else body.onscroll=body.onwheel=null;
  }

  // Keep the date picker independent from the click target that folds the day.
  function day(date,folded,fold,pick) {
    const row = el("article","rt-day");
    row.dataset.date = date;
    const collapse = action(folded ? date : "",()=>{
      const top = row.getBoundingClientRect().top;
      const next = fold();
      if (!next) return;
      window.scrollBy(0,next.getBoundingClientRect().top-top);
      next.querySelector(".rt-fold-date")?.focus({preventScroll:true});
    },folded ? "rt-fold-date" : "rt-link rt-fold-date",(folded ? "展開 " : "收合 ")+date);
    collapse.setAttribute("aria-expanded",String(!folded));
    if (folded) {
      row.classList.add("rt-folded-day");
      row.append(collapse);
    } else {
      row.append(box("rt-rail",box("rt-row rt-date",collapse,pick)));
    }
    return row;
  }
  function focusDay(timeline,row) {
    const target = row?.querySelector(".rt-fold-date");
    if (!target) return;
    target.focus({preventScroll:true});
    const head = timeline.querySelector(".rt-head-viewport");
    target.style.scrollMarginTop = (head?.offsetHeight || 0)+4+"px";
    target.scrollIntoView({block:"start",inline:"nearest"});
  }

  function reportExpansion(control,reports,expanded,render) {
    // OU reports can appear twice. Only touch reports in the visible rows and columns.
    const ids = new Set(reports.filter(r=>r.images.length>1).map(r=>r.id));
    const allOpen = ids.size>0 && [...ids].every(id=>expanded.has(id));
    control.disabled = !ids.size;
    control.textContent = allOpen ? "收合所有報告" : "展開所有報告";
    control.setAttribute("aria-expanded",String(allOpen));
    control.onclick = ()=>{
      for (const id of ids) {
        if (allOpen) expanded.delete(id);
        else expanded.add(id);
      }
      render();
    };
  }
  return {day,layout,jumpTo,focusDay,reportExpansion};
})();
