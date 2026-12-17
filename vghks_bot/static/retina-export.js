"use strict";
window.RetinaExport = (() => {
  const {el,div,week,acuityText,documentFor,tabsFor,scriptFor,serialize} = ClinicalExport;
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
  function portableTrend(navigate,drugs,labels) {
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
      const dialog=document.createElement("dialog");
      dialog.className="paper-viewer";
      dialog.setAttribute("aria-label","影像報告");
      const toolbar=document.createElement("header"),title=document.createElement("strong");
      const position=document.createElement("span"),holder=document.createElement("div");
      position.setAttribute("aria-live","polite");
      const control=(text,label,run)=>{
        const button=document.createElement("button");
        button.textContent=text;
        button.title=label;
        button.setAttribute("aria-label",label);
        button.onclick=run;
        return button;
      };
      const prior=control("‹","上一張",()=>draw(index-1)),next=control("›","下一張",()=>draw(index+1));
      const close=control("×","關閉",()=>dialog.close());
      const scope=fromTimeline ? (["OD","OS"].includes(side) ? side : "all") : focus;
      const visible=images.filter(i=>scope==="all" || !i.eye || i.eye==="OU" || i.eye===scope);
      prior.hidden=next.hidden=visible.length===1;
      toolbar.append(title,prior,position,next,close);
      dialog.append(toolbar,holder);
      document.body.append(dialog);
      let index,home;
      // Reuse the existing PNG node, including any masks, without duplicating a data URL.
      function restore() {
        if (home) home.append(holder.firstElementChild);
      }
      function draw(n) {
        restore();
        holder.classList.remove("original");
        index=(n+visible.length)%visible.length;
        const {figure}=visible[index];
        title.textContent=row.date+"　"+one(figure,"figcaption strong").textContent;
        position.textContent=(index+1)+" / "+visible.length;
        const slide=figure.previousElementSibling;
        if (slide?.matches(".slide")) slide.checked=true;
        home=one(figure,".photo");
        const img=one(home,"img");
        img.loading="eager";
        holder.append(img);
      }
      dialog.onkeydown=e=>{
        if (e.key==="ArrowLeft" || e.key==="ArrowRight") {
          e.preventDefault();
          draw(index+(e.key==="ArrowLeft"?-1:1));
        }
      };
      dialog.onclose=()=>{
        restore();
        dialog.remove();
        if (fromTimeline) one(home,"input").focus({preventScroll:true});
      };
      holder.onclick=()=>holder.classList.toggle("original");
      draw(visible.indexOf(item));
      dialog.showModal();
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

    const headers=all(timeline,".columns > button");
    const reset=one(timeline,".restore");
    const columns=headers.map((button,index)=>{
      const cells=all(timeline,'.images .cell[data-col="'+index+'"]');
      for (const cell of cells) {
        if (cell.classList.contains("empty") || cell.dataset.eye==="OU") continue;
        const link=document.createElement("button");
        link.className="reveal";
        link.textContent=button.textContent;
        link.onclick=()=>{button.click();button.focus({preventScroll:true});};
        cell.append(link);
      }
      button.onclick=()=>{
        button.setAttribute("aria-expanded",String(button.getAttribute("aria-expanded")!=="true"));
        layout();
      };
      return {button,cells};
    });
    function layout() {
      const folded=columns.map(c=>c.button.getAttribute("aria-expanded")==="false");
      const sizes=folded.map(small=>small?"74px":"minmax(0,1fr)");
      timeline.style.setProperty("--tracks",sizes.join(" "));
      timeline.classList.toggle("detached",folded[0] || folded[1]);
      columns.forEach(({cells},i)=>{
        for (const cell of cells) cell.classList.toggle("folded",folded[i] && (cell.dataset.eye!=="OU" || folded[i+1]));
      });
      reset.disabled=!folded.some(Boolean);
    }
    reset.onclick=()=>{
      for (const button of headers) button.setAttribute("aria-expanded","true");
      layout();
    };
    if (headers.length) {
      timeline.classList.add("interactive");
      if (headers.length>2 && one(timeline,'.deck[data-exam="OCT"]')) {
        for (const button of headers.slice(2)) {
          if (button.dataset.secondary) button.setAttribute("aria-expanded","false");
        }
      }
      layout();
    }
    const expand=one(document,"#expand"), reportsOnly=one(document,"#reports-only");
    // Closing a date is a view preference only. Never remove a selected item
    // from the trend, the downloaded file or the printed timeline.
    const dateButtons=all(timeline,"article h2").map(when=>{
      const button=document.createElement("button");
      button.setAttribute("aria-expanded","true");
      button.title="收合或展開當日紀錄";
      button.append(...when.childNodes);
      when.append(button);
      button.onclick=()=>{
        const folded=when.closest("article").classList.toggle("day-folded");
        button.setAttribute("aria-expanded",String(!folded));
        restoreDays.hidden=!one(timeline,".day-folded");
      };
      return button;
    });
    const restoreDays=one(timeline,".restore-days");
    if (expand) expand.onchange=()=>{
      if (expand.checked) {
        reset.click();
        restoreDays.click();
      }
    };
    restoreDays.onclick=()=>{
      for (const button of dateButtons) if (button.getAttribute("aria-expanded")==="false") button.click();
    };
    for (const button of all(eyes,"button")) button.onclick=()=>{
      focus=button.dataset.eye;
      for (const child of eyes.children) child.setAttribute("aria-pressed",String(child===button));
      trend.refresh();
    };
    const jump=navigate(()=>{
      if (!trend) {
        trend=RetinaTrend.mount(panel,{
          rows:()=>days,eye:()=>focus,initialDay:"first",supportsCst,supportsVa,drugs,
          day:date=>{
            const index=days.findIndex(d=>d.date===date);
            if (reportsOnly && !days[index]?.reports.length) reportsOnly.checked=false;
            if (dateButtons[index]?.getAttribute("aria-expanded")==="false") dateButtons[index].click();
            jump(index);
          },
          examLabels:new Map(labels.map(s=>[s,s])),
          cstIndicator,editImage,getReportCst:report=>report.cst
        });
        one(panel,".tr-toolbar").prepend(eyes);
      } else trend.refresh();
    });
  }

  function build(rows,pick,data,dates,assets) {
    const {doc,nonce}=documentFor("IVI 病程",assets.css);
    const main = el("main"), head = el("header"), zero = pick.origin || rows[0].date;
    head.append(el("h1","IVI 病程"),el("p",rows.length+" 個日期 · "+(pick.origin?"指定日":"首個選取日")+"為第 0 週"));
    const timeline=div("paper-timeline"),chart=div("rt");
    head.append(tabsFor(timeline,chart));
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
    const columns=examColumns(rows), restore=el("button","展開所有欄");
    restore.className="restore";
    const headings=div("columns",div("when",el("span",dates?"就診日期":"追蹤時間"),restore));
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
    const restoreDays=el("button","展開所有日期");
    restoreDays.className="restore-days";
    restoreDays.hidden=true;
    timeline.append(restoreDays,headings);
    main.append(head,timeline,chart);
    const pixels = [];
    const events = data.events.filter(e=>!e.excluded).sort((a,b)=>a.date.localeCompare(b.date));
    const history = {OD:events.filter(e=>covers(e,"OD")),OS:events.filter(e=>covers(e,"OS"))};
    let multiple = false;
    for (const row of rows) {
      const block = el("article"), when = el("h2"), results = el("section");
      block.dataset.day=Math.round((Date.parse(row.date)-Date.parse(zero))/86400000);
      when.append(el("span",week(row.date,zero)));
      if (dates) when.append(el("small",row.date));
      if (row.acuity.length) results.append(band("acuity",row.acuity,(cell,items)=>{
        for (const v of items) cell.append(acuityRow(v));
      }));
      if (row.images.length) {
        const cells=imageRow(row.images,columns,pixels);
        if (cells.querySelector(".slide")) multiple=true;
        results.append(cells);
      }
      if (row.events.length) results.append(band("treatments",row.events,(cell,items)=>{
        for (const event of items) cell.append(injection(event,history));
      }));
      block.append(when,results);
      timeline.append(block);
    }
    if (pixels.length && rows.some(row=>!row.images.length)) {
      const label=el("label"), input=el("input");
      input.type="checkbox";
      input.id="reports-only";
      label.append(input,"只看有報告的日期");
      head.append(label);
    }
    if (multiple) {
      const label = el("label"), expand = el("input");
      expand.type = "checkbox";
      expand.id = "expand";
      label.append(expand,"展開全部影像");
      head.append(label);
    }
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
      summary,summaryLines,captionEye:eye,build:(pages,dates,assets)=>build(pages,pick,data,dates,assets)});
  }
  return {prepare};
})();
