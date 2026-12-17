"use strict";

// Both plots keep their native horizontal scroller. Store the viewport in UTC days,
// so a resize, a new measurement or a change of units doesn't move it in time.
window.ClinicalTimeWindow = (() => {
  const ms = 86400000;
  const iso = t => new Date(t * ms).toISOString().slice(0,10);
  const clamp = (n,lo,hi) => Math.min(hi,Math.max(lo,n));
  function recent(end,months) {
    const date = new Date(end * ms), day = date.getUTCDate();
    // Clamp the day to the target month's last day (e.g. August 31 to February 29).
    date.setUTCMonth(date.getUTCMonth() - months + 1, 0);
    date.setUTCDate(Math.min(day,date.getUTCDate()));
    return date.getTime() / ms;
  }
  function box(cls,...children) {
    const node = document.createElement("div");
    node.className = cls;
    node.append(...children);
    return node;
  }
  function button(text,title,action) {
    const node = document.createElement("button");
    node.type = "button";
    node.textContent = text;
    node.title = title;
    node.setAttribute("aria-label",title);
    node.onclick = action;
    return node;
  }
  function slider(cls,label) {
    const node = box("ctw-slider ctw-" + cls);
    node.setAttribute("role","slider");
    node.setAttribute("aria-label",label);
    node.tabIndex = 0;
    return node;
  }
  // The main tools and their portable reports use the same controls and the
  // same order. Leave all clinical data and formatting in the source chart.
  function layout({prefix,viewport,stage,metrics,onMetric,onScale,onPick,onDay,
                   keys=[],filters=[],dateLabel=String,dayLabel=dateLabel}) {
    const pair = name => prefix+"-"+name+" ctw-"+name;
    const measures = box(pair("measures"));
    for (const name of Object.keys(metrics)) {
      const field = document.createElement("label"), input = document.createElement("input");
      input.type = "checkbox";
      input.checked = metrics[name];
      input.onchange = () => {
        metrics[name] = input.checked;
        onMetric();
      };
      field.append(input,name);
      measures.append(field);
    }
    const decimal = button("Snellen","Snellen",()=>onScale(false));
    const log = button("logMAR","logMAR",()=>onScale(true));
    decimal.title = "Snellen（小數視力）";
    log.title = "logMAR 視力，正值向下";
    const units = box(pair("units"),decimal,log);
    units.setAttribute("role","group");
    units.setAttribute("aria-label","VA 刻度");
    const caption = box(pair("caption"));
    const toolbar = box(pair("toolbar"),measures,units,caption,viewport.controls);
    const legend = box(pair("legend"),box("ctw-od","● OD 右眼"),box("ctw-os","■ OS 左眼"),...keys);
    const chart = box(pair("chart"),...filters,legend,stage,viewport.rail);
    const picker = document.createElement("select");
    picker.setAttribute("aria-label","趨勢圖日期");
    picker.onchange = ()=>onPick(picker.selectedIndex);
    const step = n => {
      const next = picker.selectedIndex+n;
      if (next>=0 && next<picker.length) onPick(next);
    };
    const prev = button("‹","上一個日期",()=>step(-1));
    const next = button("›","下一個日期",()=>step(1));
    const nav = box("ctw-navigation "+(prefix==="tr" ? "tr-navigation" : "gt-nav"),prev,picker,next);
    const jump = button("查看當日時間軸","查看當日時間軸",onDay);
    jump.className = "ctw-jump";
    const detail = box(pair("detail"));
    const aside = box(pair("aside"),nav);
    if (onDay) aside.append(jump);
    aside.append(detail);
    const content = box(pair("content"),chart,aside);
    function dates(rows,first=rows[0]?.date,last=rows.at(-1)?.date) {
      const total = rows.length;
      // Reports can pair the calendar date with the study week. Keep the
      // original option values and the shorter labels for the plot and rail.
      picker.replaceChildren(...rows.map(day=>new Option(dayLabel(day.date),day.date)));
      content.classList.toggle("ctw-dual-dates",!!total && dayLabel!==dateLabel &&
        picker.options[0].text!==dateLabel(rows[0].date));
      // Keep the toolbar visible so an empty filtered report can switch eyes.
      content.hidden = viewport.controls.hidden = !total;
      caption.replaceChildren();
      if (!total) return;
      if (first!==last) caption.append(box("ctw-limits",dateLabel(first)+" – "+dateLabel(last)+" · "),total+" 個日期");
      else caption.textContent = dateLabel(first);
    }
    let previous;
    function select(index,hasDay=true) {
      picker.selectedIndex = index;
      if (previous!==picker.value) detail.scrollTop = 0;
      previous = picker.value;
      prev.disabled = !index;
      next.disabled = index===picker.length-1;
      jump.hidden = !hasDay;
      viewport.mark();
    }
    function scale(logarithmic) {
      units.hidden = !metrics.VA;
      decimal.setAttribute("aria-pressed",String(!logarithmic));
      log.setAttribute("aria-pressed",String(logarithmic));
    }
    function navigate(e) {
      if (e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey || e.target.closest("input,select,textarea,.ctw-slider")
          || !["ArrowLeft","ArrowRight"].includes(e.key)) return;
      e.preventDefault();
      step(e.key==="ArrowLeft" ? -1 : 1);
    }
    return {toolbar,content,detail,dates,select,scale,navigate};
  }
  function mount({root,scroll,padding,draw,selected,state = {},format = iso}) {
    const minus = button("−","縮小時間軸",()=>zoom(2));
    const plus = button("＋","放大時間軸",()=>zoom(.5));
    const periods = new Map([6,12,18].map(months=>[
      months,button(months+" 個月","顯示最近 "+months+" 個月",()=>preset(months))
    ]));
    const fit = button("全期","顯示完整期間",()=>preset("all"));
    const controls = box("ctw-controls",minus,...periods.values(),fit,plus);
    controls.setAttribute("role","group");
    controls.setAttribute("aria-label","趨勢圖顯示區間");
    const start = slider("start","調整顯示起日"), end = slider("end","調整顯示迄日");
    const pan = slider("pan","平移顯示區間");
    const grip = box("ctw-grip",start,pan,end);
    const ticks = box("ctw-ticks");
    const marker = box("ctw-selected");
    marker.setAttribute("aria-hidden","true");
    const track = box("ctw-track",ticks,grip,marker);
    const oldest = box("ctw-limit"), newest = box("ctw-limit"), range = box("ctw-range");
    const rail = box("ctw-rail",track,box("ctw-labels",oldest,range,newest));
    rail.style.setProperty("--ctw-padding",padding+"px");
    const help = "拖曳選取框平移，拖曳兩端調整日期。Ctrl + 滾輪或 ＋／− 縮放，0 顯示全期。";
    rail.title = help;
    scroll.setAttribute("aria-description",help);
    scroll.tabIndex = 0;
    scroll.setAttribute("aria-label","趨勢圖繪圖區");
    scroll.classList.add("ctw-scroll");
    let lo, hi, span, min, from, to, drag, frame, aligned;
    const viewport = () => Math.max(1,scroll.clientWidth-2*padding);
    const initial = state.initialDay === "first" ? "all" : 18;
    function presetStart(mode) {
      return mode === "all" ? lo : Math.max(lo,recent(hi,periods.has(mode) ? mode : 18));
    }
    function mark() {
      if (!span) return;
      const t = selected();
      marker.style.left = 100*(t-lo)/span+"%";
      marker.classList.toggle("ctw-outside",t<from || t>to);
    }
    function set(first,last,points) {
      lo = first;
      hi = last;
      span = hi - lo;
      min = Math.ceil(span/128);
      const mode = state.windowMode || initial;
      if (mode === "manual" && state.to >= lo && state.from <= hi) {
        const size = clamp(state.to-state.from,min,span);
        from = clamp(state.from,lo,hi-size);
        to = from + size;
      } else {
        from = presetStart(mode);
        to = hi;
      }
      oldest.textContent = format(lo);
      newest.textContent = format(hi);
      ticks.replaceChildren(...points.map(t => {
        const tick = box("ctw-tick");
        tick.style.left = (span ? 100*(t-lo)/span : 50) + "%";
        return tick;
      }));
      update();
    }
    function update() {
      const full = to-from === span;
      minus.disabled = fit.disabled = full;
      plus.disabled = to-from <= min;
      for (const [months,control] of periods) {
        control.disabled = span === 0;
        control.setAttribute("aria-pressed",String(!full && to === hi && from === recent(hi,months)));
      }
      fit.setAttribute("aria-pressed",String(full));
      rail.hidden = span === 0;
      if (!span) return;
      rail.classList.toggle("ctw-full",full);
      grip.style.left = 100*(from-lo)/span + "%";
      grip.style.right = 100*(hi-to)/span + "%";
      range.textContent = format(from) + "　–　" + format(to);
      for (const [node,lower,upper,value,text] of [
        [pan,lo,hi-(to-from),from,range.textContent],
        [start,lo,to-min,from,format(from)], [end,from+min,hi,to,format(to)]
      ]) {
        node.setAttribute("aria-valuemin",lower);
        node.setAttribute("aria-valuemax",upper);
        node.setAttribute("aria-valuenow",value);
        node.setAttribute("aria-valuetext",text);
        node.setAttribute("aria-disabled",String(upper === lower));
      }
    }
    // The chart's left/right gutters leave room for the first and last labels.
    function width() {
      return !span ? scroll.clientWidth :
        2*padding + viewport()*span/(to-from);
    }
    function align() {
      scroll.scrollLeft = to > from ? (from-lo)*viewport()/(to-from) : 0;
      // Native scroll positions are rounded to device pixels. A single pixel
      // can represent several days, so ignore the resulting scroll event.
      aligned = scroll.scrollLeft;
    }
    function save(mode) {
      state.windowMode = mode;
      state.from = from;
      state.to = to;
      update();
      mark();
    }
    function change(left,size,mode = "manual") {
      size = clamp(Math.round(size),min,span);
      const resize = size !== to-from;
      const next = clamp(Math.round(left),lo,hi-size);
      if (!resize && next === from && mode === "manual") return;
      from = next;
      to = from + size;
      save(mode);
      if (resize) {
        const restore = scroll.contains(document.activeElement);
        draw();
        if (restore) scroll.focus({preventScroll:true});
      } else align();
    }
    function preset(mode) {
      const left = presetStart(mode);
      change(left,hi-left,mode);
    }
    function zoom(factor,anchor = selected()) {
      if (!span) return;
      const target = Math.round((to-from)*factor);
      const size = clamp(factor > 1 ? Math.max(to-from+1,target) : Math.min(to-from-1,target),min,span);
      if (size === to-from) return;
      if (anchor < from || anchor > to) anchor = (from+to)/2;
      change(anchor - size*(anchor-from)/(to-from),size);
    }
    function reveal(t) {
      if (t < from || t > to) change(t - (to-from)/2,to-from);
    }
    function scrolled() {
      if (!span || drag || !scroll.clientWidth || scroll.scrollLeft === aligned) return;
      aligned = null;
      const size = to-from;
      const left = scroll.scrollLeft+scroll.clientWidth >= scroll.scrollWidth-1 ? hi-size :
        clamp(lo + Math.round(scroll.scrollLeft*size/viewport()),lo,hi-size);
      if (left !== from) {
        from = left;
        to = left + size;
        save("manual");
      }
    }
    function wheel(e) {
      if (!span || !e.ctrlKey || !e.deltaY || !(scroll.contains(e.target) || rail.contains(e.target))) return;
      e.preventDefault();
      const fraction = clamp((e.clientX-scroll.getBoundingClientRect().left-padding)/viewport(),0,1);
      zoom(e.deltaY > 0 ? 1.25 : .8,from + fraction*(to-from));
    }
    function key(e) {
      if (!span || !scroll.clientWidth || e.defaultPrevented || e.altKey || e.ctrlKey || e.metaKey ||
          e.target.closest("input,select,textarea")) return;
      if (e.key === "+" || e.key === "=") zoom(.5);
      else if (e.key === "-") zoom(2);
      else if (e.key === "0") preset("all");
      else if (track.contains(e.target) && ["Home","End","ArrowLeft","ArrowRight"].includes(e.key)) {
        const {target} = e;
        const step = e.shiftKey ? 7 : 1;
        const delta = e.key === "Home" ? -span : e.key === "End" ? span : e.key === "ArrowLeft" ? -step : step;
        if (target === start) {
          const left = clamp(from+delta,lo,to-min);
          change(left,to-left);
        } else if (target === end) change(from,clamp(to+delta,from+min,hi)-from);
        else change(from+delta,to-from);
      } else return;
      e.preventDefault();
    }
    function move() {
      const {target,x,last,left,right,width} = drag;
      const delta = Math.round((last-x)*span/width);
      if (target === start) {
        const value = clamp(left+delta,lo,right-min);
        change(value,right-value);
      } else if (target === end) change(left,clamp(right+delta,left+min,hi)-left);
      else change(left+delta,right-left);
    }
    track.onpointerdown = e => {
      if (!span || drag || e.button !== 0) return;
      const rect = track.getBoundingClientRect();
      const target = e.target.closest(".ctw-slider");
      if (!target) change(lo+(e.clientX-rect.left)*span/rect.width-(to-from)/2,to-from);
      (target || pan).focus({preventScroll:true});
      drag = {target,id:e.pointerId,x:e.clientX,last:e.clientX,left:from,right:to,width:rect.width};
      track.setPointerCapture(e.pointerId);
      e.preventDefault();
    };
    track.onpointermove = e => {
      if (drag?.id !== e.pointerId) return;
      drag.last = e.clientX;
      if (!frame) frame = requestAnimationFrame(()=>{frame = 0; move();});
    };
    track.onlostpointercapture = e => {
      if (drag?.id !== e.pointerId) return;
      cancelAnimationFrame(frame);
      if (frame) move();
      frame = 0;
      drag = null;
    };
    scroll.addEventListener("scroll",scrolled);
    root.addEventListener("wheel",wheel,{passive:false});
    root.addEventListener("keydown",key);
    return {controls,rail,set,width,align,reveal,mark,destroy() {
      cancelAnimationFrame(frame);
      scroll.removeEventListener("scroll",scrolled);
      root.removeEventListener("wheel",wheel);
      root.removeEventListener("keydown",key);
    }};
  }
  return {mount,layout,iso};
})();
