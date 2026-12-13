"use strict";
window.RetinaExport = (() => {
  const el = (tag,text="") => {
    const node = document.createElement(tag);
    node.textContent = text;
    return node;
  };
  const group = (...items) => {
    const node = el("div");
    node.className = "r-group";
    node.append(...items);
    return node;
  };
  const week = (day,zero) => (Math.round((Date.parse(day)-Date.parse(zero))/60480000)/10)+" 週";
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

  const pdfError = ()=>new Error("無法讀取完整 PDF，請確認檔案或取消勾選後再試。");
  const asPage = (img,n)=>({...img,page:n,name:img.name+" · 第 "+n+" 頁"});
  const pageURL = (img,n)=>{
    const url = new URL(img.url,location.href);
    url.searchParams.set("page",n);
    return url.href;
  };

  // Page counts and random access are only needed if the optional editor is
  // opened. Direct downloads never do a separate metadata pass.
  async function previewPages(sources,signal) {
    const result = [], counts = new Map();
    for (const {date,target} of sources) {
      if (target.mime!=="application/pdf") {
        result.push({date,target,source:target});
        continue;
      }
      if (!counts.has(target.url)) {
        const response=await fetch(pageURL(target,0),{redirect:"error",signal});
        if (!response.ok) throw pdfError();
        const {pages}=await response.json();
        if (!Number.isInteger(pages) || pages<1 || pages>200) throw pdfError();
        counts.set(target.url,pages);
      }
      for (let n=1;n<=counts.get(target.url);n++)
        result.push({date,source:target,target:{...asPage(target,n),url:pageURL(target,n)}});
    }
    return result;
  }

  // PDF frames may be split or coalesced by HTTP. Apply backpressure by
  // requesting the next page only after the current one has been encoded.
  async function* pdfPages(img,signal) {
    const response=await fetch(pageURL(img,"all"),{redirect:"error",signal});
    if (!response.ok || !response.body || response.headers.get("content-type")!=="application/vnd.vghks.pdf-pages")
      throw pdfError();
    const reader=response.body.getReader();
    let pending=new Uint8Array();
    async function read(length) {
      const bytes=new Uint8Array(length);
      let offset=0;
      while (offset<length) {
        if (!pending.length) {
          const next=await reader.read();
          if (next.done) throw pdfError();
          pending=next.value;
        }
        const take=Math.min(length-offset,pending.length);
        bytes.set(pending.subarray(0,take),offset);
        pending=pending.subarray(take);
        offset+=take;
      }
      return bytes;
    }
    const number=async()=>new DataView((await read(4)).buffer).getUint32(0);
    try {
      const count=await number();
      if (!count || count>200) throw pdfError();
      for (let page=1;page<=count;page++) {
        const size=await number();
        if (!size || size>64*1024*1024) throw pdfError();
        const bitmap=await createImageBitmap(new Blob([await read(size)],{type:"image/png"}));
        try {yield {bitmap,page,count};}
        finally {bitmap.close();}
      }
      if (pending.length || !(await reader.read()).done) throw pdfError();
    } finally {
      await reader.cancel().catch(()=>{});
      reader.releaseLock();
    }
  }

  // Re-encode pages from pixels, excluding original file metadata. A multiple of
  // three bytes keeps all but the last base64 chunk free of padding.
  async function encodedPixels(canvas) {
    const png = await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
    if (!png?.size) throw new Error("無法編碼這張影像，請縮小勾選範圍後再試。");
    const chunks = [], step = 3 * 1024 * 1024;
    for (let i=0; i<png.size; i+=step) {
      const chunk = png.slice(i,i+step);
      chunks.push(await new Promise((resolve,reject)=>{
        const reader = new FileReader();
        reader.onerror = ()=>reject(reader.error);
        reader.onload = ()=>resolve(new Blob([reader.result.slice(reader.result.indexOf(",")+1)]));
        reader.readAsDataURL(chunk);
      }));
    }
    return new Blob(chunks);
  }

  function div(cls,...children) {
    const node = el("div");
    node.className = cls;
    node.append(...children);
    return node;
  }

  // A measurement cell can contain a free-text note. Include only acuity notation
  // in the portable document, never the surrounding clinical narrative.
  function acuityText(raw) {
    return String(raw).split(" ／ ").map(part=>{
      const text = part.trim();
      const rest = text.replace(/[a-z]+/gi,word=>
        /^(?:CF|FC|HM|LP|NLP|PL|NPL|PH|cc|sc|c|s|glasses|pinhole|logmar|m|cm|ft|at|face)$/i.test(word) ? "" : word);
      if (text.length>70 || /\d{4}|\d+\s*[-/]\s*\d+\s*[-/]\s*\d+/.test(text) ||
          !/^[\d\s.,+\-±/@()~]*$/.test(rest)) return "非標準文字已隱去";
      return text;
    }).join(" ／ ");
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
    const doc = document.implementation.createHTMLDocument("IVI 病程");
    doc.documentElement.lang = "zh-Hant";
    const charset = el("meta"), viewport = el("meta"), policy = el("meta");
    charset.setAttribute("charset","utf-8");
    viewport.name="viewport";viewport.content="width=device-width, initial-scale=1";
    policy.httpEquiv="Content-Security-Policy";
    const nonce=btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))));
    policy.content="default-src 'none'; script-src 'nonce-"+nonce+"'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
    doc.head.prepend(charset,policy,viewport);
    doc.head.append(el("style",assets.css));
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
    // Serialize only the small, escaped markup. Never ask the DOM or JS to
    // materialize a string containing every image in a long treatment course.
    const parts = doc.documentElement.outerHTML.split('<img data-pixels=""');
    if (parts.length !== pixels.length+1) throw new Error("輸出影像數量不符，請重新核對。");
    const output = ["<!doctype html>\n",parts[0]];
    pixels.forEach((blob,i)=>output.push('<img src="data:image/png;base64,',blob,'"',parts[i+1]));
    return new Blob(output,{type:"text/html;charset=utf-8"});
  }

  async function asset(path) {
    const response=await fetch(path,{redirect:"error"});
    const text=await response.text();
    if (!response.ok || !text || /<\/(style|script)/i.test(text))
      throw new Error("無法讀取研討報告的圖表或樣式，請重新開啟程式。");
    return text;
  }

  async function prepare(data,pick,{summary,summaryLines}={}) {
    const rows=selected(data,pick);
    if (!rows.length) throw new Error("請先選取要輸出的資料。");
    const sources=rows.flatMap(row=>row.images.map(target=>({date:row.date,target})));
    for (const {target} of sources)
      if (new URL(target.url,location.href).origin!==location.origin) throw new Error("附件網址異常。");
    const [paper,css,trend]=await Promise.all([asset("/retina-paper.css"),
      asset("/retina-trend.css"),asset("/retina-trend.js")]);
    const dialog=el("dialog"), title=el("h2","匯出研討報告"), close=el("button","×");
    dialog.className="r-proof";
    dialog.setAttribute("aria-label",title.textContent);
    close.setAttribute("aria-label","關閉");
    close.onclick=()=>dialog.close();
    const header=el("header");
    header.append(title,close);
    dialog.append(header);
    const counts=summary || rows.length+" 個日期 · "+sources.length+" 份附件";
    if (summaryLines?.length) {
      const details=el("details");
      details.append(el("summary",counts),...summaryLines.map(line=>el("div",line)));
      dialog.append(details);
    } else dialog.append(el("p",counts));

    const dates=el("input"),datesLabel=el("label"),download=el("button","下載單檔網頁");
    dates.type="checkbox";
    datesLabel.append(dates,"另外列出實際日期");
    download.className="r-strong";
    const edit=el("button","遮蔽影像"),editor=el("section");
    const frame=div("r-proof-image"),canvas=el("canvas"),ctx=canvas.getContext("2d");
    const undo=el("button","復原遮蔽"),back=el("button","上一張"),next=el("button","下一張");
    const select=el("select");
    select.setAttribute("aria-label","選擇遮蔽影像");
    const status=el("p"),footer=el("footer");
    status.setAttribute("role","status");
    footer.append(datesLabel,download);
    if (sources.length) {
      edit.setAttribute("aria-expanded","false");
      const hint=el("span","圖中的文字會保留，可選擇遮蔽。");
      dialog.append(group(edit,hint));
      frame.append(canvas);
      editor.hidden=true;
      editor.append(group(back,select,next,undo),frame);
      dialog.append(editor);
    }
    dialog.append(status,footer);
    document.body.append(dialog);

    let original, start, busy=false, items=[], masks=[];
    const controller = new AbortController();
    const index=()=>select.selectedIndex;
    function lock(value) {
      busy=value;
      dates.disabled=edit.disabled=download.disabled=select.disabled=busy;
      back.disabled=busy || index()<=0;
      next.disabled=busy || index()>=items.length-1;
      undo.disabled=busy || !original || !masks[index()]?.length;
    }
    function paint(img,rects,extra) {
      ctx.clearRect(0,0,canvas.width,canvas.height);
      ctx.drawImage(img,0,0);
      ctx.fillStyle="#111";
      for(const rect of [...rects,extra]) if(rect) ctx.fillRect(...rect);
    }
    async function load(target,i,rects) {
      const img=new Image();
      img.src=target.url;
      try { await img.decode(); }
      catch {throw new Error("無法載入第 "+(i+1)+" 張影像，請確認來源或取消勾選。");}
      if (!dialog.open) return;
      canvas.width=img.naturalWidth;
      canvas.height=img.naturalHeight;
      paint(img,rects);
      return img;
    }

    // Masks are optional. Retain them by attachment and PDF page, independently of navigation.
    function caption(i) {
      const {date,target}=items[i];
      return [i+1+" / "+items.length,date,eye(target.eye),target.name,masks[i].length?"已遮蔽":""].join("　");
    }
    function changed() {
      select.options[index()].text=caption(index());
      paint(original,masks[index()]);
      undo.disabled=!masks[index()].length;
    }
    function point(e) {
      const b=canvas.getBoundingClientRect();
      return [Math.round((e.clientX-b.left)*canvas.width/b.width),Math.round((e.clientY-b.top)*canvas.height/b.height)];
    }
    function box(e) {
      const [x,y]=point(e);
      return [Math.min(start[0],x),Math.min(start[1],y),Math.abs(x-start[0]),Math.abs(y-start[1])];
    }
    canvas.onpointerdown=e=>{
      if (!original || busy || !e.isPrimary || e.button!==0) return;
      start=point(e);canvas.setPointerCapture(e.pointerId);
    };
    canvas.onpointermove=e=>{if(start && e.isPrimary) paint(original,masks[index()],box(e));};
    canvas.onpointerup=e=>{
      if (!start || !e.isPrimary) return;
      const rect=box(e);
      if(rect[2]&&rect[3]) masks[index()].push(rect);
      start=null;changed();
    };
    canvas.onpointercancel=()=>{start=null;if(original) paint(original,masks[index()]);};
    undo.onclick=()=>{masks[index()].pop();changed();};
    async function preview(i) {
      select.selectedIndex=i;
      start=original=null;
      lock(true);
      status.textContent="載入中…";
      canvas.width=canvas.height=1;
      try {
        original=await load(items[i].target,i,masks[i]);
        status.textContent="拖曳框選需要遮蔽的區域。";
      } catch(e) {status.textContent=e.message;}
      finally {lock(false);}
    }
    function collapse() {
      editor.hidden=true;
      edit.setAttribute("aria-expanded","false");
      const count=masks.filter(rects=>rects.length).length;
      edit.textContent=count?"已遮蔽 "+count+" 張":"遮蔽影像";
      original=start=null;
      canvas.width=canvas.height=1;
      status.textContent="";
    }
    edit.onclick=async ()=>{
      if (!editor.hidden) return collapse();
      if (!select.options.length) {
        lock(true);
        try {
          items=await previewPages(sources,controller.signal);
          if (!dialog.open) return;
          masks=items.map(()=>[]);
          items.forEach((_,i)=>select.add(new Option(caption(i))));
          back.hidden=next.hidden=items.length===1;
        } catch(e) {
          status.textContent=e.message;
          lock(false);
          return;
        }
      }
      editor.hidden=false;
      edit.setAttribute("aria-expanded","true");
      edit.textContent="收合遮蔽工具";
      preview(index());
    };
    select.onchange=()=>preview(index());
    back.onclick=()=>preview(index()-1);
    next.onclick=()=>preview(index()+1);

    download.onclick=async ()=>{
      if (busy || start) return;
      collapse();
      lock(true);
      try {
        // One stream per distinct PDF. The same asset may occur in multiple
        // reports, with independent masks, captions and selections.
        const edits=new Map(), pdfs=new Map(), rendered=new Map();
        for (const {target} of sources) {
          edits.set(target,[]);
          rendered.set(target,[]);
          if (target.mime==="application/pdf") {
            if (!pdfs.has(target.url)) pdfs.set(target.url,[]);
            pdfs.get(target.url).push(target);
          }
        }
        items.forEach(({source},i)=>edits.get(source).push(masks[i]));
        for (const [i,{target}] of sources.entries()) {
          if (rendered.get(target).length) continue;
          const progress="正在匯出附件　"+(i+1)+" / "+sources.length;
          status.textContent=progress;
          if (target.mime==="application/pdf") {
            for await (const {bitmap,page,count} of pdfPages(target,controller.signal)) {
              status.textContent=progress+"　PDF "+page+" / "+count;
              canvas.width=bitmap.width;
              canvas.height=bitmap.height;
              let originalPixels;
              for (const entry of pdfs.get(target.url)) {
                const changes=edits.get(entry);
                if (changes.length && changes.length!==count) throw pdfError();
                const rects=changes[page-1] || [];
                let pixels=originalPixels;
                if (rects.length || !pixels) {
                  paint(bitmap,rects);
                  pixels=await encodedPixels(canvas);
                  if (!rects.length) originalPixels=pixels;
                }
                rendered.get(entry).push({...asPage(entry,page),pixels});
                if (!dialog.open) return;
              }
            }
          } else {
            await load(target,i,edits.get(target)[0] || []);
            if (!dialog.open) return;
            rendered.get(target).push({...target,pixels:await encodedPixels(canvas)});
          }
          if (!dialog.open) return;
        }
        const pages=rows.map(row=>({...row,images:row.images.flatMap(image=>rendered.get(image))}));
        const blob=build(pages,pick,data,dates.checked,{css:paper+"\n"+css,trend});
        const link=el("a"); link.download="IVI-course.html";link.href=URL.createObjectURL(blob);
        document.body.append(link);link.click();link.remove();
        setTimeout(()=>URL.revokeObjectURL(link.href),60000);
        dialog.close();
      } catch(e) {
        status.textContent=e.message;
        lock(false);
      } finally {
        canvas.width=canvas.height=1;
      }
    };
    return new Promise(resolve=>{
      dialog.onclose=()=>{controller.abort();dialog.remove();resolve();};
      dialog.showModal();
    });
  }
  return {prepare};
})();
