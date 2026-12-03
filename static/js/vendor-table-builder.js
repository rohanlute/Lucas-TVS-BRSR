(function () {
  "use strict";

  const root = document.getElementById("vendor-table-builder");
  const answerType = document.getElementById("id_answer_type");
  const configInput = document.getElementById("id_table_configuration");
  if (!root || !answerType || !configInput) return;

  const $ = (selector) => root.querySelector(selector);
  const editor = $(".vtb-grid");
  const preview = $(".vtb-preview-grid");
  const titleInput = $("[name='table-title']");
  const addRows = $("[name='allow-add-rows']");
  const removeRows = $("[name='allow-remove-rows']");
  let selected = { row: 0, column: 0, isHeader: false };
  let config;

  function makeId(prefix) {
    const value = window.crypto && crypto.randomUUID
      ? crypto.randomUUID().replaceAll("-", "")
      : Math.random().toString(36).slice(2) + Date.now().toString(36);
    return prefix + "_" + value;
  }

  function legacyColumnHeading(index) {
    let label = "";
    for (let value = index + 1; value; value = Math.floor((value - 1) / 26)) {
      label = String.fromCharCode(65 + ((value - 1) % 26)) + label;
    }
    return "Column " + label;
  }

  function blankCell() {
    return { id: makeId("cell"), type: "label", value: "" };
  }

  function blankConfig() {
    const columns = [0, 1, 2].map(() => ({ id: makeId("col"), label: "" }));
    const rows = [0, 1].map(() => ({ id: makeId("row"), cells: columns.map(blankCell) }));
    return { title: "", allow_add_rows: false, allow_remove_rows: false, columns, rows };
  }

  function ensureShape(value) {
    if (!value || !Array.isArray(value.columns) || !Array.isArray(value.rows) || !value.columns.length || !value.rows.length) {
      return blankConfig();
    }
    value.allow_add_rows = Boolean(value.allow_add_rows);
    value.allow_remove_rows = Boolean(value.allow_remove_rows);
    value.columns.forEach((column, index) => {
      if (!column.id) column.id = makeId("col");
      if (typeof column.label !== "string") column.label = "";
      // Remove defaults persisted by earlier versions; these are prompts, not headings.
      if (column.label === legacyColumnHeading(index)) column.label = "";
    });
    value.rows.forEach((row) => {
      if (!row.id) row.id = makeId("row");
      if (!Array.isArray(row.cells)) row.cells = [];
      while (row.cells.length < value.columns.length) row.cells.push(blankCell());
      row.cells.length = value.columns.length;
      row.cells.forEach((cell) => {
        if (!cell.id) cell.id = makeId("cell");
        if (!cell.type) cell.type = "label";
        if (cell.value == null) cell.value = "";
        // Older builder versions persisted this editor hint as if it were label text.
        if (cell.type === "label" && cell.value === "Click to add label") cell.value = "";
        if (cell.type === "input" && cell.value === "Input cell") cell.value = "";
      });
    });
    return value;
  }

  function escapeHtml(value) {
    return String(value == null ? "" : value).replace(/[&<>"']/g, (character) => ({
      "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
    })[character]);
  }

  function selectedCell() {
    if (selected.isHeader) return null;
    return config.rows[selected.row] && config.rows[selected.row].cells[selected.column];
  }

  function syncInput() {
    config.title = titleInput.value;
    config.allow_add_rows = addRows.checked;
    config.allow_remove_rows = addRows.checked && removeRows.checked;
    removeRows.disabled = !addRows.checked;
    configInput.value = JSON.stringify(config);
  }

  function renderGrid() {
    const headings = config.columns.map((column, index) => `
      <th scope="col" data-header-column="${index}" class="${selected.isHeader && selected.column === index ? "is-selected" : ""}">
        <span contenteditable="true" data-column-label="${index}" data-placeholder="Click to add title of the column" aria-label="Edit column heading">${escapeHtml(column.label)}</span>
      </th>`).join("");
    const rows = config.rows.map((row, rowIndex) => `
      <tr data-row="${rowIndex}" class="${selected.row === rowIndex && !selected.isHeader ? "is-row-selected" : ""}">
        ${row.cells.map((cell, columnIndex) => {
          const selectedCellClass = selected.row === rowIndex && selected.column === columnIndex && !selected.isHeader ? "is-selected" : "";
          const content = cell.type === "calculated" ? (cell.formula || "=0") : (cell.value || "");
          const placeholder = cell.type === "input" ? "Input cell" : "Click to add label";
          return `<td data-row="${rowIndex}" data-column="${columnIndex}" class="cell-${escapeHtml(cell.type)} ${selectedCellClass}">
            <div contenteditable="true" spellcheck="false" data-cell-content="true" data-placeholder="${placeholder}" aria-label="Edit cell content">${escapeHtml(content)}</div>
            <small>${escapeHtml(cell.type === "input" ? (cell.input_type || "short_text") : cell.type)}</small>
          </td>`;
        }).join("")}
      </tr>`).join("");
    editor.innerHTML = `<thead><tr>${headings}</tr></thead><tbody>${rows}</tbody>`;
    renderCellOptions();
    renderPreview();
    syncInput();
  }

  function renderCellOptions() {
    const cell = selectedCell();
    const panel = $(".vtb-cell-settings");
    const empty = $(".vtb-cell-empty");
    const controls = $(".vtb-cell-controls");
    const isHeader = selected.isHeader;
    empty.hidden = !cell && !isHeader;
    controls.hidden = !cell;
    $(".vtb-column-control").hidden = !isHeader;
    if (isHeader) {
      $("[name='column-label']").value = config.columns[selected.column].label;
      return;
    }
    if (!cell) return;
    $("[name='cell-type']").value = cell.type;
    $("[name='cell-content']").value = cell.type === "calculated" ? (cell.formula || "") : (cell.value || "");
    $("[name='input-type']").value = cell.input_type || "short_text";
    $("[name='cell-required']").checked = Boolean(cell.required);
    $("[name='cell-choices']").value = (cell.choices || []).join("\n");
    $(".vtb-input-options").hidden = cell.type !== "input";
    $(".vtb-formula-options").hidden = cell.type !== "calculated";
    $(".vtb-choices").hidden = cell.type !== "input" || cell.input_type !== "dropdown";
    $(".vtb-content-label").textContent = cell.type === "calculated" ? "Formula" : cell.type === "input" ? "Vendor input placeholder" : "Fixed label text";
  }

  function evaluateFormula(formula, lookup) {
    let source = String(formula || "").trim().replace(/^=/, "");
    source = source.replace(/\b([A-Z]{1,3}[1-9]\d*):([A-Z]{1,3}[1-9]\d*)\b/gi, (match, first, last) => {
      const start = parseRef(first), end = parseRef(last);
      if (!start || !end || start.column !== end.column) return "NaN";
      const refs = [];
      for (let row = start.row; row <= end.row && refs.length <= 100; row += 1) refs.push(`${first.replace(/[0-9]+$/, "")}${row}`);
      return `SUM(${refs.join(",")})`;
    });
    source = source.replace(/\b([A-Z]{1,3}[1-9]\d*)\b/gi, (reference) => String(lookup(reference.toUpperCase())));
    try {
      const safe = source.replace(/SUM\(([^()]*)\)/gi, (_, contents) => `(${contents.split(",").filter(Boolean).join("+") || "0"})`);
      const tokens = safe.match(/\d+(?:\.\d+)?|[()+*/-]/g) || [];
      if (safe.replace(/\s/g, "") !== tokens.join("")) return "";
      let position = 0;
      function expression() {
        let value = term();
        while (tokens[position] === "+" || tokens[position] === "-") {
          const operator = tokens[position++];
          const right = term();
          value = operator === "+" ? value + right : value - right;
        }
        return value;
      }
      function term() {
        let value = factor();
        while (tokens[position] === "*" || tokens[position] === "/") {
          const operator = tokens[position++];
          const right = factor();
          value = operator === "*" ? value * right : value / right;
        }
        return value;
      }
      function factor() {
        if (tokens[position] === "+" || tokens[position] === "-") {
          const operator = tokens[position++];
          const value = factor();
          return operator === "-" ? -value : value;
        }
        if (tokens[position] === "(") {
          position++;
          const value = expression();
          if (tokens[position++] !== ")") throw new Error("Unclosed formula group");
          return value;
        }
        const value = Number(tokens[position++]);
        if (!Number.isFinite(value)) throw new Error("Invalid number");
        return value;
      }
      const result = expression();
      if (position !== tokens.length) return "";
      return Number.isFinite(result) ? String(Number(result.toFixed(6))) : "";
    } catch (_) {
      return "";
    }
  }

  function parseRef(reference) {
    const match = /^([A-Z]+)([1-9]\d*)$/.exec(reference);
    if (!match) return null;
    let column = 0;
    for (const letter of match[1]) column = column * 26 + letter.charCodeAt(0) - 64;
    return { row: Number(match[2]), column };
  }

  function renderPreview() {
    const rows = config.rows.map((row, rowIndex) => `<tr>${row.cells.map((cell, columnIndex) => {
      if (cell.type === "label") return `<td class="cell-label">${escapeHtml(cell.value || "Fixed label")}</td>`;
      if (cell.type === "calculated") {
        const formula = cell.formula || "=0";
        const result = evaluateFormula(formula, (reference) => {
          const position = parseRef(reference);
          if (!position || !config.rows[position.row - 1]) return 0;
          const source = config.rows[position.row - 1].cells[position.column - 1];
          const parsed = Number(source && (source.value || 0));
          return Number.isFinite(parsed) ? parsed : 0;
        });
        return `<td class="cell-calculated"><output>${escapeHtml(result || "Calculated")}</output><small>${escapeHtml(formula)}</small></td>`;
      }
      const input = cell.input_type || "short_text";
      return `<td class="cell-input"><span>${escapeHtml(cell.value || input.replace("_", " "))}</span>${cell.required ? '<b class="required-mark">Required</b>' : ""}</td>`;
    }).join("")}</tr>`).join("");
    $(".vtb-preview-title").textContent = config.title || "Table preview";
    preview.innerHTML = `<table><thead><tr>${config.columns.map((column) => `<th>${escapeHtml(column.label)}</th>`).join("")}</tr></thead><tbody>${rows}</tbody></table>`;
  }

  function editCellContent(target) {
    if (target.hasAttribute("data-column-label")) {
      const index = Number(target.dataset.columnLabel);
      config.columns[index].label = target.textContent.slice(0, 120);
      selected = { row: 0, column: index, isHeader: true };
      renderPreview();
      syncInput();
      return;
    }
    const td = target.closest("td[data-row]");
    if (!td) return;
    const rowIndex = Number(td.dataset.row);
    const columnIndex = Number(td.dataset.column);
    const cell = config.rows[rowIndex].cells[columnIndex];
    const value = target.textContent.slice(0, 2000);
    if (cell.type === "calculated") cell.formula = value || "=0";
    else cell.value = value;
    selected = { row: rowIndex, column: columnIndex, isHeader: false };
    renderPreview();
    syncInput();
  }

  root.addEventListener("click", (event) => {
    const editable = event.target.closest("[contenteditable='true']");
    if (editable) {
      if (editable.hasAttribute("data-column-label")) {
        selected = { row: 0, column: Number(editable.dataset.columnLabel), isHeader: true };
      } else {
        const editableCell = editable.closest("td[data-row]");
        if (editableCell) selected = { row: Number(editableCell.dataset.row), column: Number(editableCell.dataset.column), isHeader: false };
      }
      renderCellOptions();
      return;
    }
    const header = event.target.closest("[data-header-column]");
    const cell = event.target.closest("td[data-row]");
    if (header) {
      selected = { row: 0, column: Number(header.dataset.headerColumn), isHeader: true };
      renderGrid();
    } else if (cell) {
      selected = { row: Number(cell.dataset.row), column: Number(cell.dataset.column), isHeader: false };
      renderGrid();
    }
  });

  root.addEventListener("input", (event) => {
    if (event.target.matches("[contenteditable='true']")) editCellContent(event.target);
  });

  root.addEventListener("change", (event) => {
    const cell = selectedCell();
    if (event.target.name === "table-title") config.title = event.target.value;
    if (event.target.name === "allow-add-rows") {
      config.allow_add_rows = event.target.checked;
      if (!event.target.checked) {
        removeRows.checked = false;
        config.allow_remove_rows = false;
      }
    }
    if (event.target.name === "allow-remove-rows") config.allow_remove_rows = event.target.checked;
    if (event.target.name === "column-label" && selected.isHeader) config.columns[selected.column].label = event.target.value;
    if (cell && event.target.name === "cell-type") {
      const old = cell.type;
      cell.type = event.target.value;
      if (cell.type === "input") {
        cell.input_type = cell.input_type || "short_text";
        cell.required = Boolean(cell.required);
      } else if (cell.type === "calculated") {
        cell.formula = cell.formula || "=0";
        delete cell.input_type; delete cell.required; delete cell.choices;
      } else {
        delete cell.input_type; delete cell.required; delete cell.choices; delete cell.formula;
      }
      if (old === "calculated" && cell.type !== "calculated") cell.value = "";
    }
    if (cell && event.target.name === "cell-content") {
      if (cell.type === "calculated") cell.formula = event.target.value;
      else cell.value = event.target.value;
    }
    if (cell && event.target.name === "input-type") {
      cell.input_type = event.target.value;
      if (cell.input_type === "dropdown") cell.choices = cell.choices || ["Option 1"];
      else delete cell.choices;
    }
    if (cell && event.target.name === "cell-required") cell.required = event.target.checked;
    if (cell && event.target.name === "cell-choices") cell.choices = event.target.value.split("\n").map((choice) => choice.trim()).filter(Boolean);
    renderGrid();
  });

  root.addEventListener("click", (event) => {
    const action = event.target.closest("[data-vtb-action]");
    if (!action) return;
    const name = action.dataset.vtbAction;
    if (name === "add-row") {
      if (config.rows.length >= 100) return alert("A table can have up to 100 predefined rows.");
      config.rows.push({ id: makeId("row"), cells: config.columns.map(blankCell) });
      selected = { row: config.rows.length - 1, column: 0, isHeader: false };
    } else if (name === "add-column") {
      if (config.columns.length >= 30) return alert("A table can have up to 30 columns.");
      const index = config.columns.length;
      config.columns.push({ id: makeId("col"), label: "" });
      config.rows.forEach((row) => row.cells.push(blankCell()));
      selected = { row: 0, column: index, isHeader: true };
    } else if (name === "delete-row") {
      if (config.rows.length <= 1) return alert("A table needs at least one row.");
      if (!confirm("Delete the selected row and its cell settings?")) return;
      config.rows.splice(selected.row, 1);
      selected.row = Math.min(selected.row, config.rows.length - 1);
    } else if (name === "delete-column") {
      if (config.columns.length <= 1) return alert("A table needs at least one column.");
      if (!confirm("Delete the selected column and its cell settings?")) return;
      config.columns.splice(selected.column, 1);
      config.rows.forEach((row) => row.cells.splice(selected.column, 1));
      selected.column = Math.min(selected.column, config.columns.length - 1);
    } else if (name === "clear") {
      if (!confirm("Clear the table and start with one blank row and column?")) return;
      config = { title: config.title, allow_add_rows: false, allow_remove_rows: false,
        columns: [{ id: makeId("col"), label: "" }],
        rows: [{ id: makeId("row"), cells: [blankCell()] }] };
      addRows.checked = false; removeRows.checked = false;
      selected = { row: 0, column: 0, isHeader: false };
    } else if (name === "preview") {
      const dialog = $(".vtb-preview-dialog");
      renderPreview();
      if (typeof dialog.showModal === "function") dialog.showModal();
      else dialog.setAttribute("open", "open");
    } else if (name === "close-preview") {
      const dialog = $(".vtb-preview-dialog");
      if (typeof dialog.close === "function") dialog.close();
      else dialog.removeAttribute("open");
    }
    renderGrid();
  });

  titleInput.addEventListener("input", syncInput);
  addRows.addEventListener("change", syncInput);
  removeRows.addEventListener("change", syncInput);
  answerType.addEventListener("change", () => {
    root.hidden = answerType.value !== "TABLE";
  });
  const form = root.closest("form");
  form.addEventListener("submit", syncInput);

  try {
    config = ensureShape(JSON.parse(configInput.value || "{}"));
  } catch (_) {
    config = blankConfig();
  }
  titleInput.value = config.title || "";
  addRows.checked = Boolean(config.allow_add_rows);
  removeRows.checked = Boolean(config.allow_remove_rows);
  root.hidden = answerType.value !== "TABLE";
  renderGrid();
})();
