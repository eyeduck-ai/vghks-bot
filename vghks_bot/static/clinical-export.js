"use strict";
window.ClinicalExport = (() => {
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

  function documentFor(title,css) {
    const doc = document.implementation.createHTMLDocument(title);
    doc.documentElement.lang = "zh-Hant";
    const charset = el("meta"), viewport = el("meta"), policy = el("meta");
    charset.setAttribute("charset","utf-8");
    viewport.name="viewport";viewport.content="width=device-width, initial-scale=1";
    policy.httpEquiv="Content-Security-Policy";
    const nonce=btoa(String.fromCharCode(...crypto.getRandomValues(new Uint8Array(18))));
    policy.content="default-src 'none'; script-src 'nonce-"+nonce+"'; style-src 'unsafe-inline'; img-src data:; base-uri 'none'; form-action 'none'";
    doc.head.prepend(charset,policy,viewport);
    doc.head.append(el("style",css));
    return {doc,nonce};
  }

  function tabsFor(timeline,chart) {
    const tabs=div("paper-tabs");
    tabs.hidden=chart.hidden=true;
    tabs.setAttribute("role","tablist");
    tabs.setAttribute("aria-label","病程檢視");
    for (const [id,label,panel] of [["timeline","影像時間軸",timeline],["chart","趨勢圖",chart]]) {
      const tab=el("button",label);
      tab.id=id+"-tab";
      tab.setAttribute("role","tab");
      tab.setAttribute("aria-controls",id);
      panel.id=id;
      panel.setAttribute("role","tabpanel");
      panel.setAttribute("aria-labelledby",tab.id);
      tabs.append(tab);
    }
    return tabs;
  }

  // Copied into both saved reports. Only the sanitized document is available here.
  function navigate(drawTrend) {
    const tabs=document.querySelector(".paper-tabs"), buttons=[...tabs.children];
    const timeline=document.getElementById("timeline"), chart=document.getElementById("chart");
    const expand=document.querySelector("header label");
    function activate(tab) {
      const show=tab===buttons[1];
      for (const button of buttons) {
        button.setAttribute("aria-selected",String(button===tab));
        button.tabIndex=button===tab?0:-1;
      }
      timeline.hidden=show;
      if (expand) expand.hidden=show;
      chart.hidden=!show;
      if (show) drawTrend();
    }
    for (const tab of buttons) {
      tab.onclick=()=>activate(tab);
      tab.onkeydown=e=>{
        if (!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
        e.preventDefault();
        const next=e.key==="Home"?buttons[0]:e.key==="End"?buttons[1]:buttons.find(b=>b!==tab);
        activate(next);
        next.focus();
      };
    }
    activate(buttons[0]);
    tabs.hidden=false;

    // Chromium prints the screen-sized SVG before ResizeObserver runs. Draw at
    // paper scale and fit the chosen interval, including a nonzero scroll offset.
    let restore;
    window.addEventListener("beforeprint",()=>{
      for (const img of timeline.querySelectorAll("img")) img.loading="eager";
      const scroll=chart.querySelector(".ctw-scroll");
      if (restore || chart.hidden || !scroll?.clientWidth) return;
      scroll.style.width="136mm";
      drawTrend();
      const copy=scroll.querySelector("svg").cloneNode(true);
      copy.setAttribute("viewBox",[scroll.scrollLeft,0,scroll.clientWidth,copy.getAttribute("height")].join(" "));
      copy.setAttribute("preserveAspectRatio","none");
      copy.setAttribute("width","100%");
      copy.style.overflow="hidden";
      scroll.hidden=true;
      scroll.after(copy);
      const heading=document.createElement("strong");
      const text=selector=>chart.querySelector(selector)?.textContent;
      heading.textContent=["趨勢圖",text(".ctw-rail:not([hidden]) .ctw-range") || text(".ctw-caption"),
        text(".paper-eyes [aria-pressed=true]"),text(".ctw-units:not([hidden]) [aria-pressed=true]"),
        text(".gt-class-filter[aria-pressed=true]:not([data-mechanism=''])")].filter(Boolean).join("　");
      chart.prepend(heading);
      restore=()=>{
        copy.remove();
        heading.remove();
        scroll.style.removeProperty("width");
        scroll.hidden=false;
        drawTrend();
      };
    });
    window.addEventListener("afterprint",()=>{restore?.();restore=null;});
    return index=>{
      const row=timeline.querySelectorAll("article")[index];
      if (!row) return;
      activate(buttons[0]);
      row.tabIndex=-1;
      row.focus({preventScroll:true});
      row.scrollIntoView({block:"start"});
    };
  }

  function scriptFor(nonce,trend,init,...vocabulary) {
    const args=[navigate.toString(),...vocabulary.map(value=>JSON.stringify(value).replaceAll("<","\\u003c"))];
    const script=el("script",trend+"\n;("+init.toString()+")("+args.join(",")+");");
    script.setAttribute("nonce",nonce);
    return script;
  }

  function serialize(doc,pixels) {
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

  async function prepare({rows,filename,tool,build,summary,summaryLines,captionEye,customNames=[],valid=()=>true}) {
    if (!rows.length) throw new Error("請先選取要輸出的資料。");
    const sources=rows.flatMap(row=>row.images.map(target=>({date:row.date,target})));
    for (const {target} of sources)
      if (new URL(target.url,location.href).origin!==location.origin) throw new Error("附件網址異常。");
    const [paper,windowCss,windowJs,css,trend]=await Promise.all([
      asset("/"+tool+"-paper.css"),asset("/clinical-time-window.css"),asset("/clinical-time-window.js"),
      asset("/"+tool+"-trend.css"),asset("/"+tool+"-trend.js")]);
    if (!valid()) return;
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

    const names=el("input");
    names.type="checkbox";
    if (customNames.length) {
      const label=el("label"), list=el("details");
      label.append(names,"列出自填藥名與手術名稱");
      list.append(el("summary","核對自填名稱（"+customNames.length+" 項）"),
        ...customNames.map(name=>el("div",name)));
      dialog.append(list,label,el("p","預設以代稱顯示。勾選前請確認自填名稱不含個資。"));
    }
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
      names.disabled=dates.disabled=edit.disabled=download.disabled=select.disabled=busy;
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
      return [i+1+" / "+items.length,date,captionEye?.(target.eye),target.name,masks[i].length?"已遮蔽":""].filter(Boolean).join("　");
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
        if (!dialog.open || !valid()) return dialog.close();
        const blob=build(pages,dates.checked,{css:[paper,windowCss,css].join("\n"),trend:windowJs+"\n"+trend},names.checked);
        const link=el("a"); link.download=filename;link.href=URL.createObjectURL(blob);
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
  return {el,div,week,acuityText,documentFor,tabsFor,scriptFor,serialize,prepare};
})();
