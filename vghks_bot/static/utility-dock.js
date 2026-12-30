"use strict";
// The launcher and its comparison shortcut follow the active native dialog,
// including same-origin tool frames.
window.UtilityDock = (() => {
  const embedded = window.parent !== window;
  const documents = new Map(), slots = new Map(), meters = new Map();
  const inset = 14, size = 46, gap = 9;
  let dock, button, panel, content, notices, clear, badge, face, live, shortcut, count;
  let owner = "", position, drag, moved = false, unread = 0, issues = false, layoutFrame, snooze, iconState;
  const element = (tag, id, text) => {
    const node = document.createElement(tag);
    if (id) node.id = id;
    if (text != null) node.textContent = text;
    if (tag === "button") node.type = "button";
    return node;
  };
  function outside(event) {
    if (panel.hidden || dock.contains(event.target)) return;
    // A backdrop targets the dialog itself, including in a child document.
    // Let dialog-dismiss ignore this press without swallowing report controls.
    if (event.type === "pointerdown" && event.target.tagName === "DIALOG") event.preventDefault();
    close(false);
  }
  function dismiss(event) {
    if (event.type === "cancel" ? event.target.tagName !== "DIALOG" : event.key !== "Escape") return;
    if (panel.hidden && !(event.repeat && event.target === button)) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    close(true);
  }
  function frameFocus(event) {
    // Native PDF viewers receive their own pointer events. Wait for focus
    // to settle, without taking it back from the document being read.
    const doc = event.currentTarget.document;
    if (panel.hidden || dock.ownerDocument !== doc) return;
    window.requestAnimationFrame(() => {
      const target = doc.activeElement;
      if (dock.ownerDocument === doc && ["IFRAME","OBJECT","EMBED"].includes(target?.tagName) &&
          target.id !== "moduleFrame" && target.id !== "cataractFrame") close(false);
    });
  }
  function register(doc) {
    if (!doc?.body || documents.has(doc)) return;
    const state = {stack:[...doc.querySelectorAll("dialog[open]")]};
    documents.set(doc, state);
    doc.addEventListener("pointerdown",outside,true);
    doc.addEventListener("focusin",outside,true);
    doc.addEventListener("keydown",dismiss,true);
    doc.addEventListener("cancel",dismiss,true);
    doc.defaultView?.addEventListener?.("blur",frameFocus);
    doc.defaultView?.addEventListener?.("resize",scheduleLayout);
    doc.defaultView?.visualViewport?.addEventListener("resize",scheduleLayout);
    doc.defaultView?.visualViewport?.addEventListener("scroll",scheduleLayout);
    state.observer = new MutationObserver(records => {
      let changed = false;
      for (const {target,attributeName} of records) {
        if (attributeName === "hidden" && (target.id === "shell" || target.classList.contains("page") ||
            target.id === "moduleFrame" || target.id === "cataractFrame")) changed = true;
        if (target.tagName !== "DIALOG") continue;
        changed = true;
        if (attributeName !== "open") continue;
        state.stack = state.stack.filter(item => item !== target);
        if (target.open) state.stack.push(target);
      }
      if (changed) {
        sync();
        if (!position && panel.hidden) scheduleLayout();
      }
    });
    state.observer.observe(doc.body,{attributes:true,subtree:true,attributeFilter:["open","data-view","hidden"]});
  }
  function top(doc) {
    register(doc);
    const state = documents.get(doc);
    if (!state) return null;
    state.stack = state.stack.filter(item => item.open && item.isConnected);
    for (const item of doc.querySelectorAll("dialog[open]")) if (!state.stack.includes(item)) state.stack.push(item);
    return state.stack.at(-1);
  }
  function host() {
    let target = top(document);
    const active = new Set([document]);
    for (const frame of document.querySelectorAll("#moduleFrame,#cataractFrame")) {
      const doc = frame.contentDocument;
      if (!doc?.body || frame.dataset.account !== owner) continue;
      active.add(doc);
      register(doc);
      if (!target && !frame.hidden && frame.getClientRects().length) target = top(doc);
    }
    for (const [doc,state] of documents) if (!active.has(doc)) {
      state.observer.disconnect();
      doc.removeEventListener("pointerdown",outside,true);
      doc.removeEventListener("focusin",outside,true);
      doc.removeEventListener("keydown",dismiss,true);
      doc.removeEventListener("cancel",dismiss,true);
      doc.defaultView?.removeEventListener?.("blur",frameFocus);
      doc.defaultView?.removeEventListener?.("resize",scheduleLayout);
      doc.defaultView?.visualViewport?.removeEventListener("resize",scheduleLayout);
      doc.defaultView?.visualViewport?.removeEventListener("scroll",scheduleLayout);
      documents.delete(doc);
    }
    return target || document.body;
  }

  // Keep positions relative to the visible area so resizing and switching
  // between the main document and a smaller frame cannot strand the launcher.
  const clamp = (value, min, max) => Math.max(min,Math.min(max,value));
  function bounds() {
    const win = dock.ownerDocument.defaultView, view = win.visualViewport;
    let left = view?.offsetLeft || 0, top = view?.offsetTop || 0;
    let right = left+(view?.width || win.innerWidth), bottom = top+(view?.height || win.innerHeight);
    const frame = win.frameElement?.getBoundingClientRect();
    if (frame) {
      left = Math.max(left,-frame.left);
      top = Math.max(top,-frame.top);
      right = Math.min(right,window.innerWidth-frame.left);
      bottom = Math.min(bottom,window.innerHeight-frame.top);
    }
    return {x:left+inset, y:top+inset, w:Math.max(0,right-left-size-2*inset), h:Math.max(0,bottom-top-size-2*inset)};
  }
  function scheduleLayout() {
    if (layoutFrame || !dock || dock.hidden) return;
    layoutFrame = window.requestAnimationFrame(() => {layoutFrame = null; layout();});
  }
  function controlTop(doc,x,y) {
    const node = doc.elementsFromPoint(x,y).find(n=>!dock.contains(n) &&
      n.matches("button,a,input,select,textarea,[role=button],.collection-bar,.comparison-bar,iframe"));
    if (!node) return null;
    const rect = node.getBoundingClientRect();
    if (node.tagName!=="IFRAME") return rect.top;
    if (node.dataset.account!==owner || !documents.has(node.contentDocument)) return null;
    const inner = controlTop(node.contentDocument,x-rect.left,y-rect.top);
    return inner===null ? null : rect.top+inner;
  }
  function layout(area=bounds()) {
    if (dock.hidden) return;
    const {x,y,w,h} = area;
    const left = Math.round(x+w*(position?.x ?? 1));
    let top = Math.round(y+h*(position?.y ?? 1));
    const centers = [left+size/2];
    if (!shortcut.hidden) {
      // Leave the drag handle under the pointer. Flip the shortcut at the
      // edge, or stack it in a narrow frame with no room on either side.
      const width = shortcut.offsetWidth, before = left-x, after = x+w-left;
      const stacked = Math.max(before,after)<width+gap;
      const dx = stacked ? clamp((size-width)/2,-before,size+after-width) :
        before>=width+gap ? -width-gap : size+gap;
      shortcut.style.left = dx+"px";
      shortcut.style.top = (stacked ? (top-y>=h/2 ? -size-gap : size+gap) : 0)+"px";
      if (!stacked) centers.push(left+dx+width/2);
    }
    // Keep the default corner clear of the patient actions and report controls.
    // Never override a position deliberately selected by the user.
    if (!position) {
      const doc = dock.ownerDocument;
      for (let i=0;i<3 && doc.elementsFromPoint;i++) {
        const hits = centers.map(cx=>controlTop(doc,cx,top+size/2)).filter(hit=>hit!==null);
        if (!hits.length) break;
        const next = Math.min(...hits)-gap-size;
        if (next < y) break;
        top = next;
      }
    }
    dock.style.left = left+"px";
    dock.style.top = top+"px";
    if (panel.hidden) return;
    const width = Math.min(352,w+size);
    const above = top-y-gap, below = y+h-top-gap;
    const up = above >= below;
    const height = Math.max(above,below);
    panel.style.width = width+"px";
    panel.style.left = clamp(left+size-width,x,x+w+size-width)+"px";
    // A very short viewport (for example, an open on-screen keyboard)
    // may need the full visible height. The panel has its own close button.
    panel.style.maxHeight = (height<126 ? h+size : height)+"px";
    panel.style.top = (height<126 ? y : up ? top-gap : top+size+gap)+"px";
    panel.style.transform = height>=126 && up ? "translateY(-100%)" : "none";
  }
  function move(left,top) {
    const area = bounds();
    position = {x:clamp((left-area.x)/(area.w||1),0,1),y:clamp((top-area.y)/(area.h||1),0,1)};
    layout(area);
  }
  function announceMove() {
    live.textContent = "圖示位置，水平 "+Math.round((position?.x??1)*100)+"%，垂直 "+Math.round((position?.y??1)*100)+"%";
  }
  function bindButton() {
    button.addEventListener("pointerdown",event=>{
      if (event.button !== 0 || event.isPrimary === false || drag) return;
      moved = false;
      const rect = dock.getBoundingClientRect();
      drag = {id:event.pointerId,x:event.clientX,y:event.clientY,left:rect.left,top:rect.top};
      button.setPointerCapture(event.pointerId);
    });
    button.addEventListener("pointermove",event=>{
      if (drag?.id !== event.pointerId) return;
      const dx = event.clientX-drag.x, dy = event.clientY-drag.y;
      if (!moved && Math.hypot(dx,dy)<5) return;
      moved = true;
      dock.classList.add("dragging");
      move(drag.left+dx,drag.top+dy);
    });
    function finish(event) {
      if (drag?.id !== event.pointerId) return;
      drag = null;
      dock.classList.remove("dragging");
      if (moved) announceMove();
    }
    for (const name of ["pointerup","pointercancel","lostpointercapture"]) button.addEventListener(name,finish);
    button.addEventListener("click",event=>{
      if (moved && event.detail) {moved=false;return;}
      if (!panel.hidden) {close(true);return;}
      panel.hidden = false;
      layout();
      panel.showPopover?.();
      button.setAttribute("aria-expanded","true");
      unread = 0;
      issues = false;
      summary();
      content.scrollTop = 0;
      panel.focus({preventScroll:true});
    });
    button.addEventListener("keydown",event=>{
      const dir = {ArrowUp:[0,-1],ArrowDown:[0,1],ArrowLeft:[-1,0],ArrowRight:[1,0]}[event.key];
      if (!dir && event.key !== "Home") return;
      event.preventDefault();
      event.stopPropagation();
      if (dir) {
        const r = dock.getBoundingClientRect();
        move(r.left+dir[0]*20,r.top+dir[1]*20);
      } else {position = null;layout();}
      announceMove();
    });
  }
  function close(focus=false) {
    if (!panel || panel.hidden) return;
    if (panel.hidePopover && panel.matches(":popover-open")) panel.hidePopover();
    panel.hidden = true;
    button.setAttribute("aria-expanded","false");
    if (focus && !dock.hidden) button.focus({preventScroll:true});
  }

  function mount() {
    dock = element("aside","utilityDock");
    dock.className = "utility-dock";
    dock.hidden = true;
    // Navigation inside the dock must not page through the underlying images.
    dock.addEventListener("keydown",event=>event.stopPropagation());
    button = element("button","utilityButton");
    button.setAttribute("aria-expanded","false");
    button.setAttribute("aria-controls","utilityPanel");
    button.setAttribute("aria-keyshortcuts","ArrowUp ArrowDown ArrowLeft ArrowRight Home");
    const bell = document.createElementNS("http://www.w3.org/2000/svg","svg");
    bell.setAttribute("viewBox","0 0 24 24");
    bell.setAttribute("aria-hidden","true");
    const path = document.createElementNS(bell.namespaceURI,"path");
    path.setAttribute("d","M6 9a6 6 0 0 1 12 0c0 5 2 5 2 8H4c0-3 2-3 2-8ZM10 20q2 2 4 0");
    bell.append(path);
    face = element("span","utilityValue");
    badge = element("span","utilityBadge");
    shortcut = element("button","utilityCompare","查看比較");
    shortcut.hidden = true;
    shortcut.setAttribute("aria-haspopup","dialog");
    shortcut.addEventListener("click",event=>window.FileCompare.open(event));
    count = element("span","utilityCompareCount");
    for (const node of [face,badge,count]) node.setAttribute("aria-hidden","true");
    button.append(bell,face,badge);
    shortcut.append(count);
    bindButton();
    live = element("span","utilityStatus");
    live.setAttribute("role","status");
    panel = element("section","utilityPanel");
    panel.hidden = true;
    panel.tabIndex = -1;
    panel.setAttribute("aria-labelledby","utilityTitle");
    if (panel.showPopover) panel.setAttribute("popover","manual");
    const head = element("div","utilityHead");
    const dismiss = element("button","utilityClose","×");
    dismiss.setAttribute("aria-label","收合進度與通知");
    dismiss.addEventListener("click",()=>close(true));
    const place = element("select","utilityPosition");
    place.setAttribute("aria-label","移動圖示");
    for (const title of ["移動圖示","右下角","左下角","右上角","左上角"]) place.append(element("option","",title));
    place.firstElementChild.disabled = true;
    place.selectedIndex = 0;
    place.addEventListener("change",()=>{
      const index = place.selectedIndex;
      position = index<=1 ? null : {x:index%2,y:index<=2?1:0};
      place.selectedIndex = 0;
      close(true);
      layout();
      announceMove();
    });
    const hide = element("button","utilityHide","暫藏 15 秒");
    hide.addEventListener("click",()=>{
      close();
      snooze = setTimeout(()=>{snooze=null;sync();},15000);
      sync();
    });
    head.append(element("strong","utilityTitle","進度與通知"),hide,place,dismiss);
    content = element("div","utilityContent");
    const noticeHead = element("div","utilityNoticeHead");
    clear = element("button","utilityClear","清除通知");
    clear.addEventListener("click",()=>{
      resetNotices();
      sync();
      if (!dock.hidden) button.focus({preventScroll:true});
    });
    noticeHead.append(element("strong","","最近通知"),clear);
    notices = element("ul","utilityNotices");
    noticeHead.hidden = notices.hidden = true;
    content.append(noticeHead,notices);
    panel.append(head,content);
    dock.append(button,shortcut,live,panel);
  }

  function summary() {
    const active = [...meters.values()].filter(r=>r.active);
    const row = active.length===1 ? active[0] : null;
    const value = row?.total>0 ? clamp(Math.floor(row.done*100/row.total),0,100) : null;
    const compare = slots.get("comparison")?.node;
    const files = compare && !compare.hidden && !compare.classList.contains("utility-dock-slot-hidden") ?
      Number(compare.dataset.count||0) : 0;
    const key = JSON.stringify([active.map(r=>r.label),value,files,unread,issues]);
    if (key===iconState) return;
    iconState = key;
    const details = ["進度與通知",...active.map(r=>r.label)];
    if (value!==null) details.push(value+"%");
    if (files) details.push("比較檔案 "+files+" 份");
    if (unread) details.push(unread+" 則未讀通知");
    const title = details.join("，")+"。拖曳或按方向鍵移動，Home 回右下角";
    if (button.title!==title) {
      button.title = title;
      button.setAttribute("aria-label",title);
    }
    button.dataset.state = !active.length?"idle":value===null?"working":"progress";
    button.style.setProperty("--progress",(value??0)+"%");
    face.textContent = value!==null ? value+"%" : "";
    face.hidden = !face.textContent;
    badge.hidden = !unread;
    badge.dataset.issue = String(issues);
    badge.textContent = issues ? "!" : unread>9 ? "9+" : String(unread);
    shortcut.hidden = !files;
    shortcut.setAttribute("aria-label","查看比較，已選 "+files+" 份檔案");
    count.textContent = String(files);
  }
  function resetNotices() {
    unread = 0;
    issues = false;
    notices.replaceChildren();
    notices.hidden = clear.parentElement.hidden = true;
    live.textContent = "";
  }
  function notify(text,{issue=false,source="shell"}={}) {
    if (embedded || !owner || !text) return;
    if (!dock) mount();
    const label = String(text).trim();
    if (!label) return;
    const now = Date.now();
    const last = notices.firstElementChild;
    if (last && last.dataset.source===source && last.dataset.issue===String(issue) && last.lastElementChild.textContent===label &&
        now-Number(last.dataset.at)<5000) return;
    const item = element("li"), time = element("time");
    time.textContent = new Date(now).toLocaleTimeString("zh-TW",{hour:"2-digit",minute:"2-digit",hour12:false});
    item.dataset.at = String(now);
    item.dataset.source = source;
    item.dataset.issue = String(issue);
    item.append(time,element("span","",label));
    notices.prepend(item);
    if (notices.children.length>20) notices.lastElementChild.remove();
    notices.hidden = clear.parentElement.hidden = false;
    if (panel.hidden) {unread = Math.min(20,unread+1);issues ||= issue;}
    sync();
    live.textContent = label;
  }

  function sync() {
    if (embedded || !document.body) return;
    if (!dock) mount();
    const target = host();
    const changed = dock.parentElement !== target;
    if (changed) {
      close();
      drag = null;
      dock.classList.remove("dragging");
      if (target.moveBefore && dock.isConnected && target.ownerDocument===dock.ownerDocument) target.moveBefore(dock,null);
      else target.append(dock);
    }
    let visible = !notices.hidden;
    for (const [name,{node,order}] of slots) {
      const skip = name==="comparison" && target.id==="fileCompareDialog";
      node.classList.toggle("utility-dock-slot-hidden",skip);
      if (!skip && !node.hidden) visible = true;
      node.style.order = String(order);
      if (node.parentElement!==content) content.append(node);
    }
    const wasHidden = dock.hidden;
    dock.hidden = !!snooze || !visible || target.dataset.utilityDock==="hide" || target.dataset.view==="diagnostics" ||
      target.id==="confirmDialog" || target.id==="sheetManagementFinalizeDialog";
    const shortcutHidden = shortcut.hidden;
    summary();
    if (dock.hidden) {close();return;}
    if (changed || wasHidden || shortcutHidden!==shortcut.hidden) layout();
  }
  function context(key) {
    if (key !== owner) {
      owner = key || "";
      clearTimeout(snooze);
      snooze = null;
      meters.clear();
      close();
      if (dock) resetNotices();
    }
    sync();
  }
  function attach(name,node,order=0) {if (!embedded) {slots.set(name,{node,order});sync();}}
  function update(name,row) {if (!embedded) {meters.set(name,row);sync();}}
  if (!embedded) {
    document.addEventListener("DOMContentLoaded",sync);
    document.addEventListener("load",event=>{
      if (["cataractFrame","moduleFrame"].includes(event.target.id)) sync();
    },true);
    window.addEventListener("filecomparechange",sync);
    window.addEventListener("scroll",()=>{if (dock && dock.ownerDocument!==document) scheduleLayout();},{passive:true});
  }
  return {attach,context,sync,update,notify,close};
})();
