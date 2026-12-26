"use strict";

// A report dialog and its inline card have independent page positions.
// The caller owns attachment URLs, filters, annotation state and export choices.
window.ClinicalImageViewer = (() => {
  function el(tag, cls = "", text) {
    const node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function box(cls, ...items) {
    const div = el("div", cls);
    div.append(...items);
    return div;
  }
  function action(text, run, cls, title) {
    const button = el("button", cls, text);
    button.type = "button";
    button.onclick = run;
    if (title) {
      button.title = title;
      button.setAttribute("aria-label", title);
    }
    return button;
  }

  // One scale per open report. Each image is fitted to its own natural dimensions.
  function imageZoom(viewport,img,view) {
    const group = box("rt-zoom");
    group.setAttribute("role","group");
    group.setAttribute("aria-label","附件縮放");
    viewport.tabIndex = 0;
    viewport.setAttribute("role","region");
    viewport.setAttribute("aria-label","醫囑圖片預覽，可捲動查看");
    const percent = ClinicalUI.zoomInput("rt-percent","附件縮放百分比",setScale);
    const less = action("−",()=>step(-1),"rt-zoom-step","縮小附件");
    const more = action("＋",()=>step(1),"rt-zoom-step","放大附件");
    group.append(box("rt-zoom-steps",less,percent,more));
    const fitButtons = box("rt-zoom-modes");
    for (const [key,mode] of [["best","比例"],["width","寬度"],["height","高度"]]) {
      const name = "最適"+mode;
      const button = action(mode,()=>fit(key),"",key==="best" ? "回到最適比例" : name);
      button.prepend(el("span","rt-fit-prefix","最適"));
      button.dataset.fit = key;
      fitButtons.append(button);
    }
    group.append(fitButtons);
    const controls = [less,percent,more,...fitButtons.children];
    for (const control of controls) control.disabled = true;
    function fit(key) {
      view.fit = key;
      viewport.scrollTop = viewport.scrollLeft = 0;
      apply();
    }
    function apply() {
      if (!img.isConnected || !img.naturalWidth || !img.naturalHeight ||
          !viewport.clientWidth || !viewport.clientHeight) return;
      const w = viewport.clientWidth/img.naturalWidth, h = viewport.clientHeight/img.naturalHeight;
      // The portable report's click-to-enlarge mode keeps small images at least as wide as the pane.
      if (view.fit==="original") view.scale = Math.max(1,w);
      else if (view.fit) view.scale = view.fit==="width" ? w : view.fit==="height" ? h : Math.min(1,w,h);
      viewport.classList.toggle("original",view.fit==="original");
      img.style.width = Math.floor(img.naturalWidth*view.scale*100)/100+"px";
      percent.showScale(view.scale);
      for (const control of controls) control.disabled = false;
      for (const button of fitButtons.children)
        button.setAttribute("aria-pressed",String(button.dataset.fit===view.fit));
    }
    function setScale(next,anchor) {
      // Retain the centre of the inspected area, even across the first scrollbar.
      const x = (viewport.scrollLeft+viewport.clientWidth/2)/viewport.scrollWidth;
      const y = (viewport.scrollTop+viewport.clientHeight/2)/viewport.scrollHeight;
      const min = Math.min(.01,viewport.clientWidth/img.naturalWidth/2,viewport.clientHeight/img.naturalHeight/2);
      view.fit = "";
      view.scale = Math.max(min,Math.min(4,next));
      apply();
      if (anchor) {
        // Centre the same image detail under the moving midpoint of a pinch.
        const rect = img.getBoundingClientRect();
        viewport.scrollLeft += rect.left+rect.width*anchor.u-anchor.x;
        viewport.scrollTop += rect.top+rect.height*anchor.v-anchor.y;
      } else {
        viewport.scrollLeft = x*viewport.scrollWidth-viewport.clientWidth/2;
        viewport.scrollTop = y*viewport.scrollHeight-viewport.clientHeight/2;
      }
      return view.scale;
    }
    function step(direction) {
      const n = view.scale;
      if (n<.25 || (n===.25 && direction<0)) return setScale(direction<0 ? n*.8 : Math.min(.25,n*1.25));
      setScale((direction>0 ? Math.floor(n*4+1e-9)+1 : Math.ceil(n*4-1e-9)-1)/4);
    }
    const observer = new ResizeObserver(apply);
    observer.observe(viewport);
    img.addEventListener("load",apply);
    function setImage(next) {
      img.removeEventListener("load",apply);
      img = next;
      img.addEventListener("load",apply);
      apply();
    }
    return {group,fit,setImage,setScale,destroy() {
      observer.disconnect();
      img.removeEventListener("load",apply);
    }};
  }

  // Embed just the zoom controls in a standalone report, without the workspace or attachment APIs.
  function zoomSource() {
    return ["const imageZoom=(()=>{",el,box,action,"const ClinicalUI={zoomInput:"+ClinicalUI.zoomInput+"};",
      imageZoom,"return imageZoom;})();"].join("\n");
  }

  // The dialog and the inline viewer share navigation, but not their current page.
  function pager(items,position,title,show,{dialog,describe,blocked}={}) {
    const count = items.length;
    if (!count) return;
    const nav = box("rt-pages");
    nav.setAttribute("role","group");
    nav.setAttribute("aria-label",title+"影像切換");
    const number = el("span","rt-num");
    number.setAttribute("aria-live","polite");
    // Replace the previous filter's keyboard handler, including a one-image view.
    if (count === 1) {
      if (dialog) dialog.onkeydown = null;
      number.textContent = "1 / 1";
      nav.append(number);
      return show(0,nav);
    }
    let index;
    const prev = action("上一張",()=>draw(index-1,prev),"rt-turn rt-prev",title+"上一張");
    const next = action("下一張",()=>draw(index+1,next),"rt-turn rt-next",title+"下一張");
    function draw(target,focus) {
      const page = (target+count)%count;
      // Do not clear a draft on an active dot or switch the attachment during a save.
      if (page === index || (index !== undefined && blocked?.())) return;
      index = page;
      const start = Math.max(0,Math.min(index-2,count-5));
      const dots = box("rt-dots");
      for (let i=start;i<Math.min(count,start+5);i++) {
        const text = title+"第 "+(i+1)+" 張"+(describe ? " "+describe(items[i]) : "");
        const dot = action("",()=>draw(i,true),"rt-dot",text);
        if (i === index) dot.setAttribute("aria-current","true");
        dots.append(dot);
      }
      number.textContent = (index+1)+" / "+count;
      nav.replaceChildren(prev,dots,next,number);
      show(index,nav);
      if (focus) (focus === true ? dots.children[index-start] : focus).focus({preventScroll:true});
    }
    (dialog || nav).onkeydown = event => {
      if (event.defaultPrevented || event.isComposing || event.altKey || event.ctrlKey || event.metaKey ||
          event.target.closest("select,textarea,input:not([type=checkbox]),[contenteditable=true]")) return;
      const target = {ArrowLeft:index-1,ArrowRight:index+1,Home:0,End:count-1}[event.key];
      if (!Number.isInteger(target)) return;
      event.preventDefault();
      draw(target,true);
    };
    draw(Math.min(position,count-1));
  }

  function create(dialog,{filters,describe,blocked,capture=false}={}) {
    const header = dialog.querySelector(".rt-dialog-head"), body = dialog.querySelector(".rt-body");
    const controls = box("rt-viewer-nav");
    if (filters) controls.append(filters);
    dialog.classList.add("rt-image-modal");
    if (capture) dialog.classList.add("clinical-capture");
    header.insertBefore(controls,header.lastElementChild);
    const view = {fit:"best",scale:1};
    let zoom, marker;
    function revealMark() {
      if (!marker || marker.hidden || !marker.isConnected) return;
      // A field can receive focus before the next PDF page finishes loading.
      // Pan only the report pane, keeping the editor and underlying chart still.
      const pane = marker.closest(".rt-original");
      const area = pane.getBoundingClientRect(), mark = marker.getBoundingClientRect();
      if (mark.left < area.left+6 || mark.right > area.left+pane.clientWidth-6)
        pane.scrollLeft += mark.left-area.left+(mark.width-pane.clientWidth)/2;
      if (mark.top < area.top+6 || mark.bottom > area.top+pane.clientHeight-6)
        pane.scrollTop += mark.top-area.top+(mark.height-pane.clientHeight)/2;
    }
    function highlight(region) {
      if (!marker) return;
      marker.hidden = !region;
      if (!region) return;
      const {x0,y0,x1,y1} = region;
      Object.assign(marker.style,{left:x0*100+"%",top:y0*100+"%",
        width:(x1-x0)*100+"%",height:(y1-y0)*100+"%"});
      revealMark();
    }
    function pages(items,position,title,show) {
      pager(items,position,title,(index,nav)=>{
        if (nav.parentElement !== controls) {
          controls.querySelector(".rt-pages")?.remove();
          controls.append(nav);
        }
        show(items[index],index);
      },{dialog,describe,blocked});
    }
    function preview(asset,edit,pick,...details) {
      zoom?.destroy();
      zoom = null;
      marker = null;
      const toolbar = box("rt-image-tools"), viewport = box("rt-original",asset);
      if (!capture) toolbar.append(edit);
      if (asset.tagName === "IMG") {
        if (capture) {
          marker = box("clinical-capture-mark");
          marker.hidden = true;
          marker.setAttribute("aria-hidden","true");
          viewport.replaceChildren(box("clinical-capture-page",asset,marker));
        }
        zoom = imageZoom(viewport,asset,view);
        if (capture) asset.addEventListener("load",revealMark);
        toolbar.append(zoom.group);
      }
      if (pick) toolbar.append(pick);
      if (capture) {
        const fields = box("clinical-capture-fields",edit,...details);
        fields.setAttribute("role","group");
        fields.setAttribute("aria-label","核對擷取資料");
        body.replaceChildren(toolbar,viewport,fields);
      } else body.replaceChildren(toolbar,viewport,...details);
      dialog.scrollTop = body.scrollTop = 0;
    }
    function dispose() {
      zoom?.destroy();
      marker = null;
      controls.remove();
      dialog.onkeydown = null;
      dialog.classList.remove("rt-image-modal","clinical-capture");
    }
    return {pages,preview,highlight,dispose};
  }
  return {create,pager,zoomSource};
})();
