(() => {
  const controls = document.querySelectorAll('[data-print], [data-print-preview]');
  const message = document.querySelector('[data-print-message]');
  const usesNativePDFPrint = /Macintosh.*Version\/[\d.]+.*Safari\//.test(navigator.userAgent)
    && navigator.pdfViewerEnabled;

  async function printPages(url, trigger) {
    controls.forEach(button => { button.disabled = true; });
    message.textContent = '인쇄할 페이지를 준비하는 중입니다.';

    const output = document.createElement('div');
    output.className = 'print-document';
    output.setAttribute('aria-hidden', 'true');
    let rules;
    let pdfFrame;

    const cleanup = () => {
      window.removeEventListener('afterprint', cleanup);
      output.remove();
      rules?.remove();
      pdfFrame?.remove();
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
        // Safari passes the PDF's first-page size to the system print preview.
        pdfFrame = document.createElement('iframe');
        pdfFrame.className = 'print-pdf-frame';
        pdfFrame.title = '인쇄용 PDF';
        pdfFrame.tabIndex = -1;
        pdfFrame.setAttribute('aria-hidden', 'true');
        pdfFrame.src = info.pdf;
        await new Promise(resolve => {
          pdfFrame.addEventListener('load', resolve, { once: true });
          document.body.append(pdfFrame);
        });
        if (pdfFrame.contentDocument?.contentType !== 'application/pdf') {
          throw new Error('인쇄용 PDF를 불러올 수 없습니다.');
        }
        // Let the PDF frame finish its load event before calling Safari's synchronous print operation.
        await new Promise(resolve => setTimeout(resolve, 0));
        message.textContent = '';
        pdfFrame.contentWindow.print();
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
      message.textContent = '';
      window.addEventListener('afterprint', cleanup);
      window.print();
    } catch (error) {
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
