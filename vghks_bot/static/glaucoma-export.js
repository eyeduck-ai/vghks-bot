"use strict";
window.GlaucomaExport = (() => {
  const {el,div,week,acuityText,paperFor,visitFor,timelineOptions,scriptFor,serialize} = ClinicalExport;
  const {labels,procedures,reportMetrics,metricText,withDifferences} = GlaucomaTrend;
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
        if (report) {
          // Only the chosen image's effective readings travel with its masked pixels.
          const metrics = reportMetrics(report,file,view.eye).map(({name,eye,value,unit,verified,page=1})=>({
            name,eye,value,unit,verified:!!verified,page
          })).filter(m=>Number.isSafeInteger(m.page) && m.page>0);
          row.images.push({kind:report.kind,report:report.id,name:labels[report.kind],
            mime:file.mime,url:asset(report,file),metrics});
        }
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
        const sources=r.images.filter(image=>image.kind===k);
        const metrics=sources.flatMap(image=>image.metrics);
        const pending=metrics.filter(m=>!m.verified).length;
        return sources.length && labels[k]+" × "+sources.length+
          (metrics.length ? "（含 "+metrics.length+" 筆數據"+(pending ? "，"+pending+" 筆待核對" : "")+"）" : "");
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
  function portable() {
    const model = JSON.parse(document.getElementById("course")?.textContent || "{}");
    const timeline = sourceTimeline(), chart = document.getElementById("chart");
    const figures = [...timeline.querySelectorAll("figure")];
    let trend;
    // Each exam owns its current page, including when opened from a chart marker.
    const openReports = figures.map(figure=>{
      const photos=[...figure.querySelectorAll(".photo")];
      const counter=figure.querySelector("output"), count=photos.length;
      const caption=figure.querySelector("figcaption strong").textContent;
      let current=0;
      function select(index) {
        const previous=photos[current];
        current=index;
        previous.classList.remove("current");
        const photo=photos[current];
        photo.classList.add("current");
        if (counter) counter.textContent=(current+1)+" / "+count;
        if (previous===document.activeElement) photo.focus({preventScroll:true});
      }
      const open=(index,fromTimeline)=>viewPhotos(photos,index,fromTimeline,n=>{
        const page=photos[n].dataset.page;
        return caption+(page ? " · 第 "+page+" 頁" : "");
      },select);
      photos.forEach((photo,index)=>{photo.onclick=()=>open(index,true);});
      for (const link of figure.querySelectorAll(".paper-metrics button"))
        link.onclick=()=>open(Number(link.dataset.frame),true);
      photoStrip(figure,photos,()=>current,select);
      select(0);
      figure.classList.add("ready");
      return (index=current)=>open(index,false);
    });
    const dateLabel = iso => model.absolute ? iso : Math.round((Date.parse(iso)-Date.UTC(2000,0,1))/60480000)/10+" 週";
    const {jump,dayLabel}=navigate(()=>{
      if (trend) trend.update(model);
      else trend=GlaucomaTrend.mount(chart,model,{
        dateLabel,dayLabel,report:report=>openReports[report.index](),
        metric:(report,file)=>openReports[report.index](file.index),
        day:jump && (date=>jump(model.dates.findIndex(d=>d.date===date)))
      },{initialDay:"first"});
    });
  }

  function readingsFor(measurements) {
    const readings=div("readings");
    for (const eye of new Set(["OD","OS",...measurements.map(m=>m.side)])) {
      const items=measurements.filter(m=>m.side===eye);
      if (!items.length) continue;
      const group=div("acuity",el("strong",eye || "未分眼"));
      group.dataset.eye=eye;
      const names={Va:"VA",VAcC:"VAcC","IOP-recheck":"複測",
        "IOP-pneumo":items.some(m=>m.exam==="IOP")?"IOP-pneumo":"IOP"};
      for (const m of items) {
        const line=el("span",(names[m.exam] || m.exam)+" ");
        const value=m.correction==="glasses" ? m.raw.replace(/\s+c\s+glasses$/i," 戴鏡") : m.raw;
        line.append(el("b",[value,m.unit].filter(Boolean).join(" ")));
        group.append(line);
      }
      readings.append(group);
    }
    return readings;
  }

  function treatmentsFor(events,medications) {
    const strip=el("section");
    strip.className="treatments";
    strip.setAttribute("aria-label","當日處置與用藥");
    if (events.length) {
      const procedures=div("procedures");
      for (const event of events) procedures.append(div("procedure",GlaucomaTrend.eventLabel(event)));
      strip.append(procedures);
    }
    if (medications.length) {
      const prescriptions=div("prescriptions");
      for (const rx of medications) {
        const item=div("rx");
        if (!rx.manual) item.append(el("small","開立"));
        item.append(el("b",GlaucomaTrend.rxLabel(rx)),GlaucomaTrend.badges(rx));
        prescriptions.append(item);
      }
      strip.append(prescriptions);
    }
    return strip;
  }

  function reportFor(images,label,when,pixels,report) {
    const figure=el("figure"), bar=el("figcaption");
    const name=el("strong",label);
    name.append(el("span"," · "+when));
    const caption=name.textContent;
    bar.append(name);
    if (images.length>1) {
      const pager=div("pager");
      for (const step of [-1,1]) {
        const button=el("button",step<0?"‹":"›");
        button.dataset.step=step;
        button.setAttribute("aria-label",caption+(step<0?" 上一張":" 下一張"));
        if (step===1) pager.append(el("output"));
        pager.append(button);
      }
      bar.append(pager);
    }
    figure.append(bar);
    images.forEach((item,i)=>{
      const button=el("button"), image=el("img");
      button.className="photo";
      if (item.page) button.dataset.page=item.page;
      const file={index:i};
      report.images.push(file);
      const metrics=item.metrics.filter(m=>m.page===(item.page || 1));
      if (metrics.length) {
        file.capture={metrics};
        if (item.page) file.page=item.page;
        const readings=div("paper-metrics");
        if (item.page) readings.append(el("strong","第 "+item.page+" 頁"));
        for (const m of withDifferences(metrics)) {
          const state=m.verified ? "已核對" : "待核對";
          const link=el("button",metricText(m)+" · "+state);
          if (m.source) link.dataset.difference="true";
          link.title="開啟來源影像";
          link.dataset.verified=m.verified;
          link.dataset.frame=i;
          readings.append(link);
        }
        figure.append(readings);
      }
      image.dataset.pixels="";
      image.alt=caption+" · "+(i+1)+" / "+images.length;
      image.loading="lazy";
      pixels.push(item.pixels);
      button.append(image);
      figure.append(button);
    });
    return figure;
  }

  function build(rows,absolute,assets,aliases) {
    const {doc,nonce,main,head,timeline,chart,headings,board,zero}=
      paperFor("青光眼病程",rows,assets.css,"日期與量測",assets.views);
    const offset=Date.UTC(2000,0,1)-Date.parse(zero);
    const dateFor=iso=>!iso || absolute ? iso : new Date(Date.parse(iso)+offset).toISOString().slice(0,10);
    const model={dates:[],medications:[],absolute}, pixels=[];
    timeline.classList.add("course-table");
    const kinds=new Set(rows.flatMap(row=>row.images.map(img=>img.kind)));
    const columns=Object.keys(labels).filter(k=>kinds.size && (k!=="pachometry" || kinds.has(k)));
    if (columns.length) timeline.style.setProperty("--count",columns.length);
    else if (rows.some(row=>row.events.length || row.medications.length))
      headings.append(div("when",el("span","當日處置與用藥")));
    for (const kind of columns) {
      const button=el("button",labels[kind]);
      button.setAttribute("aria-expanded","true");
      button.title="收合或展開 "+labels[kind];
      headings.append(button);
    }
    let index=0;
    for (const row of rows) {
      const {article,when:heading}=visitFor(row,zero,absolute), info=div("values");
      const when=week(row.date,zero)+(absolute ? "　"+row.date : "");
      const measurements=row.measurements.map(measurementFor), reports=[];
      const events=row.events.map(item=>procedureFor(item,aliases));
      const medications=row.medications.map(m=>medicationFor(m,dateFor,aliases));
      model.medications.push(...medications);
      model.dates.push({date:dateFor(row.date),measurements,reports,events});
      info.append(heading);
      if (measurements.length) info.append(readingsFor(measurements));
      article.append(info);
      board.append(article);
      const exams=row.images.length ? columns : [];
      for (const [col,kind] of exams.entries()) {
        const cell=div("exam"), groups=new Map();
        cell.dataset.kind=kind;
        cell.dataset.col=col;
        cell.setAttribute("aria-label",labels[kind]);
        for (const image of row.images) {
          if (image.kind!==kind) continue;
          if (!groups.has(image.report)) groups.set(image.report,[]);
          groups.get(image.report).push(image);
        }
        let number=0;
        for (const images of groups.values()) {
          const label=labels[kind]+(groups.size>1?" "+(++number):"");
          const report={kind,index:index++,images:[]};
          reports.push(report);
          cell.append(reportFor(images,label,when,pixels,report));
        }
        if (!groups.size) cell.classList.add("empty");
        article.append(cell);
      }
      if (events.length || medications.length) article.append(treatmentsFor(events,medications));
    }
    timelineOptions(head,timeline);
    if (pixels.length) timeline.append(el("footer","點圖放大，左右滑動或按方向鍵翻頁。雙指縮放，放大後單指拖曳。按 Esc 或 × 返回。"));
    const script=scriptFor(nonce,assets.trend,portable);
    doc.body.append(main);
    if (assets.views?.chart !== false) {
      const data=el("div",JSON.stringify(model));
      data.id="course";data.hidden=true;
      doc.body.append(data);
    }
    doc.body.append(script);
    return serialize(doc,pixels);
  }
  return {selection};
})();
