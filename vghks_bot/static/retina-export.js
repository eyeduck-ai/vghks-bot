"use strict";
window.RetinaExport = (() => {
  const {el,div,week,acuityText,documentFor,serialize} = ClinicalExport;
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
      const title = eye(image.eye)+" "+deck.dataset.exam+(image.page ? " · 第 "+image.page+" 頁" : "");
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
    const tabs=one(document,".paper-tabs"),timeline=one(document,"#timeline"),chart=one(document,"#chart");
    const switches=all(tabs,"button"),eyes=one(document,".paper-eyes"),expand=one(document,"header label");
    const panel=one(chart,".rt-trends");
    const days=all(timeline,"article").map(block=>{
      const date=one(block,"h2 small") || one(block,"h2 span");
      const acuity=all(block,"[data-va]").map(v=>({eye:side(v),va:v.dataset.va}));
      const events=all(block,".injection").map(e=>({
        eye:side(e),drug:e.dataset.drug,warning:!!one(e,"em")
      }));
      const reports=all(block,".deck").map(deck=>{
        const name=deck.dataset.exam;
        const images=all(deck,"figure").map(figure=>({figure,eye:side(figure)}));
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
    function editImage(row,report,side,item) {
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
      const visible=images.filter(i=>focus==="all" || !i.eye || i.eye==="OU" || i.eye===focus);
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
        index=(n+visible.length)%visible.length;
        const {figure}=visible[index];
        title.textContent=row.date+"　"+one(figure,"figcaption strong").textContent;
        position.textContent=(index+1)+" / "+visible.length;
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
      dialog.onclose=()=>{restore();dialog.remove();};
      draw(visible.indexOf(item));
      dialog.showModal();
    }
    for (const button of all(eyes,"button")) button.onclick=()=>{
      focus=button.dataset.eye;
      for (const child of eyes.children) child.setAttribute("aria-pressed",String(child===button));
      trend.refresh();
    };
    function activate(active) {
      const show=active===switches[1];
      for (const button of switches) {
        button.setAttribute("aria-selected",String(button===active));
        button.tabIndex=button===active?0:-1;
      }
      timeline.hidden=show;
      if (expand) expand.hidden=show;
      chart.hidden=!show;
      if (show && !trend) {
        trend=RetinaTrend.mount(panel,{
          rows:()=>days,eye:()=>focus,initialDay:"first",supportsCst,supportsVa,drugs,
          examLabels:new Map(labels.map(s=>[s,s])),
          cstIndicator,editImage,getReportCst:report=>report.cst
        });
        one(panel,".tr-toolbar").prepend(eyes);
      } else if (show) trend.refresh();
    }
    for (const button of switches) {
      button.onclick=()=>activate(button);
      button.onkeydown=e=>{
        if (!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
        e.preventDefault();
        const target=e.key==="Home"?switches[0]:e.key==="End"?switches[1]:switches.find(b=>b!==button);
        target.click();
        target.focus();
      };
    }
    activate(switches[0]);
    tabs.hidden=false;
  }

  function build(rows,pick,data,dates,assets) {
    const {doc,nonce}=documentFor("IVI 病程",assets.css);
    const main = el("main"), head = el("header"), zero = pick.origin || rows[0].date;
    head.append(el("h1","IVI 病程"),el("p",rows.length+" 個日期 · "+(pick.origin?"指定日":"首個選取日")+"為第 0 週"));
    const timeline=div("paper-timeline"),chart=div("rt"),tabs=div("paper-tabs");
    tabs.hidden=chart.hidden=true;
    tabs.setAttribute("role","tablist");
    tabs.setAttribute("aria-label","病程檢視");
    for (const [id,text,pane] of [["timeline","影像時間軸",timeline],["chart","趨勢圖",chart]]) {
      const button=el("button",text);
      button.id=id+"-tab";
      button.setAttribute("role","tab");
      button.setAttribute("aria-controls",id);
      pane.id=id;
      pane.setAttribute("role","tabpanel");
      pane.setAttribute("aria-labelledby",button.id);
      tabs.append(button);
    }
    head.append(tabs);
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
    timeline.append(div("columns",el("span","追蹤時間"),el("strong","OD　右眼"),el("strong","OS　左眼")));
    main.append(head,timeline,chart);
    const pixels = [];
    const events = data.events.filter(e=>!e.excluded).sort((a,b)=>a.date.localeCompare(b.date));
    const history = {OD:events.filter(e=>covers(e,"OD")),OS:events.filter(e=>covers(e,"OS"))};
    let multiple = false;
    for (const row of rows) {
      const block = el("article"), when = el("h2"), results = el("section");
      block.dataset.day=Math.round((Date.parse(row.date)-Date.parse(zero))/86400000);
      const ordinals=new Map(row.images.map((image,i)=>[image.report,i]));
      when.append(el("span",week(row.date,zero)));
      if (dates) when.append(el("small",row.date));
      if (row.acuity.length) results.append(band("acuity",row.acuity,(cell,items)=>{
        for (const v of items) cell.append(acuityRow(v));
      }));
      if (row.images.length) results.append(band("images",row.images,(cell,items)=>{
        // Images are appended and encoded in the same order as the final markup.
        // Only sequential numbers, never clinical identifiers, appear in control IDs.
        const reports = new Map();
        for (const image of items) {
          if (!reports.has(image.report)) reports.set(image.report,[]);
          reports.get(image.report).push(image);
        }
        for (const images of reports.values()) {
          if (images.length>1) multiple=true;
          cell.append(imageDeck(images,pixels,ordinals.get(images[0].report)));
        }
      }));
      if (row.events.length) results.append(band("treatments",row.events,(cell,items)=>{
        for (const event of items) cell.append(injection(event,history));
      }));
      block.append(when,results);
      timeline.append(block);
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
    if (pixels.length) notes.push("點圖放大，再點還原。");
    if (main.querySelector(".candidate,.verified")) notes.push("CST　✓ 已核對　⚠ 辨識候選");
    if (notes.length) timeline.append(el("footer",notes.join("　")));
    // Only bundled code and fixed vocabulary enter the executable script.
    const drugs=Object.fromEntries(Object.entries(names).filter(([code])=>
      rows.some(row=>row.events.some(e=>e.drug===code))));
    const script=el("script",assets.trend+"\n;("+portableTrend.toString()+")("+
      JSON.stringify(drugs)+","+JSON.stringify([...exams.values()])+");");
    script.setAttribute("nonce",nonce);
    doc.body.append(main,script);
    return serialize(doc,pixels);
  }

  async function prepare(data,pick,{summary,summaryLines}={}) {
    return ClinicalExport.prepare({rows:selected(data,pick),filename:"IVI-course.html",tool:"retina",
      summary,summaryLines,captionEye:eye,build:(pages,dates,assets)=>build(pages,pick,data,dates,assets)});
  }
  return {prepare};
})();
