// Own the physical number row before xterm's keydown/input de-duplication.
//
// In macOS WebKit, an insertText event can arrive while xterm still has
// `_keyDownSeen` set.  xterm then drops the input event.  The existing Stray
// insertText guard intentionally handles only non-ASCII text because taking all
// ASCII input makes keys such as Space arrive twice.  Digits and Shift+digits
// need a narrower path: send the actual number-row key exactly once at keydown
// capture time and keep xterm from processing that same keydown.
(function installStrayNumberRowGuard() {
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
      terminal.input(event.key, true);
      event.preventDefault();
      event.stopImmediatePropagation();
    } catch (_) {}
  }, true);
})();
