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

  // JPEG's first TIFF directory may specify a rotation or reflection. Never
  // discard it when the orientation is non-default or cannot be determined.
  function uprightExif(segment) {
    const view=new DataView(segment.buffer,segment.byteOffset,segment.length);
    if (view.byteLength<8) return false;
    const order=view.getUint16(0), little=order===0x4949;
    if ((!little && order!==0x4d4d) || view.getUint16(2,little)!==42) return false;
    const start=view.getUint32(4,little);
    if (start<8 || start+2>view.byteLength) return false;
    const end=start+2+12*view.getUint16(start,little);
    if (end>view.byteLength) return false;
    for (let p=start+2;p<end;p+=12) {
      if (view.getUint16(p,little)===0x112)
        return view.getUint16(p+2,little)===3 && view.getUint32(p+4,little)===1 && view.getUint16(p+8,little)===1;
    }
    return true;
  }

  // Keep the compressed scan(s), including byte stuffing and restart markers.
  // APP/COM may contain identifiers, thumbnails or a second picture. Only copy
  // known coding segments through EOI. Other cases use the rendered pixels.
  function reportJPEG(bytes) {
    if (bytes[0]!==0xff || bytes[1]!==0xd8) return null;
    const chunks=[];
    let keep=0, pos=2, frame=false, scan=false;
    while (pos<bytes.length) {
      const marker=pos;
      if (bytes[pos++]!==0xff) return null;
      while (bytes[pos]===0xff) pos++;
      const code=bytes[pos++];
      if (code===0xd9 && scan) {
        chunks.push(bytes.subarray(keep,pos));
        return new Blob(chunks,{type:"image/jpeg"});
      }
      if (pos+2>bytes.length) return null;
      const size=bytes[pos]*256+bytes[pos+1],end=pos+size;
      if (size<2 || end>bytes.length) return null;
      if ((code>=0xe0 && code<=0xef) || code===0xfe) {
        const payload=bytes.subarray(pos+2,end);
        const name=String.fromCharCode(...payload.subarray(0,12));
        if ((code===0xe1 && name.startsWith("Exif\0\0") && !uprightExif(payload.subarray(6))) ||
            (code===0xe2 && name.startsWith("ICC_PROFILE")) ||
            (code===0xee && name.startsWith("Adobe"))) return null;
        if (keep<marker) chunks.push(bytes.subarray(keep,marker));
        keep=end;
      } else if (code===0xc0 || code===0xc1 || code===0xc2) {
        const channels=bytes[pos+7];
        if (frame || ![1,3].includes(channels) || size!==8+3*channels) return null;
        // Without JFIF, other component IDs may change the interpretation to RGB.
        if (channels===3 && (bytes[pos+8]!==1 || bytes[pos+11]!==2 || bytes[pos+14]!==3)) return null;
        frame=true;
      } else if (code===0xda) {
        if (!frame || size<8 || size!==6+2*bytes[pos+2]) return null;
        scan=true;
        pos=end;
        while (pos<bytes.length) {
          const ff=bytes.indexOf(0xff,pos);
          if (ff<0) return null;
          pos=ff+1;
          while (bytes[pos]===0xff) pos++;
          if (bytes[pos]!==0 && !(bytes[pos]>=0xd0 && bytes[pos]<=0xd7)) {
            pos=ff;
            break;
          }
          pos++;
        }
        continue;
      } else if (code!==0xdb && code!==0xc4 && code!==0xdd) return null;
      pos=end;
    }
    return null;
  }

  // Quality 1 can still mean lossy WebP in some browsers. Verify the actual
  // RIFF chunks (an ICC profile can precede VP8L) rather than trusting MIME.
  async function losslessWebP(blob) {
    if (blob?.type!=="image/webp" || blob.size<20) return false;
    // Browser-generated WebP headers are small. Bound the extra copy even for a full PDF page.
    const view=new DataView(await blob.slice(0,4096).arrayBuffer());
    const tag=p=>view.getUint32(p);
    if (tag(0)!==0x52494646 || tag(8)!==0x57454250 || view.getUint32(4,true)+8!==blob.size) return false;
    for (let p=12;p+8<=view.byteLength;) {
      const type=tag(p), size=view.getUint32(p+4,true);
      if (p+8+size>blob.size) return false;
      if (type===0x5650384c)
        return size>=5 && p+8<view.byteLength && view.getUint8(p+8)===0x2f && p+8+size+size%2===blob.size; // VP8L
      if (type!==0x56503858 && type!==0x49434350) return false; // VP8X, ICCP
      p+=8+size+(size%2);
    }
    return false;
  }

  async function encodedPixels(canvas) {
    const webp=await new Promise(resolve=>canvas.toBlob(resolve,"image/webp",1)).catch(()=>null);
    if (await losslessWebP(webp)) return encodedImage(webp);
    const png=webp?.type==="image/png" ? webp : await new Promise(resolve=>canvas.toBlob(resolve,"image/png"));
    if (!png?.size || png.type!=="image/png") throw new Error("無法編碼這張影像，請縮小勾選範圍後再試。");
    return encodedImage(png);
  }

  // A multiple of three bytes keeps all but the last base64 chunk unpadded.
  async function encodedImage(image) {
    const chunks = [], step = 3 * 1024 * 1024;
    for (let i=0; i<image.size; i+=step) {
      const chunk = image.slice(i,i+step);
      chunks.push(await new Promise((resolve,reject)=>{
        const reader = new FileReader();
        reader.onerror = ()=>reject(reader.error);
        reader.onload = ()=>resolve(new Blob([reader.result.slice(reader.result.indexOf(",")+1)]));
        reader.readAsDataURL(chunk);
      }));
    }
    return {mime:image.type,base64:new Blob(chunks)};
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

  function paperFor(title,rows,css,firstColumn,views={timeline:true,chart:true}) {
    const {doc,nonce}=documentFor(title,css);
    const main=el("main"),head=el("header"),timeline=div("paper-timeline"),chart=div("");
    head.append(el("h1",title),el("p",rows.length+" 個日期 · 首個選取日為第 0 週"));
    if (views.timeline && views.chart) head.append(tabsFor(timeline,chart));
    else {
      timeline.id="timeline";
      chart.id="chart";
      head.append(el("strong",views.chart?"趨勢圖":"影像時間軸"));
    }
    const restore=el("button","展開所有欄"),restoreDays=el("button","展開所有日期");
    restore.className="restore";
    restoreDays.className="restore-days";
    restoreDays.hidden=true;
    const headings=div("columns",div("when",el("span",firstColumn),restore));
    const pan=div("paper-pan",el("button","‹ 上一欄"),el("span"),el("button","下一欄 ›"));
    pan.hidden=true;
    pan.setAttribute("role","group");
    pan.setAttribute("aria-label","橫向捲動檢查欄");
    const board=div("paper-scroll");
    board.setAttribute("role","region");
    board.setAttribute("aria-label","就診紀錄與檢查影像");
    timeline.append(restoreDays,div("paper-sticky",pan,div("paper-head",headings)),board);
    main.append(head);
    if (views.timeline) main.append(timeline);
    else {
      // The chart reads only the selected, masked sources. Keep its backing
      // figures inert and outside the document, including when printing.
      const sources=el("template");
      sources.id="paper-sources";
      sources.content.append(timeline);
      main.append(sources);
    }
    if (views.chart) main.append(chart);
    return {doc,nonce,main,head,timeline,chart,headings,board,zero:rows[0].date};
  }

  function visitFor(row,zero,absolute) {
    const article=el("article"),when=el("h2");
    article.dataset.day=Math.round((Date.parse(row.date)-Date.parse(zero))/86400000);
    if (!row.images.length) article.className="compact";
    when.append(el("span",week(row.date,zero)));
    if (absolute) when.append(el("small",row.date));
    return {article,when};
  }

  function timelineOptions(head,timeline) {
    if (!timeline.parentElement) return;
    function checkbox(id,text) {
      const label=el("label"),input=el("input");
      input.type="checkbox";
      input.id=id;
      label.append(input,text);
      head.append(label);
    }
    if (timeline.querySelector("figure") && timeline.querySelector("article.compact"))
      checkbox("reports-only","只看有報告的日期");
    if (timeline.querySelector(".pager")) checkbox("expand","展開全部影像");
  }

  // Embedded in both saved reports. Only the sanitized document is available here.
  function bindTimeline(timeline) {
    const one=(node,selector)=>node.querySelector(selector);
    const all=(node,selector)=>Array.from(node.querySelectorAll(selector));
    const headers=all(timeline,".columns > button");
    const reset=one(timeline,".restore");
    reset.hidden=!headers.length;
    // Only the body scrolls horizontally. Keeping the header outside that
    // viewport lets it follow vertical page scrolling even on long courses.
    const board=one(timeline,".paper-scroll"),head=one(timeline,".paper-head");
    const pan=one(timeline,".paper-pan"),[prev,hint,next]=pan.children;
    function sync() {
      if (!board.clientWidth) return;
      const end=board.scrollWidth-board.clientWidth;
      head.scrollLeft=board.scrollLeft;
      pan.hidden=end<=1 || !head.offsetHeight;
      if (pan.hidden) return;
      prev.disabled=board.scrollLeft<1;
      next.disabled=board.scrollLeft>=end-1;
      const direction=prev.disabled?"往右":next.disabled?"往左":"左右";
      const message=direction+"捲動查看更多檢查欄 · Shift ＋ 滾輪";
      if (hint.textContent!==message) hint.textContent=message;
    }
    function move(left) {
      board.scrollLeft=left;
      sync();
    }
    const offset=button=>button.offsetLeft-headers[0].offsetLeft;
    prev.onclick=()=>move(headers.map(offset).findLast(x=>x<board.scrollLeft-1) ?? 0);
    next.onclick=()=>move(headers.map(offset).find(x=>x>board.scrollLeft+1) ?? board.scrollWidth);
    board.onscroll=sync;
    head.addEventListener("focusin",event=>{
      const button=event.target;
      if (!headers.includes(button)) return;
      const start=offset(button), end=button.offsetLeft+button.offsetWidth-board.clientWidth;
      if (start<board.scrollLeft) move(start);
      else if (end>board.scrollLeft) move(end);
      else sync();
    });
    function wheel(event) {
      if (pan.hidden || event.ctrlKey || event.metaKey || event.altKey) return;
      const before=board.scrollLeft;
      const amount=Math.abs(event.deltaX)>Math.abs(event.deltaY) ? event.deltaX : event.deltaY;
      move(before+amount*(event.deltaMode===1?32:event.deltaMode===2?board.clientWidth:1));
      if (board.scrollLeft!==before) event.preventDefault();
    }
    head.onwheel=wheel;
    board.onwheel=event=>{if (event.shiftKey) wheel(event);};
    new ResizeObserver(sync).observe(board);
    const columns=headers.map((button,index)=>{
      const cells=all(timeline,'[data-col="'+index+'"]');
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
      const sizes=folded.map(small=>small?"var(--fold)":"minmax(0,1fr)");
      const closed=folded.filter(Boolean).length;
      timeline.style.setProperty("--exams-min","calc("+closed+" * var(--fold) + "+
        (columns.length-closed)+" * var(--exam-min))");
      timeline.style.setProperty("--tracks",sizes.join(" "));
      timeline.classList.toggle("detached",folded[0] || folded[1]);
      columns.forEach(({cells},i)=>{
        for (const cell of cells) cell.classList.toggle("folded",folded[i] && (cell.dataset.eye!=="OU" || folded[i+1]));
      });
      reset.disabled=!folded.some(Boolean);
      sync();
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
      for (const button of dateButtons) {
        button.setAttribute("aria-expanded","true");
        button.closest("article").classList.remove("day-folded");
      }
      restoreDays.hidden=true;
    };
    return (index,row)=>{
      if (reportsOnly && row.classList.contains("compact")) reportsOnly.checked=false;
      if (dateButtons[index]?.getAttribute("aria-expanded")==="false") dateButtons[index].click();
    };
  }

  function sourceTimeline() {
    const timeline=document.getElementById("timeline");
    if (timeline) return timeline;
    // Let the viewer decode adjacent pages without displaying a timeline.
    const sources=document.getElementById("paper-sources");
    return sources.timeline ||= document.adoptNode(sources.content.firstElementChild);
  }

  function navigate(drawTrend) {
    const tabs=document.querySelector(".paper-tabs"), buttons=tabs ? [...tabs.children] : [];
    const timeline=sourceTimeline(), chart=document.getElementById("chart");
    const reveal=timeline.isConnected && bindTimeline(timeline);
    const zero=timeline.querySelector("article h2 small")?.textContent;
    const dayLabel=zero ? date=>date+" · "+week(date,zero) : undefined;
    function activate(tab) {
      const show=tab===buttons[1];
      for (const button of buttons) {
        button.setAttribute("aria-selected",String(button===tab));
        button.tabIndex=button===tab?0:-1;
      }
      timeline.hidden=show;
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
    if (tabs) {
      activate(buttons[0]);
      tabs.hidden=false;
    } else if (chart) {
      // The caller first needs to bind the returned labels and callbacks.
      queueMicrotask(drawTrend);
    }

    // Chromium prints the screen-sized SVG before ResizeObserver runs. Draw at
    // paper scale and fit the chosen interval, including a nonzero scroll offset.
    let restore;
    window.addEventListener("beforeprint",()=>{
      if (reveal) for (const img of timeline.querySelectorAll("img")) img.loading="eager";
      const scroll=chart?.querySelector(".ctw-scroll");
      if (restore || !chart || chart.hidden || !scroll?.clientWidth) return;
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
    function jump(index) {
      const row=timeline.querySelectorAll("article")[index];
      if (!row) return;
      reveal(index,row);
      activate(buttons[0]);
      row.tabIndex=-1;
      row.focus({preventScroll:true});
      row.scrollIntoView({block:"start"});
    }
    return {jump:tabs ? jump : null,dayLabel};
  }

  // The page on screen remains authoritative until the requested image is
  // decoded. Consecutive taps advance from the last request, even on slow phones.
  function photoPager(photos,current,show,host) {
    let pending,error;
    async function go(index) {
      error?.remove();
      pending=null;
      if (index===current()) return;
      const ticket=pending={index,session:photoSession};
      const active=()=>ticket===pending && ticket.session===photoSession && !host.closest("dialog:not([open])");
      const img=photos[index].querySelector("img");
      img.loading="eager";
      try {
        await img.decode();
      } catch {
        if (!active()) return;
        pending=null;
        error=document.createElement("span");
        error.setAttribute("role","alert");
        error.textContent="無法讀取第 "+(index+1)+" 張影像，請重新匯出報告。";
        host.append(error);
        return;
      }
      if (!active()) return;
      pending=null;
      show(index);
    }
    function step(delta) {
      const base=pending?.session===photoSession ? pending.index : current();
      go((base+delta+photos.length)%photos.length);
    }
    return {step,go};
  }

  // On the timeline leave vertical scrolling and page zoom to the browser.
  // Only the modal owns two-finger zoom and one-finger panning.
  function touchPhotos(area,step,zoom) {
    const points=new Map();
    let drag,pinch,moved;
    function pair() {
      const [a,b]=points.values();
      return {x:(a.x+b.x)/2,y:(a.y+b.y)/2,distance:Math.hypot(a.x-b.x,a.y-b.y)};
    }
    function begin(point,afterPinch=false) {
      drag={...point,left:area.scrollLeft,top:area.scrollTop,
        pan:afterPinch || (zoom && (area.scrollWidth>area.clientWidth+1 || area.scrollHeight>area.clientHeight+1))};
    }
    area.onpointerdown=e=>{
      if (e.pointerType!=="touch") return;
      if (!zoom && (!matchMedia("(max-width:900px)").matches || document.querySelector("#expand:checked"))) return;
      area.setPointerCapture(e.pointerId);
      const point={x:e.clientX,y:e.clientY};
      points.set(e.pointerId,point);
      if (points.size===1) {
        moved=false;
        begin(point);
        return;
      }
      moved=true;
      drag=null;
      if (!zoom || points.size!==2) return;
      const img=area.querySelector("img"),rect=img.getBoundingClientRect();
      if (!img.naturalWidth || !rect.width || !rect.height) return;
      const {x,y,distance}=pair();
      pinch={u:(x-rect.left)/rect.width,v:(y-rect.top)/rect.height,
        scale:rect.width/img.naturalWidth/Math.max(1,distance)};
    };
    area.onpointermove=e=>{
      if (!points.has(e.pointerId)) return;
      points.set(e.pointerId,{x:e.clientX,y:e.clientY});
      if (points.size===2 && pinch) {
        const {x,y,distance}=pair();
        zoom.setScale(pinch.scale*distance,{...pinch,x,y});
      } else if (points.size===1 && drag) {
        const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
        if (Math.hypot(dx,dy)>8) moved=true;
        if (drag.pan) area.scrollTo(drag.left-dx,drag.top-dy);
      }
    };
    area.onpointerup=area.onpointercancel=area.onlostpointercapture=e=>{
      if (!points.delete(e.pointerId)) return;
      const swipe=drag && !drag.pan && !pinch && e.type==="pointerup";
      pinch=null;
      if (swipe) {
        const dx=e.clientX-drag.x,dy=e.clientY-drag.y;
        if (Math.hypot(dx,dy)>8) moved=true;
        if (Math.abs(dx)>=40 && Math.abs(dx)>Math.abs(dy)*1.5) {
          step(dx<0 ? 1 : -1);
        }
      }
      drag=null;
      if (zoom && points.size===1 && e.type==="pointerup") begin(points.values().next().value,true);
    };
    // A synthetic click following a gesture must not open or resize the image.
    area.addEventListener("click",e=>{
      if (!moved || !e.detail || e.pointerType==="mouse") return;
      e.preventDefault();
      e.stopImmediatePropagation();
      moved=false;
    },true);
  }

  function photoStrip(group,photos,current,show) {
    if (photos.length<2) return;
    const {step}=photoPager(photos,current,show,group);
    for (const photo of photos) touchPhotos(photo,step);
    for (const button of group.querySelectorAll(".pager label,.pager button")) {
      button.onclick=e=>{
        e.preventDefault();
        step(button===button.parentElement.firstElementChild ? -1 : 1);
      };
    }
    group.onkeydown=e=>{
      if (e.key!=="ArrowLeft" && e.key!=="ArrowRight") return;
      e.preventDefault();
      step(e.key==="ArrowRight" ? 1 : -1);
    };
  }

  // Move only the selected, sanitized <img>. No data URL copies or original files.
  function viewPhotos(photos,start,fromTimeline,titleFor,select) {
    ++photoSession;
    const count=photos.length;
    const dialog=document.createElement("dialog");
    dialog.className="paper-viewer";
    dialog.setAttribute("aria-label","影像報告");
    const toolbar=document.createElement("header"),title=document.createElement("strong");
    const position=document.createElement("span"),holder=document.createElement("div");
    position.className="paper-position";
    position.setAttribute("aria-live","polite");
    const control=(text,label,run)=>{
      const button=document.createElement("button");
      button.textContent=text;
      button.title=label;
      button.setAttribute("aria-label",label);
      button.onclick=run;
      return button;
    };
    const {step,go}=photoPager(photos,()=>index,draw,toolbar);
    const prior=control("‹","上一張",()=>step(-1)),next=control("›","下一張",()=>step(1));
    const close=control("×","關閉",finish);
    prior.hidden=next.hidden=count===1;
    toolbar.append(title,prior,position,next,close);
    dialog.append(toolbar,holder);
    document.body.append(dialog);
    const view={fit:"best",scale:1};
    let index,home,zoom,img;
    function restore() {
      if (!home) return;
      img.style.removeProperty("width");
      home.style.removeProperty("min-height");
      home.append(img);
    }
    function draw(n) {
      restore();
      if (view.fit==="original") view.fit="best";
      holder.classList.remove("original");
      index=n;
      title.textContent=titleFor(index);
      position.textContent=(index+1)+" / "+count;
      home=photos[index];
      img=home.querySelector("img");
      // Keep the timeline behind the translucent backdrop at its original height.
      home.style.minHeight=home.getBoundingClientRect().height+"px";
      img.loading="eager";
      holder.append(img);
      if (zoom) zoom.setImage(img);
      else if (imageZoom) {
        zoom=imageZoom(holder,img,view);
        toolbar.insertBefore(zoom.group,prior);
      }
      holder.scrollTo(0,0);
    }
    dialog.onkeydown=e=>{
      if (e.defaultPrevented || e.isComposing || e.altKey || e.ctrlKey || e.metaKey ||
          e.target.closest("input,select,textarea,[contenteditable=true]")) return;
      if (!["ArrowLeft","ArrowRight","Home","End"].includes(e.key)) return;
      e.preventDefault();
      if (e.key==="Home" || e.key==="End") go(e.key==="Home" ? 0 : count-1);
      else step(e.key==="ArrowRight" ? 1 : -1);
    };
    // close events are asynchronous. Return the image before the timeline
    // becomes interactive again, including when printing from the viewer.
    function finish() {
      if (!dialog.isConnected) return;
      ++photoSession;
      window.removeEventListener("beforeprint",finish);
      zoom?.destroy();
      restore();
      select(index);
      dialog.close();
      dialog.remove();
      if (fromTimeline) (home.querySelector("input") || home).focus({preventScroll:true});
    }
    dialog.oncancel=e=>{e.preventDefault();finish();};
    dialog.onclose=finish;
    window.addEventListener("beforeprint",finish);
    holder.onclick=()=>{
      if (zoom) zoom.fit(view.fit==="original" ? "best" : "original");
      else holder.classList.toggle("original");
    };
    draw(start);
    dialog.showModal();
    if (zoom) touchPhotos(holder,step,zoom);
  }

  function scriptFor(nonce,trend,init,...vocabulary) {
    const args=vocabulary.map(value=>JSON.stringify(value).replaceAll("<","\\u003c"));
    // Serialize the same self-contained timeline and viewer into each HTML.
    const zoom=window.ClinicalUI?.zoomInput && window.ClinicalImageViewer?.zoomSource?.();
    const program=[";(()=>{","const week="+week.toString()+";",bindTimeline,sourceTimeline,navigate,zoom || "const imageZoom=null;",
      "let photoSession=0;",photoPager,touchPhotos,photoStrip,viewPhotos,
      "("+init.toString()+")("+args.join(",")+");","})();"].join("\n");
    const script=el("script",trend+"\n"+program);
    script.setAttribute("nonce",nonce);
    return script;
  }

  function serialize(doc,pixels) {
    // Serialize only the small, escaped markup. Never ask the DOM or JS to
    // materialize a string containing every image in a long treatment course.
    const parts = doc.documentElement.outerHTML.split('<img data-pixels=""');
    if (parts.length !== pixels.length+1) throw new Error("輸出影像數量不符，請重新核對。");
    const output = ["<!doctype html>\n",parts[0]];
    pixels.forEach((image,i)=>{
      const {mime,base64}=image || {};
      if (!["image/jpeg","image/webp","image/png"].includes(mime) || !(base64 instanceof Blob) || !base64.size)
        throw new Error("影像編碼未完成，請重新匯出。");
      output.push('<img src="data:',mime,';base64,',base64,'"',parts[i+1]);
    });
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
    const [palette,common,paper,windowCss,windowJs,css,trend]=await Promise.all([
      asset("/palette.css"),asset("/clinical-paper.css"),
      asset("/"+tool+"-paper.css"),asset("/clinical-time-window.css"),asset("/clinical-time-window.js"),
      asset("/"+tool+"-trend.css"),asset("/"+tool+"-trend.js")]);
    if (!valid()) return;
    const dialog=el("dialog"), title=el("h2","匯出研討報告"), close=el("button","×");
    dialog.className="r-proof";
    dialog.dataset.backdrop="keep";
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

    const choices=el("fieldset"), hint=el("p");
    choices.className="r-proof-views";
    choices.append(el("legend","報告內容"));
    function viewOption(text) {
      const label=el("label"),input=el("input");
      input.type="checkbox";
      input.checked=true;
      input.onchange=()=>lock(false);
      label.append(input,text);
      choices.append(label);
      return input;
    }
    const timeline=viewOption("影像時間軸"),chart=viewOption("趨勢圖");
    hint.setAttribute("aria-live","polite");
    hint.className="r-proof-hint";
    dialog.append(choices,hint);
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
    dates.checked=true;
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
      const hint=el("span","預設保留 JPEG 原始編碼。圖中文字會保留，可選擇遮蔽。");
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
      choices.disabled=names.disabled=dates.disabled=edit.disabled=select.disabled=busy;
      const empty=!timeline.checked && !chart.checked;
      download.disabled=busy || empty;
      hint.textContent=empty ? "請至少勾選一種報告內容。" : !timeline.checked && sources.length ?
        "只輸出趨勢圖時仍會附上勾選的影像，方便從圖中回看來源。請先確認遮蔽範圍。" : "";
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
    async function load(target,i,rects,{exporting=false}={}) {
      const img=new Image();
      let url,jpeg;
      try {
        const response=await fetch(target.url,{redirect:"error",signal:controller.signal});
        if (!response.ok) throw new Error();
        const source=await response.blob();
        // The attachment's MIME hint may be stale. Never put original bytes in a masked export.
        if (exporting && !rects.length) {
          const magic=new Uint8Array(await source.slice(0,2).arrayBuffer());
          if (magic[0]===0xff && magic[1]===0xd8)
            jpeg=reportJPEG(new Uint8Array(await source.arrayBuffer()));
        }
        // Validate the actual output, even when there is no need for a canvas.
        url=URL.createObjectURL(jpeg || source);
        img.src=url;
        await img.decode();
      } catch {
        throw new Error("無法載入第 "+(i+1)+" 張影像，請確認來源或取消勾選。");
      } finally {
        if (url) URL.revokeObjectURL(url);
      }
      if (!dialog.open) return;
      if (jpeg) return encodedImage(jpeg);
      canvas.width=img.naturalWidth;
      canvas.height=img.naturalHeight;
      paint(img,rects);
      return exporting ? encodedPixels(canvas) : img;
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
      if (busy || start || (!timeline.checked && !chart.checked)) return;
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
            const pixels=await load(target,i,edits.get(target)[0] || [],{exporting:true});
            if (!dialog.open) return;
            rendered.get(target).push({...target,pixels});
          }
          if (!dialog.open) return;
        }
        const pages=rows.map(row=>({...row,images:row.images.flatMap(image=>rendered.get(image))}));
        if (!dialog.open || !valid()) return dialog.close();
        const views={timeline:timeline.checked,chart:chart.checked};
        const styles=views.chart ? [palette,common,paper,windowCss,css] : [palette,common,paper];
        const blob=build(pages,dates.checked,{views,css:styles.join("\n"),trend:views.chart ? windowJs+"\n"+trend : ""},names.checked);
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
  return {el,div,week,acuityText,paperFor,visitFor,timelineOptions,scriptFor,serialize,prepare};
})();
