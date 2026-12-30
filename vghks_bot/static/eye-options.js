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
    function section(container, key, title, choices) {
      const box = group(container,key,title,Object.keys(choices));
      const children = add(box,"div","eye-scope-items");
      for (const [name,label] of Object.entries(choices)) option(children,name,label);
      return children;
    }

    const head = add(panel,"div","eye-scope-head");
    const all = checkbox(head,"select_all","全選眼科預設項目");
    const summary = add(head,"span");
    summary.setAttribute("role","status");
    const grid = add(panel,"div","eye-scope-grid");
    const general = add(grid,"div","eye-scope-general");
    section(general,"patient","病人與門診",{profile:"病人基本資料", soap:"眼科門診 SOAP", scans:"眼科掃描病歷"});
    section(general,"numeric","檢查數值",{numeric:"眼科門診單次數值", numeric_history:"歷年數值（全科）"});
    const surgery = section(general,"surgery","手術紀錄",{surgeries:"眼科手術紀錄", surgery_files:"手術紀錄 PDF"});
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
    const keysIn = container=>Array.from(container.querySelectorAll("[data-option]"), input=>input.dataset.option);
    const defaults = keysIn(grid).filter(key=>key!=="all_surgeries");
    groups.set(all,defaults);

    const extension = add(panel,"fieldset","eye-scope-extension");
    const legend = add(extension,"legend");
    add(legend,"span").textContent = "延伸範圍（另選）";
    const extended = checkbox(legend,"select_extended","全選延伸項目");
    const tally = add(legend,"span","eye-scope-tally");
    tally.setAttribute("role","status");
    const additional = add(extension,"div","eye-scope-additional");
    const otherOrders = section(additional,"non_eye_orders","其他醫囑",{
      order_non_eye_text:"醫囑與文字報告", order_non_eye_files:"影像與 PDF"
    });
    add(otherOrders,"small").textContent = "依病歷檢閱的「其他醫囑」分類。";
    const otherNumeric = add(additional,"div","eye-scope-outpatient");
    option(otherNumeric,"non_eye_numeric","其他科門診單次數值");
    add(otherNumeric,"small").textContent = "歷年數值已包含全科。";
    const inpatient = section(additional,"inpatient","住院資料",{
      inpatient_visits:"住院就診清單（日期、科別、就診號）",
      inpatient_scans:"住院／入院病歷 PDF", discharge_scans:"出院病歷／摘要 PDF", progress_scans:"病程紀錄 PDF"
    });
    const scanHint = add(inpatient,"small");
    scanHint.textContent = "限院方已分類的上傳 PDF，未含電子病歷全文。";
    groups.set(extended,keysIn(extension));

    function read() {
      return Object.fromEntries(Object.entries(fields).map(([key,input])=>[key,!input.disabled && input.checked]));
    }
    function valid() {
      return Object.values(fields).some(input=>!input.disabled && input.checked);
    }
    function update() {
      if (!fields.surgeries.checked) fields.surgery_files.checked = extra.checked = false;
      for (const [toggle,keys] of groups) {
        const available = keys.filter(key=>!fields[key].disabled);
        const count = available.filter(key=>fields[key].checked).length;
        toggle.disabled = !available.length;
        toggle.checked = count > 0 && count === available.length;
        toggle.indeterminate = count > 0 && !toggle.checked;
        if (toggle === all || toggle === extended) {
          const output = toggle === all ? summary : tally;
          const text = "已選 "+count+" / "+available.length+" 項"+
            (toggle === all && extra.checked ? "，另含其他科別手術" : "");
          if (output.textContent !== text) output.textContent = text;
        }
      }
      if (!valid()) (all.disabled ? tally : summary).textContent = "請至少選擇一項";
    }
    function reset(scope, restrict=false) {
      for (const [key,input] of Object.entries(fields)) {
        const surgeryChild = input === extra || input === fields.surgery_files;
        const checked = scope ? scope[key] === true && (!surgeryChild || scope.surgeries === true) :
          !restrict && defaults.includes(key);
        input.checked = checked;
        input.disabled = input.parentElement.hidden = restrict && !checked;
      }
      update();
      // In a ZIP subset keep row and column alignment, but omit unavailable controls.
      for (const box of panel.querySelectorAll(".eye-scope-group")) box.hidden = box.querySelector("legend input").disabled;
      head.hidden = grid.hidden = all.disabled;
      extension.hidden = extended.disabled;
      otherNumeric.hidden = fields.non_eye_numeric.disabled;
      scanHint.hidden = fields.inpatient_scans.disabled && fields.discharge_scans.disabled && fields.progress_scans.disabled;
      general.hidden = keysIn(general).every(key=>fields[key].disabled);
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
    return {read,reset,valid};
  }
  return {mount,exams};
})();
