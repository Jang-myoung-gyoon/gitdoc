(() => {
  const controls = document.querySelectorAll('[data-print], [data-print-preview]');
  const message = document.querySelector('[data-print-message]');

  async function printPages(url, trigger) {
    controls.forEach(button => { button.disabled = true; });
    message.textContent = '인쇄할 페이지를 준비하는 중입니다.';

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

      // A plain <style> with an unnamed @page keeps the sheet size in WebKit,
      // which ignores named pages and constructed print rules.
      const pageRules = [];
      const sizes = new Map();
      // Render every physical page of the chosen version outside the virtual reader.
      for (const [index, [width, height]] of info.dimensions.entries()) {
        const number = index + 1;
        if (!(Number.isFinite(width) && width > 0 && Number.isFinite(height) && height > 0)) {
          throw new Error(`${number}쪽의 용지 크기를 읽을 수 없습니다.`);
        }
        const size = `${width}pt ${height}pt`;
        if (!sizes.has(size)) {
          const name = `gitdoc-print-${sizes.size}`;
          if (!sizes.size) pageRules.push(`@page { size: ${size}; margin: 0; }`);
          pageRules.push(`@page ${name} { size: ${size}; margin: 0; }`);
          sizes.set(size, name);
        }
        const image = new Image();
        image.className = 'print-page';
        image.alt = '';
        image.style.setProperty('page', sizes.get(size));
        image.style.width = `${width}pt`;
        image.style.height = `${height}pt`;
        const page = new URL(preview);
        page.pathname += `/${number}.png`;
        image.src = page.href;
        try {
          await image.decode();
        } catch {
          throw new Error(`${number}쪽을 렌더링할 수 없습니다.`);
        }
        output.append(image);
      }

      rules = document.createElement('style');
      rules.media = 'print';
      rules.dataset.printRules = '';
      rules.textContent = pageRules.join('\n');
      document.head.append(rules);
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
