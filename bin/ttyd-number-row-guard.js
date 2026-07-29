// Own the physical number row before xterm's keydown/input de-duplication.
//
// In macOS WebKit, an insertText event can arrive while xterm still has
// `_keyDownSeen` set.  xterm then drops the input event.  The existing Stray
// insertText guard intentionally handles only non-ASCII text because taking all
// ASCII input makes keys such as Space arrive twice.  Digits and Shift+digits
// need a narrower path: send the actual number-row key exactly once at keydown
// capture time and keep xterm from processing that same keydown.
(function installStrayNumberRowGuard() {
  var NUMBER_ROW_TEXT = /^[0-9!@#$%^&*()]$/;

  document.addEventListener('keydown', function onNumberRowKeydown(event) {
    try {
      var target = event.target;
      if (!target || !target.classList ||
          !target.classList.contains('xterm-helper-textarea')) return;

      // Candidate selection during an active IME composition belongs to the
      // input method.  Native/global shortcuts and terminal control chords must
      // also keep their original owners.
      if (event.isComposing || event.keyCode === 229 ||
          event.metaKey || event.ctrlKey || event.altKey) return;
      if (!/^Digit[0-9]$/.test(event.code || '')) return;
      if (typeof event.key !== 'string' || event.key.length !== 1) return;

      var terminal = window.term;
      if (!terminal || typeof terminal.input !== 'function') return;
      // WebKit normally suppresses the later input event after preventDefault,
      // but an input method may still commit insertText in the same event turn.
      // Remember this exact character briefly so the fallback below suppresses
      // that duplicate instead of sending it twice.
      target.__strayNumberRowSent = event.key;
      setTimeout(function clearNumberRowMarker() {
        if (target.__strayNumberRowSent === event.key) {
          delete target.__strayNumberRowSent;
        }
      }, 50);
      terminal.input(event.key, true);
      event.preventDefault();
      event.stopImmediatePropagation();
    } catch (_) {}
  }, true);

  // macOS input methods do not always expose a printable keydown for the
  // number row.  In that path WebKit commits an ASCII insertText directly.
  // The generic Stray IME guard intentionally ignores ASCII to avoid the old
  // double-Space regression, so own only the characters a number row can
  // produce.  A same-turn keydown marker means the character was already sent.
  document.addEventListener('input', function onNumberRowInsertText(event) {
    try {
      var target = event.target;
      if (!target || !target.classList ||
          !target.classList.contains('xterm-helper-textarea')) return;
      if (event.isComposing || event.inputType !== 'insertText' ||
          !NUMBER_ROW_TEXT.test(event.data || '')) return;

      var alreadySent = target.__strayNumberRowSent === event.data;
      delete target.__strayNumberRowSent;
      if (!alreadySent) {
        var terminal = window.term;
        if (!terminal || typeof terminal.input !== 'function') return;
        terminal.input(event.data, true);
      }
      try { target.value = ''; } catch (_) {}
      event.stopImmediatePropagation();
    } catch (_) {}
  }, true);
})();
