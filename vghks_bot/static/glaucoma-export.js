"use strict";
window.GlaucomaExport = (() => {
  const {el,div,week,acuityText,documentFor,tabsFor,scriptFor,serialize} = ClinicalExport;
  const {labels,procedures} = GlaucomaTrend;
  const group = (...parts) => JSON.stringify(parts);

  // Keys are scoped to this patient's view. Replaced files or changed results
  // must not inherit an explicit selection from an earlier revision.
  function selection(course,data,view) {
    const items = new Map(), groups = new Map(), visible = new Set();
    const live = new Set(data.dates.filter(day => !view.folded.has(day.date)).map(day => day.date));
    const readings = new Set(data.dates.flatMap(day => day.measurements));
    const prescriptions = new Set(data.medications);
    const events = new Set(data.dates.flatMap(day => (day.events || []).map(item => item.id)));
    function add(id,entry,show,...keys) {
      items.set(id,entry);
      if (show) {
        visible.add(id);
        keys.push(group("day",entry.date));
      }
      for (const key of keys) {
        if (!groups.has(key)) groups.set(key,[]);
        groups.get(key).push(id);
      }
    }
    for (const {date,measurements,reports,events:entries=[]} of course.dates) {
      const seen = new Map();
      for (const measurement of measurements) {
        const key = group(date,measurement);
        const nth = seen.get(key) || 0;
        seen.set(key,nth+1);
        add(group("value",key,nth),{date,measurement},live.has(date) && readings.has(measurement),
          group("reading",date,measurement.side,measurement.exam));
      }
      for (const report of reports) {
        const shown = live.has(date) && !view.hidden.has(report.kind) && !view.collapsed.has(report.kind);
        for (const file of report.images) {
          const key = group("file",report.id,file.digest);
          add(key,{date,report,file},shown,key,group("report",report.id),...shown ? [group("col",report.kind)] : []);
        }
      }
      for (const event of entries) {
        add(group("procedure",event.id,date,event.kind,event.label,event.eye),{date,event},
          live.has(date) && events.has(event.id),group("event",event.id));
      }
    }
    for (const rx of GlaucomaTrend.issued(course.medications)) {
      const id = group("rx",rx.manual ? rx.id : rx.visit_id,rx.row_index,rx.drug,rx.start,rx.end,rx.eye,
        rx.frequency,rx.months,rx.double,rx.extra,rx.mechanisms,rx.oral);
      const shown = live.has(rx.date) && prescriptions.has(rx);
      const keys = rx.manual ? [group("event",rx.id)] : shown ? [group("meds",rx.date)] : [];
      add(id,{date:rx.date,rx},shown,...keys);
    }
    // Like IVI, follow currently open rows until cleared, then preserve only
    // explicitly chosen items. Partial refreshes may temporarily omit a choice.
    const choices = view.choices ??= new Map();
    let selected;
    function refresh() {
      selected = new Set();
      for (const id of items.keys()) {
        if (choices.get(id) ?? (view.autoPick!==false && visible.has(id))) selected.add(id);
      }
    }
    refresh();
    function reset(auto) {
      view.autoPick=auto;
      choices.clear();
      refresh();
    }
    function edit(parts,on) {
      for (const id of groups.get(group(...parts)) || []) choices.set(id,on);
      refresh();
    }
    function sync(input) {
      const keys = groups.get(group(...input.pickGroup)) || [];
      const n = keys.reduce((n,k)=>n+selected.has(k),0);
      input.disabled = !keys.length;
      input.checked = !!n && n===keys.length;
      input.indeterminate = !!n && n!==keys.length;
    }
    function summary() {
      const hidden = [...selected].filter(id => !visible.has(id)).length;
      return {count:selected.size,hidden};
    }
    function prepare(asset,valid) {
      const dates = new Map();
      const formulary = new Set((course.manual_drugs || []).map(m=>m.drug));
      const drugs = new Map(), surgeries = new Map();
      for (const id of selected) {
        const {date,report,file,measurement,rx,event} = items.get(id);
        if (!dates.has(date)) dates.set(date,{date,images:[],measurements:[],medications:[],events:[]});
        const row = dates.get(date);
        if (report) row.images.push({kind:report.kind,report:report.id,name:labels[report.kind],
          mime:file.mime,url:asset(report,file)});
        if (measurement) row.measurements.push(measurement);
        if (rx) {
          if (rx.manual && !formulary.has(rx.drug) && !drugs.has(rx.drug))
            drugs.set(rx.drug,"自訂藥物 "+(drugs.size+1));
          row.medications.push(rx);
        }
        if (event) {
          if (event.manual && event.kind==="other" && !surgeries.has(event.label))
            surgeries.set(event.label,"其他手術 "+(surgeries.size+1));
          row.events.push(event);
        }
      }
      const rows = [...dates.values()].sort((a,b)=>a.date.localeCompare(b.date));
      const {count,hidden} = summary();
      const counts = rows.length+" 個日期 · 已選 "+count+" 項"+(hidden ? "（含隱藏 "+hidden+" 項）" : "");
      const summaryLines = rows.map(r=>[r.date,...Object.keys(labels).map(k=>{
        const n=r.images.filter(image=>image.kind===k).length;
        return n && labels[k]+" × "+n;
      }),r.measurements.length && r.measurements.length+" 筆量測",r.medications.length && r.medications.length+" 筆開立",
      r.events.length && r.events.length+" 筆手術與處置"]
        .filter(Boolean).join("　"));
      const customNames = [...drugs,...surgeries].map(([name,alias])=>alias+"　"+name);
      return ClinicalExport.prepare({rows,filename:"Glaucoma-course.html",tool:"glaucoma",
        summary:counts,summaryLines,valid,customNames,
        build:(pages,absolute,assets,names)=>build(pages,absolute,assets,names ? null : {drugs,surgeries})});
    }
    return {edit,sync,summary,prepare,all:()=>reset(true),clear:()=>reset(false)};
  }

  // Project only display fields. Custom names require a separate opt-in.
  // Source narratives, notes, original keys, digests and URLs stay local.
  function measurementFor(m) {
    const pressure=m.exam.startsWith("IOP");
    const raw=pressure ? (Number.isFinite(m.value) ? String(m.value) : "非標準文字已隱去") : acuityText(m.raw);
    const value=Number.isFinite(m.value) ? m.value : null;
    return {side:m.side,exam:m.exam,raw,value,unit:pressure ? "mmHg" : "",
      correction:m.correction==="glasses" ? "glasses" : ""};
  }
  function medicationFor(m,dateFor,aliases) {
    const drug = (m.manual && aliases?.drugs.get(m.drug)) || m.drug;
    return {drug,manual:!!m.manual,eye:m.eye,oral:m.oral,mechanisms:m.mechanisms,ingredients:m.manual ? [] : m.ingredients,
      frequency:/^(?:Q[DHS]|[BQT]ID|Q\d{1,2}H|HS|PRN|STAT)$/i.test(m.frequency) ? m.frequency : "",
      start:dateFor(m.start),end:dateFor(m.end),date:dateFor(m.date),chronic:m.chronic,months:m.months,
      estimated:m.estimated,double:m.double,extra:m.extra && {start:dateFor(m.extra.start),end:dateFor(m.extra.end)}};
  }
  function procedureFor(item,aliases) {
    const kind = item.kind;
    const label = item.manual && kind==="other" ? aliases?.surgeries.get(item.label) || item.label : procedures[kind];
    const source = ["order","surgery"].includes(item.source) ? item.source : "";
    return {kind,label,eye:item.eye,manual:!!item.manual,source};
  }

  // Copied into the downloaded page. The data is in inert text, never script.
  function portable(navigate) {
    const model = JSON.parse(document.getElementById("course").textContent);
    const timeline = document.getElementById("timeline"), chart = document.getElementById("chart");
    const figures = [...timeline.querySelectorAll("figure")];
    const dialog = document.querySelector("dialog"), image = dialog.querySelector("img");
    const title = dialog.querySelector("strong"), pages = [...dialog.querySelectorAll("[data-step]")];
    let trend;
    function open(report,index=0) {
      const figure=figures[report.index], images=[...figure.querySelectorAll("img")];
      function show(n) {
        image.src=images[n].src;
        title.textContent=figure.querySelector("figcaption").textContent+" · "+(n+1)+" / "+images.length;
        for (const btn of pages) {
          btn.hidden=images.length<2;
          btn.onclick=()=>show((n+Number(btn.dataset.step)+images.length)%images.length);
        }
        image.classList.remove("full");
        dialog.scrollTop=0;
      }
      show(index);
      dialog.showModal();
    }
    image.onclick=()=>image.classList.toggle("full");
    dialog.querySelector("[data-close]").onclick=()=>dialog.close();
    dialog.onclose=()=>image.removeAttribute("src");
    dialog.onkeydown=e=>{
      if (e.key==="ArrowLeft" || e.key==="ArrowRight") pages[Number(e.key==="ArrowRight")].click();
    };
    figures.forEach((figure,i)=>figure.querySelectorAll("button").forEach((btn,j)=>btn.onclick=()=>open({index:i},j)));
    const dateLabel = iso => model.absolute ? iso : Math.round((Date.parse(iso)-Date.UTC(2000,0,1))/60480000)/10+" 週";
    const jump=navigate(()=>{
      if (trend) trend.update(model);
      else trend=GlaucomaTrend.mount(chart,model,{
        dateLabel,report:open,day:date=>jump(model.dates.findIndex(d=>d.date===date))
      },{initialDay:"first"});
    });
  }

  function build(rows,absolute,assets,aliases) {
    const {doc,nonce}=documentFor("青光眼病程",assets.css);
    const zero=rows[0].date, offset=Date.UTC(2000,0,1)-Date.parse(zero);
    const dateFor=iso=>!iso || absolute ? iso : new Date(Date.parse(iso)+offset).toISOString().slice(0,10);
    const model={dates:[],medications:[],absolute}, pixels=[];
    const main=el("main"),head=el("header"),timeline=el("section"),chart=el("section");
    head.append(el("h1","青光眼病程"),el("span",rows.length+" 個日期 · 首個選取日為第 0 週"));
    head.append(tabsFor(timeline,chart));
    main.append(head,timeline,chart);
    let index=0;
    for (const row of rows) {
      const article=el("article"), info=div("values"), deck=div("deck");
      const when=week(row.date,zero)+(absolute ? "　"+row.date : "");
      const measurements=row.measurements.map(measurementFor), reports=[];
      const events=row.events.map(item=>procedureFor(item,aliases));
      model.dates.push({date:dateFor(row.date),measurements,reports,events});
      info.append(el("h2",when));
      for (const m of measurements) {
        info.append(el("span",[m.side,m.exam==="Va"?"VA":m.exam,m.raw,m.unit].filter(Boolean).join(" ")));
      }
      article.append(info);
      for (const event of events) info.append(div("procedure",GlaucomaTrend.eventLabel(event)));
      for (const m of row.medications) {
        const rx=medicationFor(m,dateFor,aliases);
        model.medications.push(rx);
        info.append(div("rx",el("b",GlaucomaTrend.rxLabel(rx)),GlaucomaTrend.badges(rx)));
      }
      for (const kind of Object.keys(labels)) {
        const list=row.images.filter(img=>img.kind===kind);
        for (const id of new Set(list.map(img=>img.report))) {
          const figure=el("figure"), caption=labels[kind]+" · "+when;
          reports.push({kind,index:index++});
          figure.append(el("figcaption",caption));
          for (const item of list.filter(img=>img.report===id)) {
            const button=el("button"),image=el("img");
            image.dataset.pixels="";
            image.alt=caption;
            image.loading="lazy";
            pixels.push(item.pixels);
            button.append(image);
            figure.append(button);
          }
          deck.append(figure);
        }
      }
      if (deck.children.length) article.append(deck);
      timeline.append(article);
    }
    const dialog=el("dialog"),controls=el("header"),photo=el("img");
    for (const [step,text] of [[-1,"上一張"],[1,"下一張"]]) {
      const btn=el("button",text);
      btn.dataset.step=step;
      controls.append(btn);
    }
    const close=el("button","關閉");
    close.dataset.close="";
    controls.prepend(el("strong"));
    controls.append(close);
    photo.alt="放大影像";
    dialog.append(controls,photo);
    const data=el("div",JSON.stringify(model));
    data.id="course";data.hidden=true;
    const script=scriptFor(nonce,assets.trend,portable);
    doc.body.append(main,dialog,data,script);
    return serialize(doc,pixels);
  }
  return {selection};
})();
