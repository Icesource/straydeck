/* A bounded record of xterm's rendered cells for replies saved after this view opens.
 * Transcript text remains the server's source of truth; this is presentation only. */
(function (root) {
  const MAX_ROWS = 1800;
  const ANSI = ['black','red','green','yellow','blue','magenta','cyan','white',
    'brightBlack','brightRed','brightGreen','brightYellow','brightBlue',
    'brightMagenta','brightCyan','brightWhite'];
  const DEFAULT_ANSI = ['#000000','#cd3131','#0dbc79','#e5e510','#2472c8',
    '#bc3fbc','#11a8cd','#e5e5e5','#666666','#f14c4c','#23d18b','#f5f543',
    '#3b8eea','#d670d6','#29b8db','#ffffff'];
  const records = new WeakMap();
  const hex = n => '#' + (n & 0xffffff).toString(16).padStart(6, '0');
  function palette(index, theme) {
    if (index < 16) return theme[ANSI[index]] || DEFAULT_ANSI[index];
    if (index < 232) {
      const n = index - 16, component = v => v ? v * 40 + 55 : 0;
      return hex((component(Math.floor(n / 36)) << 16) |
        (component(Math.floor(n / 6) % 6) << 8) | component(n % 6));
    }
    const gray = (index - 232) * 10 + 8;
    return hex((gray << 16) | (gray << 8) | gray);
  }
  function color(cell, prefix, theme) {
    if (cell['is' + prefix + 'RGB']()) return hex(cell['get' + prefix + 'Color']());
    if (cell['is' + prefix + 'Palette']()) return palette(cell['get' + prefix + 'Color'](), theme);
    return prefix === 'Fg' ? (theme.foreground || '#e5e5e5') : (theme.background || '#000000');
  }
  function readLine(line, cols, theme) {
    const runs = [];
    for (let x = 0; x < cols; x++) {
      const cell = line.getCell(x);
      if (!cell) continue;
      const chars = cell.getChars();
      if (!chars) continue; // trailing half of a wide glyph
      const style = [color(cell, 'Fg', theme), color(cell, 'Bg', theme),
        !!cell.isBold(), !!cell.isItalic(), !!cell.isUnderline()];
      const last = runs[runs.length - 1];
      if (last && last.slice(1).every((value, i) => value === style[i])) last[0] += chars;
      else runs.push([chars, ...style]);
    }
    while (runs.length && /^\s*$/.test(runs[runs.length - 1][0])) runs.pop();
    return runs;
  }
  function attach(frame) {
    try {
      const term = frame.contentWindow && frame.contentWindow.term;
      if (!term || !term.onRender || !term.buffer) return false;
      if (records.get(frame)?.term === term) return true;
      const state = { term, rows: new Map(), dispose: null };
      const capture = range => {
        if (!frame.isConnected || frame.contentWindow.term !== term) {
          state.dispose && state.dispose.dispose(); return;
        }
        const buffer = term.buffer.active, theme = term.options.theme || {};
        const first = range ? Math.max(0, range.start) : 0;
        const last = range ? Math.min(term.rows - 1, range.end) : term.rows - 1;
        for (let y = first; y <= last; y++) {
          const line = buffer.getLine(buffer.viewportY + y);
          if (!line) continue;
          const runs = readLine(line, term.cols, theme);
          const value = runs.map(run => run[0]).join('').trim();
          if (value.length < 4) continue;
          // A later rendering of the same text owns its current colors.
          state.rows.delete(value);
          state.rows.set(value, runs);
          if (state.rows.size > MAX_ROWS) state.rows.delete(state.rows.keys().next().value);
        }
      };
      state.capture = capture;
      state.dispose = term.onRender(capture);
      records.set(frame, state);
      capture();
      return true;
    } catch (_) { return false; }
  }
  function snapshot(frame) {
    if (!frame || !attach(frame)) return null;
    const state = records.get(frame);
    state.capture();
    return { rows: Array.from(state.rows.values()), source: 'xterm-buffer' };
  }
  function render(snapshot, escapeHtml) {
    if (!snapshot || !Array.isArray(snapshot.rows)) return '';
    const rows = snapshot.rows.map(row => row.map(run => {
      const [chars, fg, bg, bold, italic, underline] = run;
      const css = `color:${fg};background:${bg};${bold?'font-weight:700;':''}${italic?'font-style:italic;':''}${underline?'text-decoration:underline;':''}`;
      return `<span style="${css}">${escapeHtml(chars)}</span>`;
    }).join(''));
    return `<pre class="marked-terminal">${rows.join('\n')}</pre>`;
  }
  root.MarkedReplyTerminal = { attach, snapshot, render };
})(window);
