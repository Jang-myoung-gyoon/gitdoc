(() => {
  const controls = document.querySelectorAll('[data-print], [data-print-preview], [data-print-download]');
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

  async function outputDocument(button, trigger) {
    const download = button.dataset.printDownload;
    controls.forEach(button => { button.disabled = true; });
    message.textContent = download ? 'PDF를 준비하는 중입니다.' : '인쇄할 페이지를 준비하는 중입니다.';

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
      if (document.activeElement === document.body) trigger.focus({ preventScroll: true });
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

  for (const button of document.querySelectorAll('[data-print-preview], [data-print-download]')) {
    button.addEventListener('click', () => {
      const dialog = button.closest('dialog');
      const opener = dialog ? actionPositions.get(dialog)?.opener : button;
      const drawer = opener?.closest('.reader-more');
      dialog?.close();
      let trigger = opener || document.querySelector('.print-toolbar');
      if (drawer) {
        drawer.open = false;
        trigger = drawer.querySelector('summary');
        trigger.focus({ preventScroll: true });
      }
      outputDocument(button, trigger);
    });
  }
})();
