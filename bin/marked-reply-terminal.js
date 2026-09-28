/* Capture one physical xterm buffer at save time. Transcript text remains the
 * server's authority; rows and terminal options are a bounded presentation. */
(function (root) {
  const MAX_ROWS = 1800;
  const ANSI = ['black','red','green','yellow','blue','magenta','cyan','white',
    'brightBlack','brightRed','brightGreen','brightYellow','brightBlue',
    'brightMagenta','brightCyan','brightWhite'];
  const DEFAULT_ANSI = ['#000000','#cd3131','#0dbc79','#e5e510','#2472c8',
    '#bc3fbc','#11a8cd','#e5e5e5','#666666','#f14c4c','#23d18b','#f5f543',
    '#3b8eea','#d670d6','#29b8db','#ffffff'];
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
  function color(cell, prefix, theme, brightBold) {
    if (cell['is' + prefix + 'RGB']()) return hex(cell['get' + prefix + 'Color']());
    if (cell['is' + prefix + 'Palette']()) {
      let index = cell['get' + prefix + 'Color']();
      if (prefix === 'Fg' && index < 8 && cell.isBold() && brightBold) index += 8;
      return palette(index, theme);
    }
    return prefix === 'Fg' ? theme.foreground : theme.background;
  }
  function readLine(line, cols, theme, brightBold) {
    const runs = [];
    for (let x = 0; x < cols; x++) {
      const cell = line.getCell(x);
      if (!cell) continue;
      if (cell.getWidth() === 0) continue; // only the trailing half of a wide glyph
      const chars = cell.getChars() || ' ';
      const style = [color(cell, 'Fg', theme, brightBold), color(cell, 'Bg', theme),
        !!cell.isBold(), !!cell.isItalic(), !!cell.isUnderline(),
        !!cell.isDim(), !!cell.isInverse(), !!cell.isInvisible(), !!cell.isStrikethrough()];
      const last = runs[runs.length - 1];
      if (last && last.slice(1).every((value, i) => value === style[i])) last[0] += chars;
      else runs.push([chars, ...style]);
    }
    return runs;
  }
  function attach(frame) {
    try {
      const term = frame.contentWindow && frame.contentWindow.term;
      return !!(term?.buffer?.active && term.options);
    } catch (_) { return false; }
  }
  function terminalOptions(term) {
    const options = term.options, theme = { ...options.theme };
    // Resolve xterm's actual defaults, including palette colors not overridden
    // by ttyd. The public theme contains only the user's overrides.
    const colors = term._core?._themeService?.colors || term._core?._colorManager?.colors;
    for (const key of ['foreground', 'background', ...ANSI]) {
      const value = ANSI.includes(key) ? colors?.ansi?.[ANSI.indexOf(key)] : colors?.[key];
      theme[key] = value ? hex(value.rgba >>> 8) :
        (theme[key] || (key === 'background' ? '#000000' : key === 'foreground' ? '#ffffff' : DEFAULT_ANSI[ANSI.indexOf(key)]));
    }
    const saved = { cols: term.cols, theme,
      unicodeVersion: String(term._core?.unicodeService?.activeVersion || '6') };
    if (term.element) {
      const style = term.element.ownerDocument.defaultView.getComputedStyle(term.element);
      saved.fontSmoothing = style.webkitFontSmoothing || 'auto';
    }
    for (const key of ['fontFamily','fontSize','fontWeight','fontWeightBold','lineHeight',
      'letterSpacing','drawBoldTextInBrightColors','minimumContrastRatio']) {
      if (options[key] !== undefined) saved[key] = options[key];
    }
    return saved;
  }
  function snapshot(frame) {
    if (!frame || !attach(frame)) return null;
    const term = frame.contentWindow.term, buffer = term.buffer.active;
    if (term.cols < 2 || term.cols > 500) return null;
    const terminal = terminalOptions(term), rows = [];
    const limit = Math.min(MAX_ROWS, Math.floor(180000 / term.cols));
    // Read scrollback as well as the viewport once, preserving blank cells,
    // decoration-only lines and repeated rows at their physical positions.
    for (let y = Math.max(0, buffer.length - limit); y < buffer.length; y++) {
      rows.push(readLine(buffer.getLine(y), term.cols, terminal.theme,
        terminal.drawBoldTextInBrightColors !== false));
    }
    return { version: 2, rows, terminal, source: 'xterm-buffer' };
  }
  function render(snapshot, escapeHtml) {
    if (!snapshot || !Array.isArray(snapshot.rows)) return '';
    const rows = snapshot.rows.map(row => row.map(run => {
      const [chars, fg, bg, bold, italic, underline, dim, inverse, invisible, strike] = run;
      const css = `color:${inverse?bg:fg};background:${inverse?fg:bg};${bold?'font-weight:700;':''}${italic?'font-style:italic;':''}${dim?'opacity:.5;':''}${invisible?'visibility:hidden;':''}text-decoration:${[underline&&'underline',strike&&'line-through'].filter(Boolean).join(' ')||'none'};`;
      return `<span style="${css}">${escapeHtml(chars)}</span>`;
    }).join(''));
    return `<pre class="marked-terminal">${rows.join('\n')}</pre>`;
  }
  function ansi(snapshot) {
    return '\x1b[?25l\x1b[?7l' + snapshot.rows.map(row => row.map(run => {
      const [raw, fg, bg, bold, italic, underline, dim, inverse, invisible, strike] = run;
      const rgb = value => [1, 3, 5].map(at => parseInt(value.slice(at, at + 2), 16));
      const f = rgb(fg), b = rgb(bg);
      const flags = [0, bold && 1, dim && 2, italic && 3, underline && 4,
        inverse && 7, invisible && 8, strike && 9].filter(x => typeof x === 'number');
      return `\x1b[${flags.join(';')};38;2;${f.join(';')};48;2;${b.join(';')}m${raw.replace(/[\x00-\x1f\x7f]/g, '')}`;
    }).join('') + '\x1b[0m').join('\r\n');
  }
  function cellWidth(value) {
    let width = 0;
    for (const char of value) {
      const n = char.codePointAt(0);
      width += n >= 0x2e80 && n <= 0x1ffff ? 2 : 1;
    }
    return width;
  }
  function mount(host, snapshot, sourceFrame) {
    if (!host || host.__markedTerm || !snapshot?.rows?.length || !host.offsetWidth) return false;
    let live, Terminal, term;
    try { live = sourceFrame?.contentWindow?.term; Terminal = live?.constructor; }
    catch (_) { return false; }
    if (typeof Terminal !== 'function' || typeof live?.write !== 'function') return false;
    try {
      const options = snapshot.version === 2 ? snapshot.terminal : terminalOptions(live);
      const widestRow = Math.max(...snapshot.rows.map(row =>
        cellWidth(row.map(run => run[0]).join(''))));
      const cols = snapshot.version === 2 ? options.cols : Math.max(options.cols, widestRow + 1);
      const rows = Math.max(1, snapshot.rows.length);
      if (rows > MAX_ROWS || cols > 500) return false;
      // ttyd styles include body/global rules. Isolate them from the cockpit,
      // while keeping xterm's own CSS and fonts for the readonly renderer.
      const shadow = host.shadowRoot || host.attachShadow({ mode: 'open' });
      shadow.replaceChildren();
      for (const sheet of sourceFrame.contentDocument.querySelectorAll('style,link[rel="stylesheet"]')) {
        const clone = sheet.cloneNode(true);
        if (clone.tagName === 'LINK') clone.href = sheet.href;
        shadow.appendChild(clone);
      }
      const reset = document.createElement('style');
      reset.textContent = ':host{display:block}.replay{padding:0;margin:0;letter-spacing:normal;text-align:left;text-rendering:auto}.xterm-viewport{overflow:hidden!important}.xterm{padding:0}';
      shadow.appendChild(reset);
      const container = document.createElement('div'); container.className = 'replay';
      container.style.webkitFontSmoothing = options.fontSmoothing || 'auto';
      shadow.appendChild(container);
      const { unicodeVersion, fontSmoothing, ...xtermOptions } = options;
      term = new Terminal({ ...xtermOptions, cols, rows, disableStdin: true,
        scrollback: 0, cursorBlink: false, allowTransparency: false, allowProposedApi: true });
      if (unicodeVersion && term.unicode) {
        const provider = live._core?.unicodeService?._providers?.[unicodeVersion];
        if (provider) term.unicode.register(provider);
        term.unicode.activeVersion = unicodeVersion;
      }
      term.open(container);
      host.__markedTerm = term;
      host.dataset.mounted = '1';
      const screen = shadow.querySelector('.xterm-screen');
      if (screen) container.style.width = screen.style.width;
      host.style.background = options.theme.background;
      term.write(ansi(snapshot));
      return true;
    } catch (_) {
      if (term) term.dispose();
      host.replaceChildren();
      host.shadowRoot?.replaceChildren();
      host.style.height = '';
      delete host.__markedTerm;
      delete host.dataset.mounted;
      return false;
    }
  }
  function dispose(host) {
    if (host?.__markedTerm) {
      host.__markedTerm.dispose();
      delete host.__markedTerm;
      delete host.dataset.mounted;
      host.shadowRoot?.replaceChildren();
    }
  }
  root.MarkedReplyTerminal = { attach, snapshot, render, mount, dispose };
})(window);
