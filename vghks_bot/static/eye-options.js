"use strict";
window.EyeOptions = (() => {
  const categories = {
    profile:"病人基本資料", soap:"眼科門診 SOAP", numeric:"單次門診數值", numeric_history:"歷年數值（全科）",
    orders:"眼科醫囑與文字報告", order_files:"其他醫囑附件與影像", oct:"OCT 影像與 PDF",
    scans:"白內障眼科掃描病歷", approvals:"IVI 事審資料", surgeries:"眼科手術紀錄", surgery_files:"手術紀錄 PDF"
  };
  const parents = {order_files:"orders", surgery_files:"surgeries", all_surgeries:"surgeries"};
  function mount(panel, {prefix="eye", onChange=()=>{}}={}) {
    const fields = {};
    function checkbox(parent, key, title) {
      const label = document.createElement("label"), input = document.createElement("input");
      input.type = "checkbox";
      input.id = prefix + key.split("_").map(word=>word[0].toUpperCase()+word.slice(1)).join("");
      input.dataset.option = key;
      label.append(input,title); parent.append(label);
      return input;
    }
    const head = document.createElement("div"), grid = document.createElement("div"), summary = document.createElement("span");
    head.className = "eye-scope-head"; grid.className = "eye-scope-grid";
    const all = checkbox(head,"select_all","全選");
    summary.setAttribute("role","status"); head.append(summary);
    panel.append(head,grid);
    for (const [key,title] of Object.entries(categories)) fields[key] = checkbox(grid,key,title);
    const extra = checkbox(panel,"all_surgeries","另含其他科別手術");
    fields.all_surgeries = extra;
    function read() {
      return Object.fromEntries(Object.entries(fields).map(([key,input])=>[key,input.checked]));
    }
    function update() {
      const available = Object.keys(categories).filter(key=>!fields[key].parentElement.hidden);
      const count = available.filter(key=>fields[key].checked).length;
      all.checked = count === available.length;
      all.indeterminate = count > 0 && !all.checked;
      summary.textContent = count ? "已選 "+count+" / "+available.length+" 項" : "請至少選擇一項";
    }
    function reset(scope, restrict=false) {
      for (const [key,input] of Object.entries(fields)) {
        input.checked = scope ? !!scope[key] : key !== "all_surgeries";
        input.parentElement.hidden = restrict && !input.checked;
        input.disabled = input.parentElement.hidden;
      }
      update();
    }
    panel.addEventListener("change", event=>{
      const target = event.target, key = target.dataset.option;
      if (target === all) {
        for (const [name,input] of Object.entries(fields)) {
          if (name !== "all_surgeries" && !input.disabled) input.checked = all.checked;
        }
      }
      if (target.checked && parents[key]) fields[parents[key]].checked = true;
      for (const [child,parent] of Object.entries(parents)) if (!fields[parent].checked) fields[child].checked=false;
      update(); onChange(read());
    });
    reset();
    return {read,reset,valid:()=>Object.values(read()).some(Boolean)};
  }
  return {mount};
})();
