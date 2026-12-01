const actionPositions = new WeakMap();

const fullscreenButtons = document.querySelectorAll('[data-fullscreen]');
const fullscreenMessage = document.querySelector('[data-fullscreen-message]');

if (fullscreenButtons.length) {
  const updateFullscreenButtons = () => {
    const label = document.fullscreenElement ? '전체 화면 종료' : '전체 화면';
    for (const button of fullscreenButtons) button.textContent = label;
    fullscreenMessage.textContent = '';
  };
  document.addEventListener('fullscreenchange', updateFullscreenButtons);

  for (const button of fullscreenButtons) {
    button.addEventListener('click', async () => {
      try {
        if (document.fullscreenElement) {
          await document.exitFullscreen();
        } else {
          await document.documentElement.requestFullscreen();
        }
        const drawer = button.closest('details');
        if (drawer) {
          drawer.open = false;
          drawer.querySelector('summary').focus({ preventScroll: true });
        }
      } catch {
        fullscreenMessage.textContent = '이 브라우저에서는 GitDoc 전체 화면을 전환할 수 없습니다.';
      }
    });
  }
}

for (const scroller of document.querySelectorAll('[data-paper-scroll], [data-sheet-scroll]')) {
  scroller.addEventListener('keydown', event => {
    if (event.target !== scroller || !['Home', 'End'].includes(event.key)) return;
    event.preventDefault();
    scroller.scrollTo({ top: event.key === 'Home' ? 0 : scroller.scrollHeight });
  });
}

function openDocumentDialog(dialog, opener = null) {
  if (dialog.open) return;
  const position = { top: window.scrollY, left: window.scrollX, behavior: 'instant' };
  actionPositions.set(dialog, { position, opener });
  dialog.showModal();
  window.scrollTo(position);
}

// A fixed toolbar can open history even when the overflow menu is collapsed.
for (const dialog of document.querySelectorAll('.reader-more .document-dialog')) {
  document.body.append(dialog);
}
for (const drawer of document.querySelectorAll('.reader-more')) {
  drawer.addEventListener('keydown', event => {
    if (event.key === 'Escape' && drawer.open && !document.querySelector('dialog[open]')) {
      drawer.open = false;
      drawer.querySelector('summary').focus();
    }
  });
}

for (const button of document.querySelectorAll('[data-open-document-dialog]')) {
  const dialog = document.getElementById(button.getAttribute('aria-controls'));
  button.addEventListener('click', () => openDocumentDialog(dialog, button));
}

function openActionFromAnchor() {
  const target = document.getElementById(location.hash.slice(1));
  const dialog = target?.closest('.document-dialog');
  if (dialog) openDocumentDialog(dialog);
}

for (const dialog of document.querySelectorAll('.document-dialog')) {
  dialog.addEventListener('close', () => {
    const saved = actionPositions.get(dialog);
    if (saved) {
      saved.opener?.focus({ preventScroll: true });
      window.scrollTo(saved.position);
      actionPositions.delete(dialog);
    }
    if (dialog.contains(document.getElementById(location.hash.slice(1)))) {
      history.replaceState(history.state, '', location.pathname + location.search);
    }
  });
}

addEventListener('hashchange', openActionFromAnchor);
openActionFromAnchor();
