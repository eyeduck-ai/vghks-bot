"use strict";

// Work only on authorized, already downloaded attachments for the selected patient.
window.GlaucomaCapture = (() => {
  const names = {oct:GlaucomaTrend.rnflNames,vf:["MD","PSD","VFI","Fovea"]};
  const units = {MD:"dB",PSD:"dB",VFI:"%",Fovea:"dB"};
  const formats = {...Object.fromEntries(names.oct.map(name=>[name,[1,999,0]])),
    MD:[-99.99,99.99,2],PSD:[0,99.99,2],VFI:[0,100,0],Fovea:[0,99,0]};
  const normalize = field => field.value.normalize("NFKC").trim().replace(/^−/,"-");
  function parseValue(raw,name) {
    const [min,max,digits] = formats[name], value = Number(raw);
    return /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/.test(raw) && value>=min && value<=max &&
      value===Number(value.toFixed(digits)) ? value : null;
  }
  const messages = {unknown:"無法確認眼別或數據",unconfirmed:"辨識結果不確定",
    unsupported:"不支援此報告版型",unavailable:"本機辨識暫時無法使用"};
  const keyFor = (report,file) => JSON.stringify([report.id,file.digest]);
  const missing = ({file})=>!file.capture || file.capture.stale || file.capture.status==="unavailable";
  const eligible = (report,file) => Object.hasOwn(names,report.kind) &&
    ["image/jpeg","image/jpg","image/png","application/pdf"].includes(file.mime);
  function el(tag,text,cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(text,run,cls) {
    const node = el("button",text,cls);
    node.type = "button"; node.onclick = run;
    return node;
  }
  function create({api,trigger,status,current,render,open,reloadOnClose,scheduled}) {
    let session, paused = false, reviewing, clock;
    const live = s => s && s === session && current(s.course);
    const active = s => !paused && ["queued","running"].includes(s?.work.state);
    function update() {
      const s = session;
      trigger.hidden = status.hidden = !s?.items.length;
      const pending = s?.items.filter(missing) || [];
      const running = active(s) && pending.length;
      if (clock && !running) {
        clock.dispose();
        clock = null;
      }
      if (trigger.hidden) {status.replaceChildren(); return;}
      const count = s.items.length - pending.length, held = paused || s.work.state==="paused";
      status.textContent = (running ? "擷取中 " : held && pending.length ? "已暫停 " : "已處理 ")+count+" / "+s.items.length;
      if (pending.length) status.append(" · 待處理 "+pending.length+" 份");
      if (s.work.state==="failed") status.append(" · 本機擷取未完成，可重試");
      if (running) {
        clock ??= ClinicalUI.elapsed();
        status.append(" · 已用 ",clock);
      }
      trigger.textContent = running ? "暫停擷取" : s.course.ocr?.enabled && pending.length ?
        (held ? "繼續擷取" : "數據擷取") : "核對數據";
      trigger.disabled = s.work.posting || paused && !!pending.length;
    }
    async function submit(command) {
      const s = session;
      if (!live(s) || s.work.posting) return;
      const work = s.work;
      work.posting = true;
      if (command !== "pause") work.state = "queued";
      update();
      try {
        const response = await api("capture",{mrn:s.course.mrn,command});
        work.state = response.state;
        if (session?.work===work && live(session)) scheduled?.();
      } catch (_) {
        work.state = "failed";
      } finally {
        work.posting = false;
        if (session?.work===work && live(session)) update();
      }
    }
    function attach(course,view) {
      const previous = session;
      if (previous?.view !== view) {clock?.dispose(); clock = null;}
      session = null;
      if (course) {
        const items = [];
        for (const day of [...course.dates].reverse()) for (const report of day.reports) {
          for (const file of report.images) if (eligible(report,file) &&
              (course.ocr?.enabled || file.capture)) items.push({report,file,key:keyFor(report,file)});
        }
        const prior = previous?.view === view ? previous : null;
        session = {course,view,items,work:prior?.work || {state:"idle",posting:false}};
        // Register even before the first image is available. The account worker
        // watches later publications and survives patient and frame changes.
        if (!prior && course.ocr?.enabled && course.ocr.auto) void submit("select");
      }
      update();
    }
    trigger.onclick = () => {
      const s = session;
      if (!live(s) || !s.items.length) return;
      const next = s.items.find(missing);
      if (!s.course.ocr?.enabled || !next) {
        const target = s.items.find(({file})=>file.capture?.metrics?.some(m=>!m.verified)) ||
          s.items.find(({file})=>file.capture?.metrics?.length) || s.items[0];
        const values = target.file.capture?.metrics || [];
        return open(target.report,target.file,values.find(m=>!m.verified) || values[0]);
      }
      void submit(active(s) ? "pause" : "resume");
    };
    function pause(value,state) {
      const running = active(session);
      paused = value;
      if (session && state && !session.work.posting) session.work.state = state;
      if (running !== active(session)) reviewing?.refresh();
      update();
    }
    function sync(course) {
      const s = session;
      if (!live(s) || s.course.mrn!==course.mrn) return;
      const files = new Map();
      for (const day of course.dates) for (const report of day.reports)
        for (const file of report.images) if (file.capture) files.set(keyFor(report,file),file.capture);
      for (const task of s.items) if (missing(task) && files.has(task.key) && !s.view.captureDrafts?.has(task.key)) {
        task.file.capture = files.get(task.key);
        reviewing?.refresh(task.key);
      }
      update();
    }
    function review(dialog,report,file,metric,asset) {
      const s = session;
      if (!live(s)) return;
      const first = s.items.findIndex(item=>item.key===keyFor(report,file));
      if (first<0) return;
      const editor = reviewDialog({dialog,items:s.items,first,metric,asset,api,course:s.course,reloadOnClose,
        drafts:s.view.captureDrafts ??= new Map(), valid:()=>live(s) && dialog.open,
        waiting:task=>active(s) && missing(task),
        changed:()=>{render(); update();}});
      reviewing = editor;
      return {...editor,dispose() {reviewing = null; editor.dispose();}};
    }
    return {attach,pause,review,sync,eligible:(report,file)=>eligible(report,file) &&
      !!(session?.course.ocr?.enabled || file.capture)};
  }

  function reviewDialog({dialog,items,first,metric,asset,api,course,drafts,valid,waiting,changed,reloadOnClose}) {
    let task, page, total, img, panel, saving = false, request;
    const editable = !!course.ocr?.editable;
    const viewer = ClinicalImageViewer.create(dialog,{capture:true,blocked:()=>saving});
    const title = dialog.querySelector(".rt-dialog-head h3");
    const pageURL = n => {
      const url = new URL(asset(task.report,task.file),location.href);
      if (task.file.mime === "application/pdf") url.searchParams.set("page",n);
      return url.href;
    };
    function draw(focus) {
      const {report,file,key} = task, capture = file.capture;
      const version = capture?.version || report.capture_version;
      const processing = waiting(task);
      const originals = capture?.original || [];
      const values = capture?.metrics || [];
      const selected = row=>row.page===page;
      const original = originals.filter(selected), current = values.filter(selected);
      const match = (row,name,eye)=>row.name===name && row.eye===eye;
      let draft = drafts.get(key);
      if (draft?.version !== version) draft = {version,edits:new Map()};
      const edits = draft.edits.get(page) || new Map();
      panel.replaceChildren();
      const heading = el("div",null,"g-capture-heading");
      const oct = report.kind==="oct";
      heading.append(el("strong",oct ? "OCT 神經纖維層 RNFL（µm）" : "VF 視野指標"));
      if (total>1) {
        const prev = button("上一頁",()=>show(page-1)), next = button("下一頁",()=>show(page+1));
        prev.disabled = page===1; next.disabled = page===total;
        heading.append(prev,el("span",page+" / "+total),next);
      }
      const hint = el("p",processing ? "本機擷取中…" :
        current.length ? "點選欄位核對原始報告。" : messages[capture?.status] || "本頁尚無擷取數據。","rt-sub");
      const form = el("form"), table = el("table"), head = el("tr");
      form.autocomplete = "off";
      for (const name of ["項目","右眼 OD","左眼 OS"]) head.append(el("th",name));
      if (oct) head.append(el("th","OD−OS"));
      table.append(head);
      const fields = [];
      for (const name of names[report.kind]) {
        const row = el("tr");
        row.append(el("th",oct ? GlaucomaTrend.rnflLabels[name] : name+" ("+units[name]+")"));
        const inputs = [], delta = oct && el("output");
        function showDifference() {
          if (!delta) return;
          const [od,os] = inputs.map(field=>parseValue(normalize(field),name));
          delta.value = od===null || os===null ? "—" : GlaucomaTrend.signed(od-os);
        }
        for (const eye of ["OD","OS"]) {
          const value = current.find(m=>match(m,name,eye)), source = original.find(m=>match(m,name,eye));
          const field = el("input"), cell = el("td"), message = el("small");
          const identity = eye+name;
          field.type = "text"; field.inputMode = name==="Fovea" ? "text" : "decimal";
          field.setAttribute("aria-label",eye+" "+name);
          field.readOnly = !editable || processing;
          field.value = edits.get(identity) ?? String(value?.value ?? "");
          field.placeholder = name==="Fovea" && editable ? "數值 / Off" : "—";
          const locate = () => viewer.highlight(source?.bbox || value?.bbox);
          field.onfocus = field.onclick = locate;
          function status() {
            const modified = edits.has(identity);
            cell.dataset.state = modified ? "edited" : !value ? "" : value.verified ? "verified" : "candidate";
            message.textContent = modified ? "已修改" : value ? value.verified ? "已核對" : "待核對" : "";
            if (source && (modified || source.value !== value?.value)) message.textContent += " 原值 "+source.value;
          }
          field.oninput = () => {
            if (field.value === String(value?.value ?? "")) edits.delete(identity);
            else edits.set(identity,field.value);
            draft.edits.set(page,edits);
            drafts.set(key,draft);
            status();
            showDifference();
          };
          status();
          inputs.push(field);
          fields.push({field,eye,name});
          cell.append(field,message);
          row.append(cell);
        }
        if (oct) {
          const cell = el("td");
          delta.dataset.rnfl = name;
          delta.setAttribute("aria-label",name+" 雙眼差值 OD−OS（µm）");
          showDifference();
          cell.append(delta);
          row.append(cell);
        }
        table.append(row);
      }
      const actions = el("div",null,"g-capture-actions");
      const result = el("p","","rt-sub");
      result.setAttribute("role","status");
      const save = el("button","儲存本頁","rt-primary");
      save.type = "submit";
      save.disabled = processing || !total;
      if (editable) actions.append(save);
      else result.textContent = "唯讀檢閱";
      form.append(table,actions,result);
      panel.append(heading,hint,form);
      form.onsubmit = async event => {
        event.preventDefault();
        if (!editable || processing || !total || saving || !valid()) return;
        const metrics = [];
        for (const {field,name,eye} of fields) {
          const raw = normalize(field);
          if (!raw) continue;
          if (name==="Fovea" && /^(off|<\s*0)$/i.test(raw)) {
            metrics.push({name,eye,value:raw.startsWith("<") ? "<0" : "Off",page,verified:true});
            continue;
          }
          const value = parseValue(raw,name);
          if (value===null) {
            const [min,max,digits] = formats[name];
            result.textContent = eye+" "+name+" 請輸入 "+min+" 至 "+max+
              (name==="Fovea" ? " 的整數、<0 或 Off。" : digits ? "，最多兩位小數。" : " 的整數。");
            field.focus();
            return;
          }
          metrics.push({name,eye,value,page,verified:true});
        }
        if (!metrics.length && !current.length) {result.textContent = "本頁無可儲存的數據。"; return;}
        saving = true;
        for (const node of panel.querySelectorAll("button,input")) node.disabled = true;
        result.textContent = "儲存中…";
        try {
          const response = await api("verify",{mrn:course.mrn,report_id:report.id,id:file.digest,version,page,metrics});
          if (!valid()) return;
          file.capture = response.capture;
          draft.version = file.capture.version;
          draft.edits.delete(page);
          if (!draft.edits.size) drafts.delete(key);
          changed();
          draw();
          panel.querySelector('[role="status"]').textContent = "已儲存本頁數據。";
        } catch (e) {
          if (!valid()) return;
          reloadOnClose();
          draw();
          panel.querySelector('[role="status"]').textContent = e.message;
        } finally {saving = false;}
      };
      if (focus) fields.find(f=>match(f,focus.name,focus.eye))?.field.focus();
    }
    function show(n,focus) {
      if (!valid() || saving || n<1 || (total && n>total)) return;
      page = n;
      viewer.highlight(null);
      img.src = pageURL(n);
      draw(focus);
    }
    viewer.pages(items,first,"數據核對 ",item=>{
      request?.abort();
      task = item;
      const {report,file} = task, pdf = file.mime === "application/pdf";
      total = pdf ? file.capture?.page_count || 0 : 1;
      title.textContent = [report.date,report.time,GlaucomaTrend.labels[report.kind],"數據核對"].filter(Boolean).join(" · ");
      img = el("img");
      img.alt = title.textContent;
      panel = el("section",null,"g-capture-panel");
      viewer.preview(img,panel);
      show(metric?.page || file.capture?.metrics?.[0]?.page || 1,metric);
      metric = null;
      if (pdf && !total) {
        const {signal} = request = new AbortController();
        fetch(pageURL(0),{cache:"no-store",redirect:"error",signal}).then(res=>res.json()).then(({pages})=>{
          if (signal.aborted || !valid()) return;
          if (!Number.isSafeInteger(pages) || pages<1) throw new Error();
          total = pages;
          draw();
        }).catch(()=>{
          if (!signal.aborted && valid()) panel.querySelector('[role="status"]').textContent = "無法取得 PDF 頁數。";
        });
      }
    });
    return {locked:()=>saving,discard:()=>{},dispose() {request?.abort(); viewer.dispose();},
      refresh(key) {if (valid() && !saving && (key ? task.key===key : missing(task))) draw();}};
  }
  return {create};
})();
