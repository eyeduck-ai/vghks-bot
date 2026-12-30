"use strict";
window.EyeOptions = (() => {
  const exams = {
    oct:"OCT", visual_field:"視野", fundus:"眼底攝影", fag:"螢光眼底血管攝影（FAG）",
    cornea:"角膜檢查", other:"其他眼科檢查（DBR、視功能等）"
  };
  const formats = {text:["醫囑與","文字報告"], files:["影像與"," PDF"]};
  function add(container, tag, className="") {
    const node = document.createElement(tag);
    if (className) node.className = className;
    container.append(node);
    return node;
  }

  function mount(panel, {prefix="eye", onChange=()=>{}}={}) {
    const fields = {}, groups = new Map();
    function checkbox(container, key, title) {
      const label = add(container, "label"), input = add(label, "input");
      input.type = "checkbox";
      input.id = prefix + key.split("_").map(word=>word[0].toUpperCase()+word.slice(1)).join("");
      label.htmlFor = input.id;
      if (title) {
        const text = add(label, "span");
        text.id = input.id + "Label";
        const note = title.indexOf("（");
        if (Array.isArray(title)) {
          text.append(title[0],document.createElement("wbr"),title[1]);
        } else if (note > 0) {
          text.append(title.slice(0,note));
          add(text,"span","eye-scope-note").textContent = title.slice(note);
        } else text.textContent = title;
      }
      return input;
    }
    function option(container, key, title) {
      const input = checkbox(container,key,title);
      input.dataset.option = key;
      fields[key] = input;
      return input;
    }
    function group(container, key, title, keys) {
      const box = add(container,"fieldset","eye-scope-group");
      groups.set(checkbox(add(box,"legend"),"group_"+key,title),keys);
      return box;
    }
    function section(key, title, choices) {
      const box = group(general,key,title,Object.keys(choices));
      const children = add(box,"div","eye-scope-items");
      for (const [name,label] of Object.entries(choices)) option(children,name,label);
      return children;
    }

    const head = add(panel,"div","eye-scope-head");
    const all = checkbox(head,"select_all","全選");
    const summary = add(head,"span");
    summary.setAttribute("role","status");
    const grid = add(panel,"div","eye-scope-grid");
    const general = add(grid,"div","eye-scope-general");
    section("patient","病人與門診",{profile:"病人基本資料", soap:"眼科門診 SOAP", scans:"眼科掃描病歷"});
    section("numeric","檢查數值",{numeric:"單次門診數值", numeric_history:"歷年數值（全科）"});
    const surgery = section("surgery","手術紀錄",{surgeries:"眼科手術紀錄", surgery_files:"手術紀錄 PDF"});
    // Opt in separately. Neither the surgery group nor Select All broadens the specialty scope.
    const extra = option(surgery,"all_surgeries","另含其他科別手術");
    extra.parentElement.className = "eye-scope-extra";
    option(general,"approvals","IVI 事審");

    const orderKeys = [], columns = {};
    const orders = group(grid,"orders","眼科醫囑與報告",orderKeys);
    const table = add(orders,"table","eye-scope-table");
    table.setAttribute("aria-label","眼科醫囑與報告");
    const heading = add(add(table,"thead"),"tr");
    const category = add(heading,"th");
    category.scope = "col";
    category.textContent = "檢查類型";
    for (const [format,title] of Object.entries(formats)) {
      const th = add(heading,"th");
      th.scope = "col";
      const column = checkbox(th,"column_"+format,title);
      columns[format] = column;
      groups.set(column,[]);
    }
    const body = add(table,"tbody");
    for (const [exam,title] of Object.entries(exams)) {
      const row = add(body,"tr"), th = add(row,"th");
      th.scope = "row";
      const toggle = checkbox(th,"row_"+exam,title);
      const keys = [];
      groups.set(toggle,keys);
      for (const [format,column] of Object.entries(columns)) {
        const key = "order_"+exam+"_"+format;
        const cell = option(add(row,"td"),key);
        cell.setAttribute("aria-labelledby",toggle.id+"Label "+column.id+"Label");
        keys.push(key);
        groups.get(column).push(key);
        orderKeys.push(key);
      }
    }
    groups.set(all,Object.keys(fields).filter(key=>key!=="all_surgeries"));

    function read() {
      return Object.fromEntries(Object.entries(fields).map(([key,input])=>[key,!input.disabled && input.checked]));
    }
    function update() {
      if (!fields.surgeries.checked) fields.surgery_files.checked = extra.checked = false;
      for (const [toggle,keys] of groups) {
        const available = keys.filter(key=>!fields[key].disabled);
        const count = available.filter(key=>fields[key].checked).length;
        toggle.disabled = !available.length;
        toggle.checked = count > 0 && count === available.length;
        toggle.indeterminate = count > 0 && !toggle.checked;
        if (toggle === all) {
          summary.textContent = count ? "已選 "+count+" / "+available.length+" 項"+
            (extra.checked ? "，另含其他科別手術" : "") : "請至少選擇一項";
        }
      }
    }
    function reset(scope, restrict=false) {
      for (const [key,input] of Object.entries(fields)) {
        const surgeryChild = input === extra || input === fields.surgery_files;
        const checked = scope ? scope[key] === true && (!surgeryChild || scope.surgeries === true) : !restrict && input !== extra;
        input.checked = checked;
        input.disabled = input.parentElement.hidden = restrict && !checked;
      }
      update();
      // In a ZIP subset keep row and column alignment, but omit unavailable controls.
      for (const box of grid.querySelectorAll("fieldset")) box.hidden = box.querySelector("legend input").disabled;
      general.hidden = Array.from(general.querySelectorAll("[data-option]")).every(input=>input.disabled);
      for (const row of body.rows) row.hidden = row.querySelector("th input").disabled;
      for (const column of Object.values(columns)) {
        column.closest("th").hidden = column.disabled;
        for (const key of groups.get(column)) fields[key].closest("td").hidden = column.disabled;
      }
    }
    panel.addEventListener("change", ({target})=>{
      if (target.disabled) return;
      for (const key of groups.get(target) || []) {
        if (!fields[key].disabled) fields[key].checked = target.checked;
      }
      if (target.checked && (target === fields.surgery_files || target === extra)) fields.surgeries.checked = true;
      update();
      onChange(read());
    });
    reset();
    return {read,reset,valid:()=>Object.values(read()).some(Boolean)};
  }
  return {mount,exams};
})();
