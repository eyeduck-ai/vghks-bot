"use strict";
window.RetinaExport = (() => {
  const {el,div,week,acuityText,paperFor,visitFor,timelineOptions,scriptFor,serialize} = ClinicalExport;
  const sides = ["OD","OS","OU",""];
  const sideOf = value => sides.includes(value) ? value : "";
  const eye = value => sideOf(value) || "眼別待核對";
  const names = {E2:"Eylea 2 mg",E8:"Eylea 8 mg",V:"Vabysmo",L:"Lucentis",O:"Ozurdex"};
  const exams = new Map([["Microsonography","OCT"],["Fundus Color Photo Picture, eac","Color"],["FAG","FAG"]]);
  const covers = (event,side) => event.eye === side || event.eye === "OU";

  function selected(data,pick) {
    const days = new Map();
    const acuity = new Set(pick.acuity), images = new Set(pick.images), events = new Set(pick.events);
    const at = date => {
      if (!days.has(date)) days.set(date,{date,images:[],acuity:[],events:[]});
      return days.get(date);
    };
    for (const row of data.dates) {
      for (const v of row.acuity) if (acuity.delete(v.id)) at(row.date).acuity.push(v);
      for (const report of row.reports) for (const img of report.images)
        if (images.delete(img.id)) at(row.date).images.push({...img,name:report.name,report,
          metrics:data.supports_cst===false ? [] : img.metrics || []});
    }
    for (const event of data.events)
      if (!event.excluded && events.delete(event.id)) at(event.date).events.push(event);
    return [...days.values()].sort((a,b)=>a.date.localeCompare(b.date));
  }

  function acuityRow(v) {
    const line = el("p");
    if (v.va) {
      line.dataset.va=acuityText(v.va);
      line.append(el("span","VA "+line.dataset.va));
    }
    if (v.vacc) line.append(el("span","VAcC "+acuityText(v.vacc)));
    return line;
  }

  function injection(event,history) {
    const drug = Object.hasOwn(names,event.drug) ? names[event.drug] : "藥物待核對";
    const line = div("injection",el("strong","IVI · "+drug));
    line.dataset.drug=Object.hasOwn(names,event.drug) ? event.drug : "";
    if (event.warning) line.append(el("em","⚠ 待核對"));
    if (event.edited) line.append(el("small","已編修"));
    // Each eye uses its own complete history, even for one shared OU injection.
    for (const side of ["OD","OS"]) {
      if (!covers(event,side)) continue;
      const series = history[side], first = series[0], prior = series.findLast(e=>e.date<event.date);
      const stats = div("interval",el("b",side+" #"+(series.indexOf(event)+1)));
      const interval = (label,e)=>el("span",label+" "+week(event.date,e.date)+(e.warning && e!==event?" ⚠":""));
      stats.append(interval("距首針",first));
      if (prior) stats.append(interval("距前針",prior));
      line.append(stats);
    }
    return line;
  }

  function imageDeck(images,pixels,ordinal) {
    const deck = div("deck");
    deck.dataset.report=ordinal;
    deck.dataset.exam=exams.get(images[0].report.name) || "其他檢查";
    const name = "deck-"+pixels.length;
    const total = images.length;
    const pageId = i=>name+"-"+((i+total)%total);
    for (const [index,image] of images.entries()) {
      if (!(image.pixels instanceof Blob)) throw new Error("影像編碼未完成，請重新匯出。");
      const figure = el("figure"), caption = el("figcaption");
      figure.dataset.eye=sideOf(image.eye);
      const title = (deck.dataset.exam==="Color" && !image.eye ? "" : eye(image.eye)+" ")+
        deck.dataset.exam+(image.page ? " · 第 "+image.page+" 頁" : "");
      caption.append(el("strong",title));
      for (const m of image.metrics) {
        const value = Number(m.value);
        if (m.name !== "CST" || !Number.isInteger(value) || value < 1 || value > 9999) continue;
        if (m.eye && image.eye && image.eye!=="OU" && m.eye!==image.eye) continue;
        const side = m.eye && m.eye!==image.eye ? eye(m.eye)+" " : "";
        const metric = el("span",side+"CST "+value+" µm"+(m.verified ? " ✓" : " ⚠"));
        metric.className = m.verified ? "verified" : "candidate";
        metric.dataset.cst=value;
        metric.dataset.eye=sideOf(m.eye || image.eye);
        metric.title = m.verified ? "已核對" : "辨識候選，需核對";
        caption.append(metric);
      }
      if (total>1) {
        const radio = el("input");
        radio.type = "radio";
        radio.className = "slide";
        radio.id = pageId(index);
        radio.name = name;
        radio.defaultChecked = index===0;
        radio.setAttribute("aria-label",title+" 第 "+(index+1)+" 張，共 "+total+" 張");
        const prev = el("label","‹"), next = el("label","›");
        prev.htmlFor = pageId(index-1);
        next.htmlFor = pageId(index+1);
        prev.title = "上一張";
        next.title = "下一張";
        caption.append(div("pager",prev,el("span",(index+1)+" / "+total),next));
        deck.append(radio);
      }
      const link = el("label"), toggle = el("input"), photo = el("img");
      link.className = "photo";
      toggle.type = "checkbox";
      toggle.setAttribute("aria-label","放大 "+title);
      photo.setAttribute("data-pixels","");
      photo.alt = title;
      photo.loading = "lazy";
      link.append(toggle,photo);
      figure.append(caption,link);
      deck.append(figure);
      pixels.push(image.pixels);
    }
    return deck;
  }

  // The diagnostic columns are fixed across dates. A shared OU image is
  // serialized once and spans the eye pair instead of duplicating its pixels.
  function examColumns(rows) {
    const images=rows.flatMap(row=>row.images);
    const columns=[];
    const pair=name=>{
      for (const side of ["OD","OS"]) columns.push({name,side,label:[name,side].filter(Boolean).join(" ")});
    };
    const labels=new Set(images.map(img=>exams.get(img.report.name) || "其他檢查"));
    const primary=labels.has("OCT") ? "OCT" : labels.has("FAG") ? "FAG" : "";
    pair(primary);
    if (labels.has("Color")) columns.push({name:"Color",side:"Color",label:"Color"});
    if (primary!=="FAG" && labels.has("FAG")) pair("FAG");
    for (const name of ["OCT","FAG","其他檢查"]) {
      const items=images.filter(img=>(exams.get(img.report.name) || "其他檢查")===name);
      if (name==="其他檢查" && items.some(img=>sideOf(img.eye))) pair(name);
      if (items.some(img=>!sideOf(img.eye))) columns.push({name,side:"",label:name+" 待核對"});
    }
    return columns;
  }

  function imageRow(images,columns,pixels) {
    const row=div("band images"), ordinals=new Map();
    const groups=columns.map(()=>new Map()), shared=new Map();
    for (const image of images) {
      const name=exams.get(image.report.name) || "其他檢查";
      const side=name==="Color" ? "Color" : sideOf(image.eye);
      const index=columns.findIndex(c=>c.name===name && c.side===(side==="OU"?"OD":side));
      if (side==="OU" && !shared.has(index)) shared.set(index,new Map());
      const group=side==="OU" ? shared.get(index) : groups[index];
      if (!ordinals.has(image.report)) ordinals.set(image.report,ordinals.size);
      if (!group.has(image.report)) group.set(image.report,[]);
      group.get(image.report).push(image);
    }
    function cellFor(index,group,both=false) {
      const col=columns[index], cell=div("cell");
      cell.dataset.eye=both ? "OU" : col.side;
      cell.dataset.col=index;
      cell.setAttribute("aria-label",both ? col.name+" OU" : col.label);
      if (both) cell.style.gridColumn=(index+1)+" / span 2";
      if (!group.size) cell.classList.add("empty");
      for (const [report,items] of group) cell.append(imageDeck(items,pixels,ordinals.get(report)));
      row.append(cell);
    }
    // This order must also be the order in which serialize() consumes PNGs.
    groups.forEach((group,index)=>cellFor(index,group));
    for (const [index,group] of shared) cellFor(index,group,true);
    return row;
  }

  function band(cls,items,fill) {
    const row = div("band "+cls);
    for (const side of sides) {
      const subset = items.filter(item=>sideOf(item.eye)===side);
      if (!subset.length) continue;
      const cell = div("cell");
      cell.dataset.eye = side;
      const tag = el("b",eye(side));
      tag.className = "side";
      cell.append(tag);
      fill(cell,subset);
      row.append(cell);
    }
    return row;
  }

  // This function is embedded in the report. Its only data source is the selected,
  // sanitized timeline markup. It never needs the original case, URLs or identifiers.
  function portableTrend(drugs,labels) {
    const one=(node,selector)=>node.querySelector(selector);
    const all=(node,selector)=>Array.from(node.querySelectorAll(selector));
    const side=node=>node.closest(".cell").dataset.eye;
    const timeline=one(document,"#timeline"),eyes=one(document,".paper-eyes");
    const panel=one(document,".rt-trends");
    const days=all(timeline,"article").map(block=>{
      const date=one(block,"h2 small") || one(block,"h2 span");
      const acuity=all(block,"[data-va]").map(v=>({eye:side(v),va:v.dataset.va}));
      const events=all(block,".injection").map(e=>({
        eye:side(e),drug:e.dataset.drug,warning:!!one(e,"em")
      }));
      const reports=all(block,".deck").map(deck=>{
        const name=deck.dataset.exam;
        const images=all(deck,"figure").map(figure=>({figure,eye:figure.dataset.eye}));
        const values=new Map();
        if (name==="OCT") for (const item of images) for (const tag of all(item.figure,"[data-cst]")) {
          const eye=tag.dataset.eye,value=Number(tag.dataset.cst);
          if (!["OD","OS"].includes(eye) || (item.eye!==eye && item.eye!=="OU")) continue;
          const verified=tag.classList.contains("verified"),key=eye+value;
          if (verified || !values.has(key)) values.set(key,{item,metric:{value,eye,verified}});
        }
        return {id:deck.dataset.report,name,side:name==="Color"?"Color":side(deck),images,cst:[...values.values()]};
      });
      return {date:date.textContent,t:Number(block.dataset.day),acuity,events,reports};
    });
    const supportsVa=days.some(row=>row.acuity.length);
    const supportsCst=days.some(row=>row.reports.some(r=>r.cst.length));
    function cstIndicator(verified) {
      const mark=document.createElement("span");
      mark.textContent=verified?"✓":"⚠";
      mark.className=verified?"verified":"candidate";
      return mark;
    }
    let focus="all",trend;
    function editImage(row,report,side,item,fromTimeline=false) {
      const images=row.reports.filter(r=>r.id===report.id).flatMap(r=>r.images);
      const scope=fromTimeline ? (["OD","OS"].includes(side) ? side : "all") : focus;
      const visible=images.filter(i=>scope==="all" || !i.eye || i.eye==="OU" || i.eye===scope);
      viewPhotos(visible.length,visible.indexOf(item),fromTimeline,index=>{
        const {figure}=visible[index];
        const slide=figure.previousElementSibling;
        if (slide?.matches(".slide")) slide.checked=true;
        return {title:(dayLabel?.(row.date) || row.date)+"　"+one(figure,"figcaption strong").textContent,
          photo:one(figure,".photo")};
      });
    }
    for (const row of days) for (const report of row.reports) for (const item of report.images) {
      const photo=one(item.figure,".photo");
      photo.onclick=e=>{
        e.preventDefault();
        editImage(row,report,report.side,item,true);
      };
      photo.onkeydown=e=>{
        if (e.key==="Enter") {e.preventDefault();photo.click();return;}
        if (!["ArrowLeft","ArrowRight"].includes(e.key)) return;
        const slides=all(photo.closest(".deck"),".slide");
        if (!slides.length) return;
        e.preventDefault();
        const index=slides.indexOf(item.figure.previousElementSibling);
        const slide=slides[(index+(e.key==="ArrowLeft"?-1:1)+slides.length)%slides.length];
        slide.checked=true;
        one(slide.nextElementSibling,".photo input").focus({preventScroll:true});
      };
    }

    for (const button of all(eyes,"button")) button.onclick=()=>{
      focus=button.dataset.eye;
      for (const child of eyes.children) child.setAttribute("aria-pressed",String(child===button));
      trend.refresh();
    };
    const {jump,dayLabel}=navigate(()=>{
      if (!trend) {
        trend=RetinaTrend.mount(panel,{
          rows:()=>days,eye:()=>focus,initialDay:"first",supportsCst,supportsVa,drugs,
          dayLabel,day:date=>jump(days.findIndex(d=>d.date===date)),
          examLabels:new Map(labels.map(s=>[s,s])),
          cstIndicator,editImage,getReportCst:report=>report.cst
        });
        one(panel,".tr-toolbar").prepend(eyes);
      } else trend.refresh();
    });
  }

  function build(rows,data,dates,assets) {
    const {doc,nonce,main,head,timeline,chart,headings,board,zero}=
      paperFor("IVI 病程",rows,assets.css,dates?"就診日期":"追蹤時間");
    chart.className="rt";
    const eyes=div("paper-eyes");
    eyes.setAttribute("role","group");
    eyes.setAttribute("aria-label","篩選眼別");
    for(const side of ["OD","OS","all"]) {
      const button=el("button",side==="all"?"全部":side);
      button.dataset.eye=side;
      button.setAttribute("aria-pressed",String(side==="all"));
      eyes.append(button);
    }
    chart.append(eyes,div("rt-trends"));
    const columns=examColumns(rows);
    timeline.style.setProperty("--tracks","repeat("+columns.length+",minmax(0,1fr))");
    for (const col of columns) {
      const button=el("button",col.label);
      button.dataset.eye=col.side;
      button.setAttribute("aria-expanded","true");
      button.title=col.name ? "收合或展開 "+col.label : (col.side==="OD"?"右眼":"左眼");
      if (col.name==="Color" || col.name==="FAG") button.dataset.secondary="true";
      if (!col.name) button.disabled=true;
      headings.append(button);
    }
    const pixels = [];
    const events = data.events.filter(e=>!e.excluded).sort((a,b)=>a.date.localeCompare(b.date));
    const history = {OD:events.filter(e=>covers(e,"OD")),OS:events.filter(e=>covers(e,"OS"))};
    for (const row of rows) {
      const {article:block,when}=visitFor(row,zero,dates), results=el("section");
      if (row.acuity.length) results.append(band("acuity",row.acuity,(cell,items)=>{
        for (const v of items) cell.append(acuityRow(v));
      }));
      if (row.images.length) results.append(imageRow(row.images,columns,pixels));
      if (row.events.length) results.append(band("treatments",row.events,(cell,items)=>{
        for (const event of items) cell.append(injection(event,history));
      }));
      block.append(when,results);
      board.append(block);
    }
    timelineOptions(head,timeline);
    const notes = [];
    if (events.length && rows.some(row=>row.events.length)) notes.push("針次與間隔按各眼完整紀錄計算，含未選取的注射。");
    if (pixels.length) notes.push("點圖放大，按左右鍵翻頁，Esc 返回。");
    if (main.querySelector(".candidate,.verified")) notes.push("CST　✓ 已核對　⚠ 辨識候選");
    if (notes.length) timeline.append(el("footer",notes.join("　")));
    // Only bundled code and fixed vocabulary enter the executable script.
    const drugs=Object.fromEntries(Object.entries(names).filter(([code])=>
      rows.some(row=>row.events.some(e=>e.drug===code))));
    const script=scriptFor(nonce,assets.trend,portableTrend,drugs,[...exams.values()]);
    doc.body.append(main,script);
    return serialize(doc,pixels);
  }

  async function prepare(data,pick,{summary,summaryLines}={}) {
    return ClinicalExport.prepare({rows:selected(data,pick),filename:"IVI-course.html",tool:"retina",
      summary,summaryLines,captionEye:eye,build:(pages,dates,assets)=>build(pages,data,dates,assets)});
  }
  return {prepare};
})();
