"use strict";

// Offline, patient-scoped chart. Dates stay in UTC calendar days even on a non-Taiwan host.
window.RetinaTrend = (() => {
  const sides = ["OD","OS"];
  const zones = Object.freeze({
    CST:"CST",
    ParaSuperior:"內圈上方", ParaInferior:"內圈下方", ParaNasal:"內圈鼻側", ParaTemporal:"內圈顳側",
    PeriSuperior:"外圈上方", PeriInferior:"外圈下方", PeriNasal:"外圈鼻側", PeriTemporal:"外圈顳側"
  });
  const regions = Object.keys(zones).filter(key=>key!=="CST");
  // A shared OU image needs an explicit eye on each reading.
  function reading(raw,item,side) {
    if (!raw) return null;
    const name=raw.name, eye=raw.eye || item.eye;
    if (typeof name!=="string" || !Object.hasOwn(zones,name) || !sides.includes(eye) ||
        (item.eye!==eye && item.eye!=="OU") || (sides.includes(side) && side!==eye) ||
        (raw.unit!=null && raw.unit!=="µm")) return null;
    if (typeof raw.value!=="number" && !(typeof raw.value==="string" && /^\d{1,4}$/.test(raw.value))) return null;
    const value=Number(raw.value);
    if (!Number.isInteger(value) || value<1 || value>9999) return null;
    return {...raw,eye,value,verified:raw.verified===true};
  }
  // Deduplicate within a report and zone, keeping each source for drill-down.
  function readings(report,side) {
    const groups=new Map();
    for (const [index,item] of report.images.entries()) {
      for (const raw of item.metrics || []) {
        const metric=reading(raw,item,side);
        if (!metric) continue;
        const key=metric.name+"-"+metric.eye+"-"+metric.value;
        if (!groups.has(key)) groups.set(key,new Map());
        const group=groups.get(key), id=item.id ?? item;
        if (!group.has(id) || metric.verified) group.set(id,{item,metric,index});
      }
    }
    return [...groups.values()].map(group=>{
      const sources=[...group.values()];
      const best=sources.find(source=>source.metric.verified) || sources[0];
      return {...best,sources};
    });
  }
  const time = date=>Date.parse(date)/86400000;
  const absolute = date=>/^\d{4}-\d{2}-\d{2}$/.test(date);
  const sideLabel = side=>side==="Color" ? "" : side || "眼別待核對";
  const svgNS = "http://www.w3.org/2000/svg";
  function svg(tag, attrs, text) {
    const node = document.createElementNS(svgNS,tag);
    for (const [k,v] of Object.entries(attrs)) node.setAttribute(k,v);
    if (text!=null) node.textContent = text;
    return node;
  }
  function el(tag, cls, ...children) {
    const node = document.createElement(tag);
    node.className = cls;
    node.append(...children);
    return node;
  }
  function box(cls,...children) { return el("div",cls,...children); }
  function button(label, fn, title=label) {
    const control = el("button","",label);
    control.type = "button";
    control.onclick = fn;
    control.title = title;
    return control;
  }
  function vaReading(entry) {
    const raw=String(entry.va), eye=entry.eye;
    const reading={eye,raw,value:null};
    if (!sides.includes(eye)) return reading;
    const source=raw.trim().replace(/\s+c\s+glasses$/i,"");
    // Do not confuse multiple readings, limits or ranges with a single acuity.
    const fraction=/^(20|6|3)\s*\/\s*(\d+(?:\.\d+)?)$/.exec(source);
    const decimal=fraction ? +fraction[1]/+fraction[2] : /^(?:\d+(?:\.\d+)?|\.\d+)$/.test(source) ? +source : NaN;
    if (Number.isFinite(decimal) && decimal>0) {
      reading.value=decimal;
      if (!fraction) {
        const denominator=20/decimal, rounded=+denominator.toFixed(1);
        if (Number.isFinite(rounded) && rounded>0)
          reading.snellen=(Math.abs(rounded-denominator)>.00001 ? "≈ " : "")+"20/"+rounded;
      }
    } else {
      const level=/^(CF|FC|HM|LP|NLP|PL|NPL)(?:\s*(?:\+|\(\+\)|(?:at\s*|@\s*)?(?:face|\d+(?:\.\d+)?\s*(?:m|cm|ft))))?$/i.exec(source)?.[1].toUpperCase();
      if (level) reading.level=({FC:"CF",PL:"LP",NPL:"NLP"})[level] || level;
    }
    return reading;
  }
  const logMar=decimal=>-Math.log10(decimal);
  const logLabel=value=>value.toFixed(2).replace(/^-0\.00$/,"0.00");
  function visits(api,eye) {
    const matches = side=>eye==="all" || side===eye || side==="OU";
    const days = [];
    for (const row of api.rows()) {
      // Portable reports can expose a relative week label without a calendar date.
      const day = {date:row.date,t:absolute(row.date) ? time(row.date) : row.t,
        va:[],reports:[],events:row.events.filter(e=>matches(e.eye))};
      for (const name of Object.keys(zones)) day[name]=[];
      for (const entry of row.acuity) {
        if (entry.va!=null && entry.va!=="" && matches(entry.eye)) day.va.push(vaReading(entry));
      }
      const reports = new Map();
      for (const report of row.reports) {
        const side = report.side;
        if (side!=="Color" && !matches(side)) continue;
        const images = report.images.filter(item=>matches(item.eye) || !item.eye);
        if (report.images.length && !images.length) continue;
        const label = api.examLabels.get(report.name) || report.name;
        if (!reports.has(report.id)) reports.set(report.id,{label,items:[]});
        const first = images[0];
        const open = (item,name)=>item ? api.editImage(row,report,side,item,name) : api.readText(row,report);
        reports.get(report.id).items.push({side,count:images.length,open:()=>open(first)});
        if (api.supportsCst && label==="OCT") {
          for (const {item,metric} of readings(report,side)) {
            const name=metric.name;
            if (matches(metric.eye)) day[name].push({eye:metric.eye,value:metric.value,
              verified:!!metric.verified,open:()=>open(item,name)});
          }
        }
      }
      day.reports = [...reports.values()];
      if (day.va.length || day.events.length || day.reports.length) days.push(day);
    }
    return days;
  }
  // Ticks are always ordered from the top of the plot to the bottom.
  function vaScale(values,log) {
    if (!log) {
      const ticks=[1,.8,.6,.4,.2,.1,.05];
      const high=Math.max(1,...values), low=Math.min(.05,...values);
      if (high>2) ticks.unshift(high);
      else for (let n=6;n<=Math.ceil(high*5);n++) ticks.unshift(n/5);
      if (low<.05) ticks.push(low);
      return {ticks,label:v=>Number.isInteger(v) ? v.toFixed(1) : String(+v.toPrecision(3))};
    }
    const low=Math.min(0,...values), high=Math.max(1.3,...values);
    const step=Math.max(.2,Math.ceil((high-low)/2)*.2);
    const ticks=[];
    for (let n=Math.floor(low/step);n<=Math.ceil(high/step);n++) ticks.push(+(n*step).toFixed(4));
    return {ticks,label:v=>v.toFixed(1)};
  }
  const reference=300;
  function cstScale(values) {
    const lower=Math.min(reference,...values),upper=Math.max(reference,...values);
    const step0 = Math.max(10,(upper-lower)/4);
    const unit = 10**Math.floor(Math.log10(step0));
    const step = [1,1.5,2,2.5,3,4,5,6,8,10].find(n=>n*unit>=step0)*unit;
    const lo = Math.max(0,Math.floor(lower/step-.25)*step);
    const hi = Math.ceil(upper/step+.25)*step;
    const ticks = [reference];
    for (let n=lo;n<=hi+step/100;n+=step) {
      if (Math.abs(n-reference)>step*.6) ticks.push(+n.toFixed(3));
    }
    return {ticks:ticks.sort((a,b)=>b-a),label:String,first:hi,last:lo};
  }
  // Neighbouring sectors share a scale. The CST reference line is specific to
  // the central plot and should not appear on a peripheral thickness plot.
  function regionScale(values) {
    const low=Math.max(0,Math.floor(Math.min(...values)/10)*10-10);
    const step=Math.ceil((Math.max(...values)-low+5)/20)*10;
    return {ticks:[low+2*step,low+step,low],label:String};
  }
  function regionPicker(metrics,initial,draw) {
    const picker=box("tr-zones");
    picker.setAttribute("role","group");
    picker.setAttribute("aria-label","視網膜厚度分區");
    for (const ring of ["內圈","外圈"]) {
      picker.append(el("strong","",ring));
      for (const name of regions.filter(name=>zones[name].startsWith(ring))) {
        const input=el("input","");
        input.type="checkbox";
        input.value=name;
        input.setAttribute("aria-label",zones[name]);
        input.checked=metrics[name]=initial.includes(name);
        input.onchange=()=>{ metrics[name]=input.checked; draw(); };
        picker.append(el("label","",input,zones[name].slice(2)));
      }
    }
    return picker;
  }
  // Icons are drawn locally, with independent rows for coincident exams and injections.
  const icons = {
    OCT:"M-9 -5C-2 -7 -4 -.7 0 -.7S2 -7 9 -5 M-9 -1C-4 -3 -4 2 0 2S4 -3 9 -1 M-9 2.5Q0 5.5 9 2.5 M-9 6H9",
    Color:"M-8 -4H-4L-2 -6H2L4 -4H8V6H-8Z M3 1a3 3 0 1 1 -6 0a3 3 0 1 1 6 0",
    FAG:"M8 0A8 8 0 1 1 -8 0A8 8 0 1 1 8 0 M-3.1 1.3a1.3 1.3 0 1 1 0 -2.6a1.3 1.3 0 1 1 0 2.6 "+
      "M-3 -1.3C-1 -6 3 -3.8 6 -2 M-3 1.3C0 5.9 3 3.4 6 2 M-1 -3.4L0 -6 M-1 3.3L-1 6 "+
      "M-4 -1L-6 -3 M-4 1L-6 2.5 M2 -3.7L4 -5.2 M2 3.8L4 5.1",
    other:"M-6 -7H3L6 -4V7H-6Z M-3 -2H3M-3 2H3"
  };
  function syringe(x,y) {
    return svg("path",{class:"tr-syringe","aria-hidden":"true",transform:"translate("+x+" "+y+")",
      d:"M-7 7L-3 3 M-4.7 1.3L2.3 -5.7L5.7 -2.3L-1.3 4.7Z M1.4 -6.6L6.6 -1.4 M4 -4L6.6 -6.6 M5.4 -7.8L7.8 -5.4 M-2 -.8L-.8 .4 M.1 -2.9L1.3 -1.7"});
  }
  function syringeIcon() {
    const icon=svg("svg",{width:16,height:16,viewBox:"-9 -9 18 18","aria-hidden":"true"});
    icon.append(syringe(0,0));
    return icon;
  }
  function mount(panel,api) {
    let days = [], chosen, coords = [], focusLine, hoverLine, log = false;
    let drawnWidth=0, targetDate;
    const metrics = {}, sectors = {};
    if (api.supportsVa!==false) metrics.VA = true;
    const initial=api.zones ?? ["CST"];
    if (api.supportsCst) metrics.CST = initial.includes("CST");
    const visibleZones=()=>Object.keys(zones).filter(name=>metrics[name] || sectors[name]);
    const axis = svg("svg",{class:"tr-axis",width:68,"aria-hidden":"true"});
    const plot = svg("svg",{class:"tr-plot",role:"group","aria-label":"依實際日期排列的量測、IVI 與檢查"});
    const scroll = box("tr-scroll",plot);
    const hint = box("tr-tip");
    hint.hidden = true;
    const stage = box("tr-stage",axis,scroll,hint);
    const cstKey=el("span","","厚度（µm）空心為 OCR 候選，實心為已核對");
    const empty = box("rt-blank","目前眼別與日期範圍沒有可繪製的資料。");
    // A portable chart may have only relative week labels. Never derive calendar
    // labels from its offsets unless the author explicitly included actual dates.
    // With an explicit display period, fit the entire filtered range on first view.
    const windowState = {initialDay:api.initialDay,windowMode:api.rangeButtons ? "all" : undefined};
    const windowControl = ClinicalTimeWindow.mount({
      root:panel, scroll, padding:45, draw, state:windowState, selected:()=>chosen.t,
      format:t=>absolute(days[0].date) ? ClinicalTimeWindow.iso(t) : Math.round(t*10/7)/10+" 週"
    });
    const dayLabel=api.dayLabel || String;
    const ui = ClinicalTimeWindow.layout({
      prefix:"tr",viewport:windowControl,stage,metrics,dayLabel,onMetric:draw,
      filters:api.supportsCst ? [regionPicker(sectors,initial,draw)] : [],
      onScale:value=>{ log=value; draw(); },onPick:i=>select(days[i],true),
      onDay:api.day && (()=>api.day(chosen.date)),keys:api.supportsCst ? [cstKey] : []
    });
    const {detail} = ui;
    if (api.rangeButtons) {
      api.rangeButtons.title="同步設定影像時間軸與趨勢圖的顯示範圍";
      windowControl.controls.setAttribute("aria-label","趨勢圖縮放區間");
      ui.toolbar.prepend(api.rangeButtons);
    }
    panel.append(ui.toolbar);
    // Out-of-range injections remain accessible even if the chart has no days.
    if (api.edges) panel.append(api.edges);
    panel.append(ui.content,empty);
    const titleOf = e=>(api.drugs[e.drug] || "藥物待核對")+" "+sideLabel(e.eye)+(e.warning?" ⚠":"");
    const vaText = v=>{
      if (v.value===null) return v.raw;
      if (log) return logLabel(logMar(v.value))+" logMAR · "+v.raw;
      return v.snellen ? v.raw+" · "+v.snellen : v.raw;
    };
    const describe = (day,metric)=>[
      dayLabel(day.date),
      ...(metrics.VA ? day.va.map(v=>sideLabel(v.eye)+" VA "+vaText(v)) : []),
      ...visibleZones().filter(name=>!metric || name===metric)
        .flatMap(name=>day[name].map(v=>v.eye+" "+zones[name]+" "+v.value+" µm"+(v.verified?"":"（候選）"))),
      ...day.events.map(e=>"IVI · "+titleOf(e)),
      [...new Set(day.reports.map(r=>r.label))].join(" / ")
    ].filter(Boolean).join("\n");
    function showDetail(day) {
      detail.replaceChildren();
      const section = (text,items)=>{
        if (items.length) detail.append(el("h4","",text),...items);
      };
      if (metrics.VA) section("VA",day.va.map(v=>{
        const row = box("ctw-reading tr-value",el("b","",sideLabel(v.eye)),el("strong","",vaText(v)));
        row.dataset.eye = v.eye;
        return row;
      }));
      for (const name of visibleZones()) section(zones[name]+" · µm",day[name].map(v=>{
        const value=v.eye+" "+v.value;
        const title=value+" µm · "+(v.verified?"已核對":"OCR 候選，需核對")+" · 開啟來源影像";
        const control=button(value,v.open,title);
        control.setAttribute("aria-label",name==="CST" ? title : zones[name]+" "+title);
        control.append(api.cstIndicator(v.verified));
        return control;
      }));
      section("檢查報告",day.reports.flatMap(r=>r.items.map(i=>button(
        [r.label,sideLabel(i.side),i.count ? "· "+i.count+" 張" : "· 文字"].filter(Boolean).join(" "),i.open))));
      section("IVI",day.events.map(e=>{
        if (!api.editEvent) return box("tr-ivi-detail",titleOf(e));
        const control=button(titleOf(e),()=>api.editEvent(e),"核對注射來源");
        control.className="tr-ivi-detail";
        return control;
      }));
      if (!detail.childElementCount) detail.append(el("small","","這一天沒有符合顯示條件的數值、報告或注射。"));
    }
    function select(day,bringIntoView=false) {
      if (!day) return;
      chosen=day;
      const i=days.indexOf(day);
      ui.select(i);
      showDetail(day);
      if (!focusLine) return;
      focusLine.setAttribute("x",coords[i]-8);
      if (bringIntoView) windowControl.reveal(day.t);
    }
    function refresh() {
      if (panel.hidden) return;
      days=visits(api,api.eye());
      const date=targetDate || chosen?.date;
      chosen=days.find(day=>day.date===date) || (api.initialDay==="first" ? days[0] : days.at(-1));
      targetDate=undefined;
      ui.dates(days);
      empty.hidden=!!days.length;
      if (!days.length) {
        plot.replaceChildren();
        detail.replaceChildren();
      } else windowControl.set(days[0].t,days.at(-1).t,days.map(day=>day.t));
      draw();
    }

    function draw() {
      hint.hidden=true;
      ui.scale(log);
      cstKey.hidden=!visibleZones().length;
      if (!days.length || !scroll.clientWidth) return;
      drawnWidth=scroll.clientWidth;
      const width=windowControl.width();
      const start=days[0].t, span=days.at(-1).t-start;
      const x=t=>span ? 45+(t-start)/span*(width-90) : width/2;
      coords=days.map(d=>x(d.t));
      const panelHeight=Math.min(width<360 ? 107 : 166,Math.max(105,Math.floor(innerHeight*.17)));
      const layer=svg("g",{}), background=svg("g",{});
      plot.replaceChildren(background,layer);
      plot.setAttribute("width",width);
      axis.replaceChildren();
      const text=(parent,a,b,caption,cls="")=>parent.append(svg("text",{x:a,y:b,class:cls},caption));
      const rule=(a,b,c,d,cls)=>background.append(svg("line",{x1:a,y1:b,x2:c,y2:d,class:cls}));
      function hit(day,cls,cx,cy,label,fn,attributes,...children) {
        const node=svg("g",{class:cls,role:"button",tabindex:0,transform:"translate("+cx+" "+cy+")",
          "aria-label":dayLabel(day.date)+"　"+label,"data-date":day.date,...attributes});
        const activate=()=>{
          hint.hidden=true;
          select(day);
          if (fn) fn();
        };
        node.onclick=e=>{e.stopPropagation();activate();};
        node.onfocus=()=>select(day);
        node.onkeydown=e=>{
          if (["Enter"," "].includes(e.key)) {e.preventDefault();activate();}
        };
        node.append(...children);
        layer.append(node);
      }

      let top=14;
      const selectedRegions=regions.filter(name=>sectors[name]);
      const sectorValues=selectedRegions.flatMap(name=>days.flatMap(day=>day[name].map(row=>row.value)));
      const sectorDomain=sectorValues.length ? regionScale(sectorValues) : null;
      function scalePanel(kind,key) {
        const va=kind==="VA";
        const sector=!va && kind!=="CST";
        const caption=va ? "VA" : zones[kind];
        const actual=v=>va && log ? logMar(v) : v;
        const readings=days.flatMap(day=>day[key]);
        const values=readings.filter(p=>p.value!==null).map(p=>actual(p.value));
        text(axis,4,top+3,caption,"tr-scale");
        if (sector) top+=16;
        const height=va ? Math.max(152,panelHeight,log ? 0 : Math.min(180,Math.max(1,...values)*90)) :
          sector ? (selectedRegions.length>3 ? 66 : 102) : panelHeight;
        const bottom=top+height;
        if (kind==="CST") text(axis,4,top+17,"µm");
        let base=bottom;
        if (va || values.length) {
          const domain=va ? vaScale(values,log) : sector ? sectorDomain : cstScale(values);
          const first=domain.first ?? domain.ticks[0], last=domain.last ?? domain.ticks.at(-1);
          const y=v=>top+(v-first)/(last-first)*height;
          let previous=-Infinity;
          for (const tick of domain.ticks) {
            const pos=y(tick), labelY=Math.max(pos,previous+17);
            const ref=kind==="CST" && tick===reference ? " tr-reference" : "";
            rule(0,pos,width,pos,"tr-rule"+ref);
            // Keep the decimal axis linear even when 0.05 and 0.1 are close.
            if (labelY-pos>1) axis.append(svg("path",{class:"tr-leader",d:"M59 "+labelY+"L68 "+pos}));
            text(axis,58,labelY+4,domain.label(tick),"tr-tick tr-"+key.toLowerCase()+"-tick"+ref);
            previous=labelY;
            base=Math.max(base,labelY);
          }
          if (va) {
            // Qualitative readings get their own lanes, never a made-up logMAR or a connecting line.
            const levels=["CF","HM","LP"];
            if (readings.some(r=>r.level==="NLP")) levels.push("NLP");
            const start=base+12;
            background.append(svg("rect",{class:"tr-low-band",x:0,y:start,width,height:levels.length*18}));
            for (const [i,label] of levels.entries()) {
              const cy=start+i*18+9;
              text(axis,58,cy+4,label,"tr-tick tr-va-level");
              rule(0,cy,width,cy,"tr-rule tr-low-rule");
            }
            for (const day of days) for (const v of day.va) {
              if (!v.level) continue;
              const cy=start+levels.indexOf(v.level)*18+9;
              hit(day,"tr-point tr-level",x(day.t),cy,v.eye+" VA "+v.raw,null,
                {"data-eye":v.eye,"data-level":v.level},...marker(v.eye));
            }
            base=start+levels.length*18-9;
          }
          const points=[];
          for (const side of sides) {
            let prev;
            for (const day of days) {
              const all=day[key].filter(m=>m.eye===side);
              if (!all.length) continue;
              const valid=all.filter(m=>m.value!==null);
              // No averaging, and no invented line through an ambiguous or textual measurement.
              const single=all.length===1 && valid.length===1;
              for (const reading of valid) {
                const cx=x(day.t),cy=y(actual(reading.value));
                const pending=!va && !reading.verified;
                if (prev && single) {
                  layer.append(svg("line",{class:"tr-series"+(prev.pending || pending?" tr-pending":""),
                    "data-eye":side,x1:prev.cx,y1:prev.cy,x2:cx,y2:cy}));
                }
                points.push({day,cx,cy,side,reading,pending});
              }
              prev=single ? points.at(-1) : null;
            }
          }
          for (const {day,cx,cy,side,reading,pending} of points) {
            hit(day,"tr-point"+(pending?" tr-pending":""),cx,cy,
              side+" "+caption+" "+(va ? vaText(reading) : reading.value+" µm")+(pending?" OCR 候選":""),
              reading.open,{"data-eye":side,"data-metric":kind,
                "data-value":va && log ? logLabel(actual(reading.value)) : reading.value,
                "data-verified":String(!!reading.verified)},...marker(side));
          }
        }
        if (!values.length && !readings.some(r=>r.level))
          text(layer,width/2,top+height/2,"無可繪製的 "+caption+" 數值","tr-center");
        top=base+26;
      }
      function marker(side) {
        const shape=side==="OD" ? svg("circle",{r:5.4}) : svg("rect",{x:-4,y:-4,width:8,height:8,rx:1});
        return [svg("circle",{r:8,class:"tr-hit"}),shape];
      }
      function lane(label,entries,space,paint) {
        if (!entries.length) return;
        const last=[];
        if (label==="IVI") axis.append(syringe(12,top+12));
        text(axis,label==="IVI" ? 25 : 4,top+16,label,"tr-lane");
        for (const entry of entries) {
          const cx=x(entry.day.t);
          let track=last.findIndex(edge=>edge<=cx);
          if (track<0) track=last.length;
          last[track]=cx+space;
          paint(entry,cx,top+12+track*26);
        }
        top+=last.length*26+4;
      }
      if (metrics.VA) {
        scalePanel("VA","va");
        const raw=days.flatMap(day=>day.va.filter(v=>v.value===null && !v.level).map(v=>({day,v})));
        lane("VA 註記",raw,44,({day,v},cx,cy)=>{
          const tag=v.eye==="OU"?"OU":"原值";
          hit(day,"tr-raw",cx,cy,v.eye+" VA "+v.raw,null,{"data-eye":v.eye},
            svg("rect",{x:-20,y:-10,width:40,height:20,rx:5}),svg("text",{y:4},tag));
        });
      }
      for (const name of visibleZones()) scalePanel(name,name);
      const graphBottom=top-12;
      const injections=days.flatMap(day=>day.events.map(event=>({day,event})));
      if (graphBottom>5) {
        for (const d of days) if (d.events.length) rule(x(d.t),5,x(d.t),graphBottom,"tr-guide");
      }
      lane("IVI",injections,76,({day,event},cx,cy)=>{
        const label=[event.eye || "?",event.drug || "?"].join(" ")+(event.warning?" ⚠︎":"");
        hit(day,"tr-ivi",cx,cy,"IVI "+titleOf(event),
          api.editEvent ? ()=>api.editEvent(event) : null,{"data-eye":event.eye},
          svg("rect",{x:-36,y:-11,width:72,height:22,rx:5}),syringe(-24,0),svg("text",{x:9,y:4},label));
      });
      const groups=new Map();
      for (const day of days) for (const report of day.reports) {
        const name=icons[report.label] && Object.hasOwn(icons,report.label) ? report.label : "其他";
        if (!groups.has(name)) groups.set(name,[]);
        groups.get(name).push({day,report});
      }
      for (const label of [...api.examLabels.values(),"其他"]) {
        lane(label,groups.get(label)||[],30,({day,report},cx,cy)=>{
          const summary=report.items.map(i=>sideLabel(i.side)).filter(Boolean).join("/");
          hit(day,"tr-exam",cx,cy,report.label+" "+summary+" · 開啟報告",report.items[0].open,
            {"data-exam":label},svg("rect",{x:-13,y:-11,width:26,height:22,rx:5}),
            svg("path",{d:icons[label] || icons.other}));
        });
      }
      // Keep the first and last dates. In between, label actual visits when they fit.
      let edge=-Infinity;
      for (const day of days) {
        const cx=x(day.t);
        if (day!==days.at(-1) && (cx-edge<87 || coords.at(-1)-cx<87)) continue;
        rule(cx,6,cx,top+1,"tr-vrule");
        text(layer,cx,top+18,day.date,"tr-center");
        edge=cx;
      }
      focusLine=svg("rect",{width:16,y:1,height:top,rx:4,class:"tr-cursor"});
      hoverLine=svg("line",{y1:1,y2:top,class:"tr-hover",visibility:"hidden"});
      background.prepend(focusLine,hoverLine);
      plot.setAttribute("height",top+28);
      axis.setAttribute("height",top+28);
      axis.setAttribute("viewBox","0 0 68 "+(top+28));
      axis.setAttribute("preserveAspectRatio","none");
      windowControl.align();
      select(chosen);
    }

    function nearest(event) {
      const hit=event.target.closest("[data-date]");
      if (hit) return days.find(day=>day.date===hit.dataset.date);
      const pointer = event.clientX-plot.getBoundingClientRect().left;
      const index=coords.reduce((k,c,i)=>Math.abs(c-pointer)<Math.abs(coords[k]-pointer) ? i : k,0);
      return days[index];
    }
    plot.onclick=e=>select(nearest(e));
    plot.onpointermove=e=>{
      if (e.pointerType==="touch") return;
      const day=nearest(e);
      if (!day) return;
      const cx=coords[days.indexOf(day)];
      hoverLine.setAttribute("x1",cx);
      hoverLine.setAttribute("x2",cx);
      hoverLine.setAttribute("visibility","visible");
      const rect=stage.getBoundingClientRect();
      const point=e.target.closest("[data-date]");
      hint.textContent=describe(day,point?.dataset.metric)+(point?.classList.contains("tr-exam")?"\n點擊開啟報告":"");
      hint.hidden=false;
      const mx=e.clientX-rect.left;
      const px=mx+hint.offsetWidth+16<rect.width ? mx+12 : mx-hint.offsetWidth-12;
      hint.style.left=Math.max(0,px)+"px";
      hint.style.top=Math.max(0,Math.min(e.clientY-rect.top+10,rect.height-hint.offsetHeight))+"px";
    };
    plot.onpointerleave=scroll.onscroll=()=>{
      hint.hidden=true;
      hoverLine?.setAttribute("visibility","hidden");
    };
    panel.addEventListener("keydown",ui.navigate);
    // Switching scales or eyes can change the height. Keep the freshly drawn
    // markers and their focus when that change does not affect the time axis.
    const observer=new ResizeObserver(()=>{
      if (!panel.hidden && scroll.clientWidth!==drawnWidth) draw();
    });
    observer.observe(scroll);
    refresh();
    // A range change should fit the new period. Background updates keep the current zoom.
    function setPeriod(date) {
      windowState.windowMode="all";
      targetDate=date;
    }
    return {refresh,setPeriod,visibleZones,destroy() {
      observer.disconnect();
      windowControl.destroy();
      panel.removeEventListener("keydown",ui.navigate);
      panel.replaceChildren();
    }};
  }
  return {mount,syringeIcon,zones,reading,readings};
})();
