(() => {
  const controls = document.querySelectorAll('[data-print], [data-print-preview]');
  const message = document.querySelector('[data-print-message]');
  const usesNativePDFPrint = /Macintosh.*Version\/[\d.]+.*Safari\//.test(navigator.userAgent)
    && navigator.pdfViewerEnabled;
  // Safari's PDF plugin needs the frame through preview and saving.
  let pdfFrame;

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

  function offerOriginalSizePDF(url) {
    const originalPDF = new URL(url, location.href);
    originalPDF.searchParams.set('download', '1');
    const download = document.createElement('a');
    download.href = originalPDF.href;
    download.textContent = '원본 용지 크기로 PDF 저장';
    message.replaceChildren(download);
  }

  async function printPages(url, trigger) {
    controls.forEach(button => { button.disabled = true; });
    message.textContent = '인쇄할 페이지를 준비하는 중입니다.';
    pdfFrame?.remove();
    pdfFrame = undefined;

    const output = document.createElement('div');
    output.className = 'print-document';
    output.setAttribute('aria-hidden', 'true');
    let rules;
    const cleanup = () => {
      window.removeEventListener('afterprint', cleanup);
      output.remove();
      rules?.remove();
      controls.forEach(button => { button.disabled = false; });
      if (document.activeElement === document.body) trigger.focus({ preventScroll: true });
    };

    try {
      const preview = new URL(url, location.href);
      preview.searchParams.set('print', '1');
      const response = await fetch(preview);
      const info = await response.json().catch(() => null);
      if (!response.ok || !info?.pages || info.dimensions?.length !== info.pages) {
        throw new Error(info?.error || '문서의 인쇄 레이아웃을 불러올 수 없습니다.');
      }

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
        offerOriginalSizePDF(info.pdf);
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
      offerOriginalSizePDF(info.pdf);
      window.addEventListener('afterprint', cleanup);
      window.print();
    } catch (error) {
      pdfFrame?.remove();
      pdfFrame = undefined;
      cleanup();
      message.textContent = `인쇄할 수 없습니다. ${error.message}`;
    }
  }

  for (const button of document.querySelectorAll('[data-print-preview]')) {
    button.addEventListener('click', () => {
      const dialog = button.closest('dialog');
      const drawer = button.closest('.reader-more') || (dialog && document.querySelector('.reader-more[open]'));
      dialog?.close();
      let trigger = dialog ? document.querySelector('.print-toolbar') : button;
      if (drawer) {
        drawer.open = false;
        trigger = drawer.querySelector('summary');
        trigger.focus({ preventScroll: true });
      }
      printPages(button.dataset.printPreview, trigger);
    });
  }
})();
