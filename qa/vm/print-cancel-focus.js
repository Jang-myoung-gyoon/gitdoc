(() => {
  'use strict';

  const route = new URL(GITDOC_COMPARE_ROUTE, location.href);
  const toolbar = document.querySelector('.print-toolbar[aria-controls="print-dialog"]');
  const versionPrint = document.querySelector('#print-dialog .print-version [data-print-preview]');
  if (location.pathname !== route.pathname || location.search !== route.search || window.innerWidth !== 1280
      || !toolbar || !versionPrint || !toolbar.getClientRects().length) {
    throw new Error('Open the prepared comparison at 1280 CSS px before installing the focus observer.');
  }

  window.stopGitDocPrintCancelFocus?.();
  const listeners = new AbortController();
  const { signal } = listeners;
  const samples = [];
  let toolbarClicked = false;
  let timer;

  function sample(event) {
    const active = document.activeElement;
    const state = {
      windowFocused: document.hasFocus(),
      toolbarFocused: active === toolbar,
      activeElement: active && { tag: active.tagName, id: active.id, className: active.getAttribute('class') },
      printPdfFrame: !!document.querySelector('.print-pdf-frame'),
      width: window.innerWidth,
      page: document.querySelector('[data-page]')?.valueAsNumber,
    };
    const time = Date.now();
    const previous = samples[samples.length - 1];
    if (event === 'reader-poll' && previous.event === event && JSON.stringify(previous.state) === JSON.stringify(state)) {
      previous.lastTimestampMs = time;
    } else {
      samples.push({ event, timestampMs: time, lastTimestampMs: time, state });
    }
  }

  function stop() {
    window.clearInterval(timer);
    listeners.abort();
  }

  toolbar.addEventListener('pointerdown', event => {
    if (event.isTrusted && event.pointerType === 'mouse') toolbarClicked = true;
  }, { signal });
  versionPrint.addEventListener('click', event => {
    if (!toolbarClicked || !event.isTrusted || timer !== undefined) return;
    sample('base-version-click');
    window.addEventListener('blur', () => sample('window-blur'), { signal });
    window.addEventListener('focus', () => {
      sample('window-focus');
      window.requestAnimationFrame(() => { if (!signal.aborted) sample('reader-frame-after-focus'); });
    }, { signal });
    timer = window.setInterval(() => {
      sample('reader-poll');
      if (samples.length >= 120 || Date.now() - samples[0].timestampMs >= 120000) stop();
    }, 250);
  }, { capture: true, signal });

  window.readGitDocPrintCancelFocus = () => ({ route: route.pathname + route.search, samples: samples.slice() });
  window.stopGitDocPrintCancelFocus = stop;
})();
