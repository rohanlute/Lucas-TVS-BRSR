(() => {
  const parseRef = (ref) => {
    const m = /^([A-Z]+)([1-9][0-9]*)$/i.exec(ref);
    if (!m) throw new Error('Invalid cell reference');
    let col = 0;
    for (const c of m[1].toUpperCase()) col = col * 26 + c.charCodeAt(0) - 64;
    return [Number(m[2]) - 1, col - 1];
  };
  const colLetters = (n) => { let s = ''; for (n += 1; n; n = Math.floor((n - 1) / 26)) s = String.fromCharCode(65 + (n - 1) % 26) + s; return s; };
  const evaluate = (table, formula, stack = new Set()) => {
    let expr = (formula || '').trim().replace(/^=/, '');
    expr = expr.replace(/([A-Z]+[1-9][0-9]*):([A-Z]+[1-9][0-9]*)/gi, (_, a, b) => {
      const [r1,c1] = parseRef(a), [r2,c2] = parseRef(b);
      const refs = [];
      for (let r=r1; r<=r2; r++) for(let c=c1;c<=c2;c++) refs.push(`${colLetters(c)}${r+1}`);
      return `SUM(${refs.join(',')})`;
    });
    const tokens = expr.match(/\s*(?:SUM|[A-Z]{1,3}[1-9][0-9]*|(?:\d+(?:\.\d*)?|\.\d+)|[()+\-*/,])/gi);
    if (!tokens || tokens.join('').replace(/\s/g, '').toUpperCase() !== expr.replace(/\s/g, '').toUpperCase()) return '';
    const source = tokens.map((token) => token.trim());
    let position = 0;
    const parsePrimary = () => {
      const token = source[position++];
      if (token === '+' || token === '-') {
        const value = parsePrimary();
        return token === '-' ? -value : value;
      }
      if (token === '(') {
        const value = parseExpression();
        if (source[position++] !== ')') throw new Error('Unclosed group');
        return value;
      }
      if (/^SUM$/i.test(token || '')) {
        if (source[position++] !== '(') throw new Error('Invalid SUM');
        let total = 0;
        while (position < source.length && source[position] !== ')') {
          total += parseExpression();
          if (source[position] === ',') position++;
          else if (source[position] !== ')') throw new Error('Invalid SUM arguments');
        }
        if (source[position++] !== ')') throw new Error('Unclosed SUM');
        return total;
      }
      if (/^[A-Z]{1,3}[1-9][0-9]*$/i.test(token || '')) return resolve(token);
      const value = Number(token);
      if (!Number.isFinite(value)) throw new Error('Invalid number');
      return value;
    };
    const parseProduct = () => {
      let value = parsePrimary();
      while (source[position] === '*' || source[position] === '/') {
        const operator = source[position++], right = parsePrimary();
        value = operator === '*' ? value * right : value / right;
      }
      return value;
    };
    const parseExpression = () => {
      let value = parseProduct();
      while (source[position] === '+' || source[position] === '-') {
        const operator = source[position++], right = parseProduct();
        value = operator === '+' ? value + right : value - right;
      }
      return value;
    };
    try {
      const value = parseExpression();
      return position === source.length && Number.isFinite(value) ? String(value) : '';
    } catch { return ''; }
    function resolve(ref) {
      const [r,c] = parseRef(ref), row = table.querySelectorAll('tbody tr[data-table-row]')[r];
      const cell = row?.children[c];
      if (!cell) return 0;
      const input = cell.querySelector('.vtr-value');
      if (input) return Number(input.value) || 0;
      const output = cell.querySelector('.vtr-calculated');
      if (output) {
        const key = `${r}:${c}`;
        if (stack.has(key)) return 0;
        const next = new Set(stack); next.add(key);
        return Number(evaluate(table, cell.dataset.formula || '', next)) || 0;
      }
      return 0;
    }
  };
  const refreshCalculated = (root) => {
    const table = root.querySelector('.vtr-table');
    if (!table) return;
    table.querySelectorAll('td[data-cell-type="calculated"]').forEach((cell) => {
      const out = cell.querySelector('.vtr-calculated');
      if (out) out.textContent = evaluate(table, cell.dataset.formula || '');
    });
  };
  const sync = (root) => {
    const rows = [...root.querySelectorAll('tbody tr[data-table-row]')].map((tr) => {
      const values = {};
      tr.querySelectorAll('td[data-cell-type="input"]').forEach((td) => {
        const input = td.querySelector('.vtr-value');
        if (input && input.value !== '') values[td.dataset.columnId] = input.value;
      });
      const row = {id: tr.dataset.rowId, values};
      if (tr.dataset.dynamic === 'true') row.template_row_id = tr.dataset.templateRowId;
      return row;
    });
    const target = root.querySelector('[data-table-answer]');
    if (target) target.value = JSON.stringify({rows});
  };
  document.querySelectorAll('.vendor-table-response').forEach((root) => {
    const body = root.querySelector('tbody');
    const form = root.closest('form');
    if (root.dataset.readOnly === 'true') {
      root.querySelectorAll('.vtr-value, .vtr-add-row, .vtr-remove-row').forEach((el) => {
        el.disabled = true;
      });
    }
    root.addEventListener('input', () => { refreshCalculated(root); sync(root); });
    root.addEventListener('change', () => { refreshCalculated(root); sync(root); });
    root.addEventListener('click', (event) => {
      if (event.target.closest('.vtr-add-row')) {
        const template = root.querySelector('template[data-row-template]');
        if (!template || body.querySelectorAll('tr[data-dynamic="true"]').length >= 100) return;
        const row = template.content.firstElementChild.cloneNode(true);
        row.dataset.rowId = `dyn_${crypto.randomUUID()}`;
        row.querySelectorAll('.vtr-value').forEach((el) => { el.value = ''; });
        body.append(row); sync(root);
      }
      if (event.target.closest('.vtr-remove-row')) {
        event.target.closest('tr[data-table-row]')?.remove(); sync(root); refreshCalculated(root);
      }
    });
    form?.addEventListener('submit', () => { refreshCalculated(root); sync(root); });
    refreshCalculated(root); sync(root);
  });
})();
