(() => {
  const controls = document.querySelectorAll('[data-print], [data-print-preview], [data-print-download]');
  const message = document.querySelector('[data-print-message]');
  const scroller = document.querySelector('[data-paper-scroll], [data-sheet-scroll]');
  const pageNumber = document.querySelector('[data-page]');
  const usesNativePDFPrint = /Macintosh.*Version\/[\d.]+.*Safari\//.test(navigator.userAgent)
    && navigator.pdfViewerEnabled;
  // Safari's PDF plugin needs the frame through preview and saving.
  let pdfFrame;
  let comparisonPosition;
  let positionEvents;

  function captureReadingPosition() {
    const { scrollTop, scrollLeft } = scroller;
    const sheet = scroller.querySelector(`[data-page-number="${pageNumber?.valueAsNumber}"] .viewer-sheet`);
    const bounds = sheet?.getBoundingClientRect();
    const scrollerTop = scroller.getBoundingClientRect().top;
    // Keep a point on the visible page in place if the print UI changes the reader width.
    const fraction = bounds?.height ? Math.min(1, Math.max(0, (scrollerTop - bounds.top) / bounds.height)) : 0;
    const offset = bounds?.height ? bounds.top + bounds.height * fraction - scrollerTop : 0;

    return () => {
      if (!scroller.clientHeight) return;
      const current = sheet?.getBoundingClientRect();
      const top = bounds?.height && current?.height
        ? scroller.scrollTop + current.top + current.height * fraction - scroller.getBoundingClientRect().top - offset
        : scrollTop;
      // Subpixel layout and scroll rounding can produce a fractional remainder.
      if (Math.abs(scroller.scrollTop - top) >= 0.5 || scroller.scrollLeft !== scrollLeft) {
        scroller.scrollTo({ top, left: scrollLeft, behavior: 'instant' });
      }
    };
  }

  function keepReadingPosition(restore, trigger) {
    positionEvents?.abort();
    const controller = positionEvents = new AbortController();
    const { signal } = controller;
    const observer = new ResizeObserver(restore);
    observer.observe(scroller);
    signal.addEventListener('abort', () => observer.disconnect(), { once: true });

    // Safari's PDF print dialog can close without an afterprint event on the reader.
    // Keep restoring through its focus and layout changes until the reader receives input again.
    scroller.addEventListener('scroll', restore, { passive: true, signal });
    let finished = false;
    window.addEventListener('focus', () => {
      if (finished && [document.body, pdfFrame].includes(document.activeElement)) {
        trigger.focus({ preventScroll: true });
      }
      restore();
    }, { signal });
    // The generated download link also clicks. Keep restoring until the user interacts.
    const stopOnInput = event => { if (event.isTrusted) controller.abort(); };
    for (const type of ['pointerdown', 'keydown', 'wheel', 'click']) {
      window.addEventListener(type, stopOnInput, { capture: true, passive: true, signal });
    }
    restore();
    return () => {
      finished = true;
      if (signal.aborted) return;
      trigger.focus({ preventScroll: true });
      restore();
    };
  }

  async function openPDFPrintDialog(url) {
    const frame = document.createElement('iframe');
    frame.className = 'print-pdf-frame';
    frame.title = '인쇄용 PDF';
    frame.tabIndex = -1;
    frame.setAttribute('aria-hidden', 'true');
    frame.inert = true;
    frame.src = url;
    pdfFrame = frame;
    await new Promise(resolve => {
      frame.addEventListener('load', resolve, { once: true });
      document.body.append(frame);
    });
    if (frame.contentDocument?.contentType !== 'application/pdf') {
      throw new Error('인쇄용 PDF를 불러올 수 없습니다.');
    }
  }

  async function downloadOriginalSizePDF(button) {
    const response = await fetch(button.dataset.printDownload);
    const unavailable = '원본 용지 크기의 PDF를 불러올 수 없습니다.';
    if (!response.ok) {
      const info = await response.json().catch(() => null);
      throw new Error(info?.error || unavailable);
    }
    const pdf = await response.blob();
    if (pdf.type !== 'application/pdf' || !pdf.size) throw new Error(unavailable);

    const url = URL.createObjectURL(pdf);
    const download = document.createElement('a');
    download.href = url;
    download.download = button.dataset.printFilename;
    download.hidden = true;
    document.body.append(download);
    download.click();
    download.remove();
    // Safari can start reading the download after click() returns.
    setTimeout(() => URL.revokeObjectURL(url), 30000);
  }

  async function outputDocument(button, trigger, restorePosition) {
    const download = button.dataset.printDownload;
    controls.forEach(button => { button.disabled = true; });
    message.textContent = download ? 'PDF를 준비하는 중입니다.' : '인쇄할 페이지를 준비하는 중입니다.';
    const restoreReader = keepReadingPosition(restorePosition, trigger);

    const output = document.createElement('div');
    output.className = 'print-document';
    output.setAttribute('aria-hidden', 'true');
    let rules;
    const cleanup = () => {
      window.removeEventListener('afterprint', cleanup);
      output.remove();
      rules?.remove();
      message.textContent = '';
      controls.forEach(button => { button.disabled = false; });
      restoreReader();
    };

    try {
      if (download) {
        await downloadOriginalSizePDF(button);
        cleanup();
        return;
      }

      const preview = new URL(button.dataset.printPreview, location.href);
      preview.searchParams.set('print', '1');
      const response = await fetch(preview);
      const info = await response.json().catch(() => null);
      if (!response.ok || !info?.pages || info.dimensions?.length !== info.pages) {
        throw new Error(info?.error || '문서의 인쇄 레이아웃을 불러올 수 없습니다.');
      }
      pdfFrame?.remove();
      pdfFrame = undefined;

      // Render every physical page of the chosen version outside the virtual reader.
      for (const [index, [width, height]] of info.dimensions.entries()) {
        const number = index + 1;
        if (!(Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0)) {
          throw new Error(`${number}쪽의 용지 크기를 읽을 수 없습니다.`);
        }
        const image = new Image();
        image.className = 'print-page';
        image.alt = '';
        const page = new URL(preview);
        page.pathname += `/${number}.png`;
        image.src = page.href;
        try {
          await image.decode();
        } catch {
          throw new Error(`${number}쪽을 렌더링할 수 없습니다.`);
        }
        if (!usesNativePDFPrint) output.append(image);
      }

      if (usesNativePDFPrint) {
        await openPDFPrintDialog(info.print_dialog_pdf);
        cleanup();
        return;
      }

      // The CSP allows only same-origin stylesheets, so page sizes cannot use an inline <style>.
      rules = document.createElement('link');
      rules.rel = 'stylesheet';
      rules.media = 'print';
      rules.dataset.printRules = '';
      const stylesheet = new URL(preview);
      stylesheet.pathname += '/print.css';
      rules.href = stylesheet.href;
      await new Promise((resolve, reject) => {
        rules.addEventListener('load', resolve, { once: true });
        rules.addEventListener('error', () => reject(new Error('인쇄 용지 설정을 불러올 수 없습니다.')), { once: true });
        document.head.append(rules);
      });
      document.body.append(output);
      window.addEventListener('afterprint', cleanup);
      window.print();
    } catch (error) {
      if (!download) {
        pdfFrame?.remove();
        pdfFrame = undefined;
      }
      cleanup();
      message.textContent = `${download ? 'PDF를 저장할 수 없습니다.' : '인쇄할 수 없습니다.'} ${error.message}`;
    }
  }

  for (const button of document.querySelectorAll('[aria-controls="print-dialog"]')) {
    button.addEventListener('click', () => { comparisonPosition = captureReadingPosition(); }, { capture: true });
  }

  for (const button of document.querySelectorAll('[data-print-preview], [data-print-download]')) {
    button.addEventListener('click', () => {
      const dialog = button.closest('dialog');
      const restorePosition = (dialog && comparisonPosition) || captureReadingPosition();
      const opener = dialog ? actionPositions.get(dialog)?.opener : button;
      const drawer = opener?.closest('.reader-more');
      dialog?.close();
      let trigger = opener || document.querySelector('.print-toolbar');
      if (drawer) {
        drawer.open = false;
        trigger = drawer.querySelector('summary');
        trigger.focus({ preventScroll: true });
      }
      outputDocument(button, trigger, restorePosition);
    });
  }
})();
