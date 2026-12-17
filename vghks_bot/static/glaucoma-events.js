"use strict";

// Source data stays in the course. A form may only write the current patient's
// manual version, never an order, an operative record or a SOAP prescription.
window.GlaucomaEvents = (() => {
  const {mechanisms} = GlaucomaTrend;
  const origins = {order:"醫囑",surgery:"手術紀錄",manual:"手動"};
  const origin = item => origins[item.source] || "待核對";
  const title = item => item.drug ? GlaucomaTrend.rxLabel(item) :
    [item.label,item.eye].filter(Boolean).join(" · ");
  function node(tag,cls,text) {
    const result = document.createElement(tag);
    result.className = cls;
    result.textContent = text;
    return result;
  }
  function manual(course) {
    return [...course.medications,...course.dates.flatMap(day=>day.events || [])]
      .filter(item=>item.manual).sort((a,b)=>b.date.localeCompare(a.date));
  }
  function list(body,course,open) {
    for (const item of manual(course)) {
      const button = node("button","g-record","");
      button.type = "button";
      button.append(node("span","rt-sub",item.date),node("strong","",title(item)),node("span","","›"));
      button.onclick = ()=>open(item);
      body.append(button);
    }
  }
  function details(body,item) {
    body.append(node("strong","",title(item)),node("span","rt-sub",item.date+" · "+origin(item)));
    if (item.drug) body.append(node("div","",GlaucomaTrend.rxTitle(item,String,false)));
    if (item.detail) body.append(node("pre","",item.detail));
  }
  function editor(body,{item,course,today,temporary,drafts,submit,close}) {
    const key = item?.id || "new", draft = drafts.get(key);
    const version = draft?.version ?? course.manual_version;
    const initial = draft?.data || item || {};
    const form = document.getElementById("g-editor").content.firstElementChild.cloneNode(true);
    const $ = selector=>form.querySelector(selector);
    const fields = form.elements;
    function options(select,defaultLabel) {
      if (defaultLabel) select.add(new Option(defaultLabel,""));
      for (const [value,name] of mechanisms) {
        if (select===fields.second && value==="hyperosmotic") continue;
        select.add(new Option(name,value));
      }
    }
    options(fields.first);
    options(fields.second,"無");
    const catalog = new Map();
    for (const product of course.manual_drugs) {
      catalog.set(product.drug.toLowerCase(),product);
      if (product.hospital_name) catalog.set(product.hospital_name.toLowerCase(),product);
      $("#g-products").append(new Option(product.hospital_name || product.drug,product.drug));
    }
    const editing = !!item;
    fields.type.value = initial.type || (initial.kind ? "surgery" : "medication");
    for (const input of form.querySelectorAll("input[name=type]")) input.disabled = editing;
    fields.date.value = initial.date || today;
    fields.end.value = initial.end || "";
    fields.kind.value = initial.kind || "iridotomy";
    fields.label.value = initial.kind==="other" ? initial.label : "";
    fields.drug.value = initial.drug || "";
    fields.frequency.value = initial.frequency || "";
    fields.eye.value = initial.eye || "";
    fields.detail.value = initial.detail || "";
    fields.oral.checked = !!initial.oral;
    fields.first.value = initial.mechanisms?.[0] || "other";
    fields.second.value = initial.mechanisms?.[1] || "";
    $("[data-delete]").hidden = !editing;
    $(".g-event-hint").textContent = temporary ?
      "單機補登僅保留到結束程式，原始 ZIP 不變。" : "手動紀錄儲存在本機此帳號，原始病歷不變。";
    const medication = ()=>fields.type.value==="medication";
    const known = ()=>catalog.get(fields.drug.value.trim().toLowerCase());
    let customOral = fields.oral.checked && !known(), previousEye = fields.eye.value;
    function refresh() {
      const med = medication(), product = known(), other = !med && fields.kind.value==="other";
      for (const section of form.querySelectorAll("[data-med]")) section.hidden = !med;
      $("[data-op]").hidden = med;
      $("[data-other]").hidden = !other;
      $(".g-date-label").textContent = med ? "開始日期" : "事件日期";
      fields.drug.required = med;
      fields.label.required = other;
      fields.end.disabled = !med;
      fields.end.min = fields.date.value;
      fields.oral.checked = product ? !!product.oral : customOral;
      fields.oral.disabled = !!product;
      const hyperosmotic = (product?.mechanisms[0] || fields.first.value)==="hyperosmotic";
      if (!product && hyperosmotic) fields.second.value = "";
      fields.second.disabled = hyperosmotic;
      const noEye = med && (fields.oral.checked || hyperosmotic);
      if (!fields.eye.disabled) previousEye = fields.eye.value;
      fields.eye.disabled = noEye;
      fields.eye.options[0].textContent = noEye ? "不適用" : "未指定";
      fields.eye.value = noEye ? "" : previousEye;
      $(".g-mechanisms").hidden = !!product;
      $(".g-known").textContent = product ?
        [product.mechanisms.map(k=>mechanisms.get(k)).join(" + "),product.hospital_name].filter(Boolean).join(" · ") : "";
    }
    function data() {
      const change = {type:fields.type.value,date:fields.date.value,eye:fields.eye.value,detail:fields.detail.value.trim()};
      if (editing) change.id = item.id;
      if (medication()) {
        const product = known();
        Object.assign(change,{end:fields.end.value,drug:product?.drug || fields.drug.value.trim(),
          oral:fields.oral.checked,frequency:fields.frequency.value.trim(),
          mechanisms:product?.mechanisms || [...new Set([fields.first.value,fields.second.value].filter(Boolean))]});
      } else {
        change.kind = fields.kind.value;
        if (change.kind==="other") change.label = fields.label.value.trim();
      }
      return change;
    }
    function dismiss() {drafts.delete(key); close();}
    function warn(message) {
      $(".g-editor-error").hidden = !message;
      $(".g-editor-error").textContent = message;
    }
    const controls = $("fieldset");
    async function send(change) {
      if (controls.disabled) return;
      controls.disabled = true;
      warn("");
      try {
        await submit(change,version);
        drafts.delete(key);
      } catch (error) {
        warn(error.message);
      } finally {
        controls.disabled = false;
      }
    }
    form.oninput = e=>{
      if (e.target===fields.oral) customOral = fields.oral.checked;
      refresh();
      drafts.set(key,{data:data(),version});
    };
    form.onsubmit = e=>{
      e.preventDefault();
      if (!$(".g-delete").hidden) return;
      const change = data();
      if ((medication() && !change.drug) || (change.kind==="other" && !change.label)) {
        warn("請填寫品名或手術名稱。");
        return;
      }
      send(change);
    };
    function confirmDelete(show) {
      $(".g-editor-actions").hidden = show;
      $(".g-delete").hidden = !show;
      $(show ? "[data-keep]" : "[data-delete]").focus();
    }
    $("[data-delete]").onclick = ()=>confirmDelete(true);
    $("[data-keep]").onclick = ()=>confirmDelete(false);
    $("[data-confirm]").onclick = ()=>send({type:"delete",id:item.id});
    $("[data-cancel]").onclick = dismiss;
    refresh();
    if (draft) warn("已還原未送出的內容，請核對後再儲存。");
    body.append(form);
    (medication() ? fields.drug : fields.kind).focus();
    return {locked:()=>controls.disabled,discard:()=>drafts.delete(key)};
  }
  return {origin,title,manual,list,details,editor};
})();
