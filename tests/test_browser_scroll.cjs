/* End-to-end scroll ownership checks using actual GitDoc PDF, XLSX and HWP routes. */
const assert = require('node:assert/strict');
const {spawn, execFileSync} = require('node:child_process');
const {copyFileSync, mkdtempSync, readFileSync, rmSync, writeFileSync, unlinkSync} = require('node:fs');
const {tmpdir} = require('node:os');
const {delimiter, dirname, join, resolve} = require('node:path');
const {createInterface} = require('node:readline');
const {chromium} = require('playwright');

const installedInput = process.argv[2] === '--installed-print' ? process.argv[3] : undefined;
const fixtures = installedInput ? dirname(resolve(installedInput)) : mkdtempSync(join(tmpdir(), 'gitdoc-browser-scroll-'));
const fixtureScript = join(__dirname, 'browser_scroll_fixtures.py');
const sizes = [[1440, 900], [1280, 720], [1024, 600], [390, 844], [320, 568], [640, 420]];
const scope = '[data-paper-scroll], [data-sheet-scroll]';

async function readPosition(page, comparison) {
  return page.evaluate(({scope, comparison}) => {
    const owner = document.querySelector(scope);
    const outer = document.scrollingElement;
    const toolbar = document.querySelector('.reader-controls');
    const rect = toolbar.getBoundingClientRect().toJSON();
    const viewport = visualViewport;
    const visibleWidth = Math.max(0, Math.min(owner.getBoundingClientRect().left + owner.clientWidth,
      viewport.offsetLeft + viewport.width) - Math.max(owner.getBoundingClientRect().left, viewport.offsetLeft));
    const visibleHeight = Math.max(0, Math.min(owner.getBoundingClientRect().top + owner.clientHeight,
      viewport.offsetTop + viewport.height) - Math.max(owner.getBoundingClientRect().top, viewport.offsetTop));
    const scrollers = Array.from(document.querySelectorAll('body *')).filter(node => {
      if (!node.getClientRects().length) return false;
      const css = getComputedStyle(node);
      return (/auto|scroll/.test(css.overflowY) && node.scrollHeight > node.clientHeight + 1) ||
        (/auto|scroll/.test(css.overflowX) && node.scrollWidth > node.clientWidth + 1);
    }).map(node => node.className);
    const cells = comparison && owner.matches('[data-sheet-scroll]') ?
      Array.from(owner.querySelectorAll('[data-workbook]'), panel => {
        const first = panel.querySelector('[data-address="D6"]').getBoundingClientRect();
        const bounds = panel.getBoundingClientRect();
        return [Math.round(first.x - bounds.x), Math.round(first.y), Math.round(bounds.x)];
      }) : null;
    const identity = Array.from(toolbar.querySelectorAll('.reader-identity > *'), node => {
      const bounds = node.getBoundingClientRect();
      return [bounds.width, bounds.top, bounds.bottom, node.scrollWidth, node.textContent.trim()];
    });
    const pageNumber = document.querySelector('[data-page]')?.valueAsNumber;
    const paper = Array.from(owner.querySelectorAll(`[data-page-number="${pageNumber}"] .viewer-sheet`), node =>
      node.getBoundingClientRect().top - owner.getBoundingClientRect().top);
    return {owner: [owner.scrollLeft, owner.scrollTop], window: [scrollX, scrollY],
      body: [document.body.scrollLeft, document.body.scrollTop],
      outer: [outer.scrollWidth - outer.clientWidth, outer.scrollHeight - outer.clientHeight],
      toolbar: [rect.x, rect.y, rect.width, rect.height], scrollers, cells, identity, pageNumber, paper,
      ratio: visibleWidth * visibleHeight / (viewport.width * viewport.height)};
  }, {scope, comparison});
}

function stable(before, after) {
  assert.deepEqual(after.window, [0, 0]);
  assert.deepEqual(after.body, [0, 0]);
  assert.deepEqual(after.outer, [0, 0]);
  assert.deepEqual(after.toolbar, before.toolbar);
  assert.deepEqual(after.scrollers, before.scrollers);
}

async function readyPage(page) {
  await page.locator('.paper-row img, .sheet-table').first().waitFor();
}

async function renderedHangulPage(page, number, sides) {
  await page.waitForFunction(({number, sides}) => {
    const images = Array.from(document.querySelectorAll(`.paper-row[data-page-number="${number}"] img`));
    return images.length === sides && images.every(image => image.complete && image.naturalWidth > 0);
  }, {number, sides}, {timeout: 20000});
  const visibleInk = await page.locator(`.paper-row[data-page-number="${number}"] img`).evaluateAll(images =>
    images.every(image => {
      const canvas = document.createElement('canvas');
      canvas.width = 160;
      canvas.height = 226;
      const context = canvas.getContext('2d');
      context.drawImage(image, 0, 0, canvas.width, canvas.height);
      const data = context.getImageData(0, 0, canvas.width, canvas.height).data;
      return data.some((opacity, index) => index % 4 === 3 && opacity > 220 && data[index - 1] < 180);
    }));
  assert.ok(visibleInk, `Rendered HWP page ${number} should contain visible text`);
}

async function checkWheel(page, url, compare, width, height, hwp) {
  await page.setViewportSize({width, height});
  await page.goto(url);
  if (hwp) {
    await renderedHangulPage(page, 1, compare ? 2 : 1);
    assert.equal(await page.locator('.paper-row').count(), hwp.pages);
  } else {
    await readyPage(page);
  }
  const before = await readPosition(page, compare);
  assert.ok(before.ratio >= .9, width + 'x' + height + ' coverage ' + before.ratio);
  assert.equal(before.scrollers.length, 1, JSON.stringify(before));
  assert.deepEqual(before.outer, [0, 0]);
  assert.ok(before.toolbar[3] <= 36);
  assert.equal(before.identity.length, 4);
  assert.ok(before.identity.every(part => part[0] > 0 && part[1] >= 0 && part[2] <= before.toolbar[3]),
    width + 'x' + height + ' toolbar geometry: ' + JSON.stringify(before.identity));
  assert.match(before.identity[1][4], compare ? /v1\.0\.0.*→/ : /확정본\s+v1\.0\.0/);
  assert.equal(before.identity[2][4], 'main');
  if (hwp) {
    assert.equal(before.identity[0][4], hwp.title);
    assert.equal(before.identity[3][4], hwp.filenames[Number(compare)]);
    if (!compare && width === 1440 && process.env.GITDOC_BROWSER_SCREENSHOTS) {
      await page.screenshot({path: join(process.env.GITDOC_BROWSER_SCREENSHOTS, 'gitdoc-hwp-reader-desktop.png')});
    }
  }
  if (width <= 390) {
    assert.ok(before.identity[0][3] > before.identity[0][0]);
    assert.ok(before.identity[3][3] > before.identity[3][0]);
  }
  assert.ok(await page.locator('.reader-more summary').isVisible());
  assert.ok(await page.locator('.reader-more summary').evaluate(button =>
    button.getBoundingClientRect().right <= visualViewport.width));
  await page.mouse.move(width * (compare ? .75 : .5), height * .55);
  await page.mouse.wheel(0, 420);
  await page.waitForFunction(selector => document.querySelector(selector).scrollTop > 0, scope);
  const middle = await readPosition(page, compare);
  stable(before, middle);
  assert.ok(middle.owner[1] > before.owner[1]);
  // Even at the end of the document, the next wheel gesture cannot move the app shell.
  await page.mouse.wheel(0, 30000);
  await page.waitForFunction(selector => {
    const node = document.querySelector(selector);
    return node.scrollTop + node.clientHeight >= node.scrollHeight - 2;
  }, scope);
  if (hwp) await renderedHangulPage(page, hwp.pages, compare ? 2 : 1);
  await page.mouse.wheel(0, 500);
  stable(before, await readPosition(page, compare));

  const owner = page.locator(scope);
  await owner.focus();
  await page.keyboard.press('Home');
  await page.waitForFunction(selector => document.querySelector(selector).scrollTop === 0, scope);
  await page.keyboard.press('PageDown');
  await page.waitForFunction(selector => document.querySelector(selector).scrollTop > 0, scope);
  stable(before, await readPosition(page, compare));
  const more = page.locator('.reader-more summary');
  await more.click();
  stable(before, await readPosition(page, compare));
  const details = await page.locator('.reader-details').textContent();
  assert.ok(details.includes(before.identity[0][4]) && details.includes(before.identity[3][4]));
  if (width === 640 && height === 420 && compare && hwp) {
    const print = page.getByRole('button', {name: '인쇄', exact: true});
    await more.focus();
    await page.keyboard.press('Tab');
    assert.ok(await print.evaluate(button => button === document.activeElement));
    await page.keyboard.press('Enter');
    const dialog = page.getByRole('dialog', {name: '인쇄할 버전 선택'});
    await dialog.waitFor();
    await page.keyboard.press('Escape');
    await dialog.waitFor({state: 'hidden'});
    stable(before, await readPosition(page, compare));
  }
  return before.ratio;
}

async function checkPrinting(context, config, evidence) {
  const page = await context.newPage();
  page.setDefaultTimeout(15000);
  await page.addInitScript(() => {
    window.printCalls = 0;
    window.cspViolations = [];
    document.addEventListener('securitypolicyviolation', event => {
      // Other viewer scripts are outside this check; only stylesheet blocking breaks the print layout.
      if (event.violatedDirective === 'style-src-elem') window.cspViolations.push(event.blockedURI);
    });
    window.print = () => { window.printCalls++; };
  });
  const print = page.getByRole('button', {name: '인쇄', exact: true});
  const more = page.locator('.reader-more > summary[aria-label="더보기"]');
  const saveLabel = '원본 용지 크기로 PDF 저장';
  const paperHelp = page.locator('#print-paper-help');
  const paperHelpText = /시스템 인쇄창에서 출력하거나 PDF를 저장하면 선택한 용지, 방향과 배율에 따라 본문 위치와 여백이 달라질 수 있습니다.*크기, 방향과 여백/;
  const status = page.locator('[data-print-message]');
  const printing = config.printing;

  async function scrollToPageFour() {
    await page.locator('[data-page]').fill('4');
    await page.locator('[data-page]').press('Enter');
    await page.locator('.paper-row[data-page-number="4"] img').first().waitFor();
    await page.locator('[data-paper-scroll]').evaluate(node => { node.scrollTop += 100; });
    assert.equal(await page.locator('.paper-row[data-page-number="8"] img').count(), 0);
  }

  async function saveOriginalPDF(button, versionUrl) {
    const opened = new URL(versionUrl);
    const version = opened.searchParams.get('version');
    const url = new URL(`${opened.pathname}/versions/${version}/preview/export.pdf?print=1&download=1`, opened);
    // Saving closes the overflow menu or version dialog, hiding this button.
    const filename = await button.getAttribute('data-print-filename');
    const [download, response] = await Promise.all([
      page.waitForEvent('download'),
      page.waitForResponse(response => response.url() === url.href),
      button.click(),
    ]);
    assert.ok(response.ok());
    assert.equal(download.suggestedFilename(), filename);
    await download.saveAs(join(fixtures, 'original-size.pdf'));
    assert.equal(await page.evaluate(() => window.printCalls), 0);
  }

  async function capture(type, versionUrl, before, comparison, pages, markerVersion = 'B') {
    await page.waitForFunction(() => window.printCalls === 1, null, {timeout: 90000});
    const opened = new URL(versionUrl);
    const preview = opened.pathname + '/versions/' + opened.searchParams.get('version') + '/preview';
    const expected = await page.evaluate(async ({preview, type}) => {
      const url = new URL(preview, location.href);
      url.searchParams.set('print', '1');
      const response = await fetch(url);
      if (!response.ok) throw Error(await response.text());
      const { dimensions, requires_poppler, print_dialog_pdf } = await response.json();
      if (type === 'pdf' && requires_poppler) {
        throw Error('The synthetic PDF should render without Poppler.');
      }
      const pages = Array.from(document.querySelectorAll('.print-document img'));
      const references = await Promise.all(pages.map(async (image, index) => {
        const source = new URL(url);
        source.pathname += '/' + (index + 1) + '.png';
        if (image.src !== source.href || !image.complete || !image.naturalWidth) {
          throw Error('Print page is incomplete, out of order, or uses the wrong version: ' + image.src);
        }
        return Array.from(new Uint8Array(await (await fetch(source)).arrayBuffer()));
      }));
      return {dimensions, references, dialog: print_dialog_pdf};
    }, {preview, type});
    assert.equal(expected.dimensions.length, pages);
    assert.equal(expected.references.length, pages);
    // WebKit ignores named pages, so the first sheet size must also be the default @page.
    const sheetSize = await page.evaluate(() => {
      const sheet = document.querySelector('link[data-print-rules]')?.sheet;
      const rule = Array.from(sheet?.cssRules || []).find(rule => rule instanceof CSSPageRule && !rule.selectorText);
      return (rule?.style.getPropertyValue('size') || '').split(/\s+/).map(value => parseFloat(value));
    });
    assert.deepEqual(await page.evaluate(() => window.cspViolations), []);
    assert.equal(sheetSize.length, 2, 'Missing default @page sheet size');
    sheetSize.forEach((value, i) => assert.ok(Math.abs(value - expected.dimensions[0][i]) < 0.01,
      `Default @page size ${sheetSize} differs from ${expected.dimensions[0]}`));
    writeFileSync(join(fixtures, 'expected.json'), JSON.stringify(expected.dimensions));
    expected.references.forEach((image, i) => writeFileSync(join(fixtures, `expected-${i + 1}.png`), Buffer.from(image)));
    try {
      // Save the PDF that Safari's print dialog receives. The dialog itself is checked in the Safari QA cases.
      assert.equal(expected.dialog, preview + '/print-dialog.pdf');
      const dialog = await page.request.get(new URL(expected.dialog, opened).href);
      assert.equal(dialog.status(), 200, 'Print dialog PDF request failed');
      assert.match(dialog.headers()['content-type'], /^application\/pdf/);
      writeFileSync(join(fixtures, 'print-dialog.pdf'), await dialog.body());
      // This exercises the CSS layout at its requested page sizes. Native Safari QA uses the dialog's selected paper.
      await page.pdf({path: join(fixtures, 'printed.pdf'), preferCSSPageSize: true});
      const arguments_ = [fixtureScript, fixtures, 'verify-print', type, markerVersion];
      if (evidence) {
        arguments_.unshift('-E', '-s', '-B', '-c',
          'import os, runpy, sys; sys.path.insert(0, os.environ["GITDOC_PRINT_ENGINE"]); ' +
          'sys.argv.pop(0); runpy.run_path(sys.argv[0], run_name="__main__")');
      }
      const env = evidence ? process.env : {...process.env,
        PYTHONPATH: [process.env.PYTHONPATH, process.cwd()].filter(Boolean).join(delimiter)};
      execFileSync(process.env.PYTHON || 'python3', arguments_, {stdio: 'inherit', env});
      if (evidence) {
        const label = `${type}-${markerVersion.toLowerCase()}-${comparison ? 'comparison' : 'viewer'}`;
        copyFileSync(join(fixtures, 'original-size.pdf'), join(evidence, `${label}-original.pdf`));
        copyFileSync(join(fixtures, 'printed.pdf'), join(evidence, `${label}-chromium.pdf`));
        copyFileSync(join(fixtures, 'print-dialog.pdf'), join(evidence, `${label}-print-dialog.pdf`));
      }
    } finally {
      unlinkSync(join(fixtures, 'original-size.pdf'));
      rmSync(join(fixtures, 'print-dialog.pdf'), {force: true});
    }
    // Finish the intercepted dialog the same way the browser does on cancellation.
    await page.evaluate(selector => {
      const scroller = document.querySelector(selector);
      if (scroller.matches('[data-paper-scroll]')) scroller.scrollTop += 16;
      window.dispatchEvent(new Event('afterprint'));
      // The browser can adjust the scroll offset after the print event as well.
      if (scroller.matches('[data-paper-scroll]')) scroller.scrollTop -= 3;
    }, scope);
    await page.waitForFunction(({selector, offset}) => document.querySelector(selector).scrollTop === offset,
      {selector: scope, offset: before.owner[1]});
    assert.equal(await page.locator('.print-document').count(), 0);
    assert.equal(await page.locator('[data-print-rules]').count(), 0);
    assert.equal(await page.evaluate(() => window.printCalls), 1);
    assert.equal(await status.textContent(), '');
    const trigger = page.viewportSize().width <= 700 ? more : print;
    assert.ok(await trigger.evaluate(node => node === document.activeElement));
    const after = await readPosition(page, comparison);
    stable(before, after);
    assert.deepEqual(after.owner, before.owner);
    assert.equal(after.pageNumber, before.pageNumber);
    assert.deepEqual(after.paper, before.paper);
  }

  try {
    await page.setViewportSize({width: 1280, height: 720});
    await page.goto(config.origin + printing.switch[0]);
    await readyPage(page);
    assert.equal(await page.locator('.paper-row').count(), 1);
    const revised = config.origin + printing.switch[2];
    await page.getByRole('button', {name: '버전 이력', exact: true}).click();
    const revisedURL = new URL(revised);
    const history = page.getByRole('dialog', {name: '버전 이력', exact: true});
    await Promise.all([
      page.waitForURL(url => url.pathname === revisedURL.pathname &&
        url.searchParams.get('version') === revisedURL.searchParams.get('version')),
      history.getByRole('link', {name: /^문서 보기/}).click(),
    ]);
    await readyPage(page);
    assert.equal(await page.locator('.paper-row').count(), 2);
    assert.equal(await page.evaluate(() => window.printCalls), 0);
    const beforeSwitchPrint = await readPosition(page, false);
    await more.click();
    await saveOriginalPDF(page.getByRole('button', {name: saveLabel, exact: true}), revised);
    await print.click();
    await capture('switch', revised, beforeSwitchPrint, false, 2);

    for (const [type, width, height] of [['pdf', 1280, 720], ['hwp', 375, 844], ['xlsx', 1280, 720]]) {
      await page.setViewportSize({width, height});
      await page.goto(config.origin + printing[type][0]);
      await readyPage(page);
      assert.equal(await page.evaluate(() => window.printCalls), 0);
      const versionUrl = config.origin + printing[type][2];
      await page.goto(versionUrl);
      await readyPage(page);
      assert.equal(await page.evaluate(() => window.printCalls), 0);
      if (type !== 'xlsx') await scrollToPageFour();
      const before = await readPosition(page, false);
      assert.ok(before.ratio >= .9);
      assert.equal(before.scrollers.length, 1);
      await more.click();
      assert.ok(await paperHelp.isVisible());
      assert.match(await paperHelp.textContent(), paperHelpText);
      assert.equal(await print.getAttribute('aria-describedby'), 'print-paper-help');
      await saveOriginalPDF(page.getByRole('button', {name: saveLabel, exact: true}), versionUrl);
      assert.deepEqual((await readPosition(page, false)).owner, before.owner);
      if (width < 570) {
        await more.focus();
        await page.keyboard.press('Enter');
        await page.keyboard.press('Tab');
        assert.equal(await print.evaluate(button => button === document.activeElement), true);
        await page.keyboard.press('Enter');
      } else {
        await print.click();
      }
      await capture(type, versionUrl, before, false, type === 'xlsx' ? 2 : 8);
      console.log(`${type.toUpperCase()} print checked at ${width}×${height}`);
    }

    for (const index of [0, 1]) {
      const narrow = index === 1;
      await page.setViewportSize(narrow ? {width: 375, height: 844} : {width: 1280, height: 720});
      await page.goto(config.origin + printing.pdf[1]);
      await readyPage(page);
      await scrollToPageFour();
      const before = await readPosition(page, true);
      assert.equal(before.pageNumber, 4);
      const versions = page.locator('[data-version-label]');
      const versionUrl = config.origin + printing.pdf[index === 0 ? 0 : 2];
      await more.press('Enter');
      if (narrow) {
        await page.keyboard.press('Tab');
        assert.ok(await print.evaluate(node => node === document.activeElement));
        await page.keyboard.press('Enter');
      } else {
        await print.click();
      }
      const dialog = page.getByRole('dialog', {name: '인쇄할 버전 선택'});
      const comparisonHelp = dialog.locator('#print-paper-help');
      assert.ok(await comparisonHelp.isVisible());
      assert.match(await comparisonHelp.textContent(), paperHelpText);
      const groups = [];
      for (const [side, role] of ['기준본', '수정본'].entries()) {
        const label = await versions.nth(side).getAttribute('data-version-label');
        const group = dialog.getByRole('group', {name: `${role} · main · ${label}`, exact: true});
        const versionPrint = group.getByRole('button', {name: `${role} · main · ${label} 인쇄`, exact: true});
        assert.ok(await versionPrint.isVisible());
        assert.equal(await versionPrint.getAttribute('aria-describedby'), 'print-paper-help');
        assert.ok(await group.getByRole('button', {name: `${saveLabel} · ${role} · main · ${label}`, exact: true}).isVisible());
        groups.push(group);
      }
      assert.equal(await page.evaluate(() => window.printCalls), 0);
      await saveOriginalPDF(groups[index].getByRole('button', {name: new RegExp(saveLabel)}), versionUrl);
      assert.equal(await more.evaluate(node => node.parentElement.open), !narrow);
      if (narrow) await more.press('Enter');
      await print.click();
      await groups[index].getByRole('button', {name: /인쇄$/}).click();
      await capture('pdf', versionUrl, before, true, 8, index === 0 ? 'A' : 'B');
      assert.equal(await more.evaluate(node => node.parentElement.open), !narrow);
      await page.mouse.move(page.viewportSize().width / 2, page.viewportSize().height * .6);
      await page.mouse.wheel(0, 120);
      await page.waitForFunction(top => document.querySelector('[data-paper-scroll]').scrollTop > top, before.owner[1]);
    }

    await page.setViewportSize({width: 1280, height: 720});
    await page.goto(config.origin + printing.unsupported);
    await print.click();
    await status.getByText(/지원하지 않습니다/).waitFor();
    assert.equal(await page.evaluate(() => window.printCalls), 0);
    assert.equal(await print.isEnabled(), true);
    await more.click();
    await page.getByRole('button', {name: saveLabel, exact: true}).click();
    await status.getByText(/PDF를 저장할 수 없습니다.*지원하지 않습니다/).waitFor();
    assert.equal(await page.evaluate(() => window.printCalls), 0);

    const failsOnPageSix = url => url.pathname.endsWith('/preview/6.png') && url.searchParams.get('print') === '1';
    await page.route(failsOnPageSix, route => route.fulfill({status: 422}));
    await page.goto(config.origin + printing.pdf[2]);
    await readyPage(page);
    await scrollToPageFour();
    const beforeFailure = await readPosition(page, false);
    await print.click();
    await status.getByText(/6쪽을 렌더링할 수 없습니다/).waitFor();
    assert.equal(await page.evaluate(() => window.printCalls), 0);
    assert.equal(await page.locator('.print-document').count(), 0);
    assert.equal(await print.isEnabled(), true);
    assert.deepEqual((await readPosition(page, false)).owner, beforeFailure.owner);
    await page.unroute(failsOnPageSix);

    const printStyles = url => url.pathname.endsWith('/preview/print.css');
    await page.route(printStyles, route => route.abort());
    await print.click();
    await status.getByText(/인쇄 용지 설정을 불러올 수 없습니다/).waitFor();
    assert.equal(await page.evaluate(() => window.printCalls), 0);
    assert.equal(await page.locator('.print-document, [data-print-rules]').count(), 0);
    await page.unroute(printStyles);
    const originalExport = url => url.pathname.endsWith('/preview/export.pdf') && url.searchParams.get('download') === '1';
    await page.route(originalExport, route => route.fulfill({status: 422, json: {error: 'PDF 생성 실패'}}));
    await more.click();
    await page.getByRole('button', {name: saveLabel, exact: true}).click();
    await status.getByText(/PDF를 저장할 수 없습니다.*PDF 생성 실패/).waitFor();
    assert.equal(await page.evaluate(() => window.printCalls), 0);
    assert.ok(await more.evaluate(node => node === document.activeElement));
    stable(beforeFailure, await readPosition(page, false));
    await page.unroute(originalExport);
    await more.click();
    await page.evaluate(() => {
      // Reproduce a focus and scroll change during the programmatic download click.
      function onDownload(event) {
        if (!event.target.matches('a[download][hidden]')) return;
        document.removeEventListener('click', onDownload);
        document.activeElement.blur();
        document.querySelector('[data-paper-scroll]').scrollTop += 20;
      }
      document.addEventListener('click', onDownload);
    });
    await saveOriginalPDF(page.getByRole('button', {name: saveLabel, exact: true}), config.origin + printing.pdf[2]);
    assert.ok(await more.evaluate(node => node === document.activeElement));
    assert.deepEqual((await readPosition(page, false)).owner, beforeFailure.owner);
    await print.click();
    await capture('pdf', config.origin + printing.pdf[2], beforeFailure, false, 8);
    console.log('Print pagination, version selection, mobile keyboard, browser PDF output, and recovery passed.');
  } finally {
    await page.close();
  }
}

async function run(config) {
  const browser = await chromium.launch();
  try {
    const ctx = await browser.newContext({permissions: ['clipboard-read', 'clipboard-write']});
    await checkPrinting(ctx, config);
    const page = await ctx.newPage();
    page.setDefaultTimeout(6500);
    for (const [width, height] of sizes) {
      const ratios = [];
      for (const type of ['pdf', 'xlsx', 'hwp']) {
        for (const [index, route] of config.routes[type].entries()) {
          const result = await checkWheel(page, config.origin + route, index === 1, width, height,
            type === 'hwp' ? config.hwp : undefined);
          ratios.push((result * 100).toFixed(2) + '%');
        }
      }
      console.log(width + 'x' + height + ': PDF, PDF compare, XLSX, XLSX compare, HWP, HWP compare ' + ratios.join(', '));
    }

    // Both compared sheets use the same vertical and horizontal position.
    await page.setViewportSize({width: 390, height: 844});
    await page.goto(config.origin + config.routes.xlsx[1]);
    await readyPage(page);
    const atStart = await readPosition(page, true);
    await page.mouse.move(285, 300);
    await page.mouse.wheel(220, 190);
    await page.waitForFunction(selector => document.querySelector(selector).scrollLeft > 100, scope);
    await page.waitForFunction(() => parseFloat(document.querySelector('.sheet-panes').style.getPropertyValue('--sheet-offset')) > 100);
    const shifted = await readPosition(page, true);
    assert.equal(shifted.cells[0][0], shifted.cells[1][0]);
    assert.equal(shifted.cells[0][1], shifted.cells[1][1]);
    assert.ok(shifted.cells[0][0] < atStart.cells[0][0]);
    assert.deepEqual(shifted.cells.map(row => row[2]), atStart.cells.map(row => row[2]));
    await page.locator('[data-sheet-tabs]').selectOption('Summary');
    await page.locator('[data-cell-form] input').fill('D26');
    await page.locator('[data-cell-form] button').click();
    await page.locator('.selected-cell[data-address="D26"]').first().waitFor();
    await page.locator('.reader-more summary').click();
    await page.locator('[data-edit-location]').click();
    const clipboard = await page.evaluate(() => navigator.clipboard.readText());
    assert.equal(JSON.parse(clipboard).cell, 'D26');
    await page.keyboard.press('Escape');
    await page.locator('[aria-controls="history-dialog"]').click();
    await page.locator('#history-dialog[open]').waitFor();
    await page.keyboard.press('Escape');

    await page.goto(config.origin + config.routes.pdf[1]);
    await readyPage(page);
    const fullscreen = page.getByRole('button', {name: '전체 화면', exact: true});
    const exitFullscreen = page.getByRole('button', {name: '전체 화면 종료', exact: true});
    await page.locator('.reader-more summary').click();
    await fullscreen.click();
    await page.waitForFunction(() => document.fullscreenElement === document.documentElement);
    await page.getByRole('button', {name: '버전 이력'}).click();
    await page.locator('#history-dialog[open]').waitFor();
    await page.getByRole('dialog', {name: '버전 이력'}).getByRole('button', {name: '닫기'}).click();
    await page.locator('.reader-more summary').click();
    await exitFullscreen.click();
    await page.waitForFunction(() => document.fullscreenElement === null);
    await page.locator('[data-page]').fill('5');
    await page.locator('[data-page]').press('Enter');
    await page.waitForFunction(() => document.querySelector('[data-paper-scroll]').scrollTop > 0);
    await page.locator('[data-zoom]').selectOption('125');
    await page.locator('[data-next-change]').click();
    await page.locator('.reader-more summary').click();
    await page.locator('[aria-controls="changes-dialog"]').click();
    await page.locator('#changes-dialog[open]').waitFor();
    await page.keyboard.press('Escape');

    // The text moved to page 2 remains outside both navigation and the overlay.
    await page.goto(config.origin + config.routes.reflow);
    await readyPage(page);
    const reflow = page.locator('.paper-row[data-page-number="1"]');
    await reflow.locator('.viewer-overlay:visible').waitFor();
    assert.equal(await reflow.locator('.viewer-overlay:visible').count(), 1);
    for (const [direction, order, text] of [['next', 1, 'ADD1'], ['next', 2, 'ADD2'], ['previous', 1, 'ADD1']]) {
      await page.locator(`[data-${direction}-change]`).click();
      await page.waitForFunction(order => document.querySelector('[data-change-position]').textContent ===
        `이 페이지의 변경 ${order} / 2`, order);
      await page.locator('.reader-more summary').click();
      await page.locator('[data-edit-location]').click();
      await page.waitForFunction(() => document.querySelector('[data-edit-location]').textContent === '위치 복사됨');
      const location = JSON.parse(await page.evaluate(() => navigator.clipboard.readText()));
      assert.equal(location.selected_text, text);
      assert.equal(location.comparison_side, 'target');
      assert.equal(location.page, 1);
      assert.equal(location.end.offset_utf16 - location.start.offset_utf16, text.length);
      await page.locator('.reader-more summary').click();
    }
    await page.locator('[data-page]').fill('2');
    await page.locator('[data-page]').press('Enter');
    await page.locator('.paper-row[data-page-number="2"] img').waitFor();
    assert.equal(await page.locator('.paper-row[data-page-number="2"] .viewer-overlay:visible').count(), 0);

    const phone = await browser.newContext({viewport: {width: 390, height: 844}, isMobile: true, hasTouch: true});
    const mobile = await phone.newPage();
    const touch = await phone.newCDPSession(mobile);
    for (const type of ['pdf', 'hwp']) {
      const mobileReply = await mobile.goto(config.origin + config.routes[type][0]);
      assert.match(mobileReply.headers()['content-security-policy'], /frame-ancestors 'none'/);
      assert.equal(await mobile.locator('iframe').count(), 0);
      if (type === 'hwp') await renderedHangulPage(mobile, 1, 1);
      else await readyPage(mobile);
      const beforeTouch = await readPosition(mobile, false);
      assert.ok(beforeTouch.ratio >= .9);
      assert.equal(beforeTouch.scrollers.length, 1);
      assert.equal(beforeTouch.owner[1], 0);
      await touch.send('Input.dispatchTouchEvent', {type: 'touchStart', touchPoints: [{x: 191, y: 642}]});
      for (const y of [605, 545, 488, 402, 290]) {
        await touch.send('Input.dispatchTouchEvent', {type: 'touchMove', touchPoints: [{x: 191, y}]});
      }
      await touch.send('Input.dispatchTouchEvent', {type: 'touchEnd', touchPoints: []});
      await mobile.waitForFunction(selector => document.querySelector(selector).scrollTop > 0, scope);
      if (type === 'hwp') {
        await renderedHangulPage(mobile, 2, 1);
        if (process.env.GITDOC_BROWSER_SCREENSHOTS) {
          await mobile.screenshot({path: join(process.env.GITDOC_BROWSER_SCREENSHOTS, 'gitdoc-hwp-reader-mobile.png')});
        }
        console.log('HWP touch at 390x844: ' + (beforeTouch.ratio * 100).toFixed(2) + '%');
      }
      stable(beforeTouch, await readPosition(mobile, false));
    }
    await page.setViewportSize({width: 390, height: 180});
    await page.goto(config.origin + config.routes.hwp[1]);
    await renderedHangulPage(page, 1, 2);
    const beforeMenu = await readPosition(page, true);
    const menu = page.locator('.reader-more');
    const popup = menu.locator('.reader-popover');
    await menu.locator('summary').click();
    assert.ok(await popup.evaluate(node => node.getBoundingClientRect().bottom <= innerHeight &&
      node.scrollHeight > node.clientHeight));
    await popup.hover();
    await page.mouse.wheel(0, 500);
    await page.waitForFunction(() => document.querySelector('.reader-popover').scrollTop > 0);
    const withMenu = await readPosition(page, true);
    assert.deepEqual(withMenu.owner, beforeMenu.owner);
    assert.deepEqual(withMenu.window, beforeMenu.window);
    assert.deepEqual(withMenu.outer, beforeMenu.outer);
    assert.deepEqual(withMenu.toolbar, beforeMenu.toolbar);
    await page.keyboard.press('Escape');
    assert.equal(await menu.evaluate(node => node.open), false);
    stable(beforeMenu, await readPosition(page, true));

    await page.setViewportSize({width: 1120, height: 710});
    await page.getByRole('link', {name: '문서함', exact: true}).click();
    await page.getByRole('button', {name: '검토 필요 켜기'}).click();
    await page.getByText('수정안 검토 켜짐').waitFor();
    await page.goto(config.origin + config.routes.xlsx[0]);
    const workbook = page.locator('[data-workbook]');
    await fullscreen.click();
    await page.waitForFunction(() => document.fullscreenElement === document.documentElement);
    await exitFullscreen.click();
    await page.waitForFunction(() => document.fullscreenElement === null);
    await workbook.locator('[data-address="B2"]').click();
    await workbook.locator('[data-address="C3"]').click({modifiers: ['Shift']});
    assert.equal(await workbook.locator('.range-cell').count(), 4);
    await page.keyboard.press('Shift+ArrowDown');
    assert.equal(await workbook.locator('.range-cell').count(), 6);
    await page.keyboard.press('Shift+ArrowUp');
    const clip = await page.locator('[data-sheet-scroll]').evaluate(node => {
      const data = new DataTransfer();
      node.dispatchEvent(new ClipboardEvent('copy', {clipboardData: data, bubbles: true, cancelable: true}));
      return data.getData('text/plain');
    });
    assert.equal(clip, '2:2\t2:3\n3:2\t3:3');
    await page.getByRole('button', {name: '셀 범위 편집'}).click();
    const edit = page.getByRole('dialog', {name: '셀 범위 편집'});
    await edit.getByRole('button', {name: '선택 범위 비우기'}).click();
    assert.equal(await edit.getByLabel('셀 값').inputValue(), '\t\n\t');
    await page.keyboard.press('Escape');
    await page.locator('[data-sheet-scroll]').evaluate(node => {
      node.focus();
      const data = new DataTransfer();
      data.setData('text/plain', 'changed\t2:3\n3:2\tupdated');
      node.dispatchEvent(new ClipboardEvent('paste', {clipboardData: data, bubbles: true, cancelable: true}));
    });
    assert.equal(await edit.getByLabel('시작 셀').inputValue(), 'B2');
    await Promise.all([page.waitForURL(/\/compare\?/), edit.getByRole('button', {name: '검토용으로 저장'}).click()]);
    const revised = page.locator('[data-workbook]').nth(1);
    await revised.locator('[data-address="B2"]').waitFor();
    assert.equal(await revised.locator('[data-address="B2"]').innerText(), 'changed');
    assert.equal(await revised.locator('[data-address="C3"]').innerText(), 'updated');
    assert.equal(await revised.locator('.changed-cell').count(), 2);
    assert.equal(await page.getByRole('button', {name: '셀 범위 편집'}).count(), 0);
    const approve = page.getByRole('button', {name: '검토 및 확정', exact: true});
    assert.equal(await page.locator('.reader-more').getAttribute('open'), null);
    await approve.click();
    await page.getByRole('dialog', {name: '수정안 확정'}).getByRole('button', {name: '수정안 확정'}).click();
    await page.getByRole('button', {name: '검토 및 확정', exact: true}).waitFor({state: 'detached'});

    console.log('Shared sheet positioning, toolbar actions, mobile touch scrolling, short-viewport overflow, and range editing passed.');
  } finally {
    await browser.close();
  }
}

async function main() {
  if (installedInput) {
    const config = JSON.parse(readFileSync(installedInput, 'utf8'));
    const browser = await chromium.launch({args: ['--disable-background-networking', '--no-proxy-server']});
    try {
      console.log(`Node ${process.version}; Playwright ${require('playwright/package.json').version}; Chromium ${browser.version()}`);
      const context = await browser.newContext({acceptDownloads: true, serviceWorkers: 'block'});
      await context.route('**/*', route => new URL(route.request().url()).origin === config.origin ?
        route.continue() : route.abort());
      const evidence = process.argv[4];
      await checkPrinting(context, config, evidence);
      const page = await context.newPage();
      page.setDefaultTimeout(15000);
      const [width, height] = [640, 420];
      const ratio = await checkWheel(page, config.origin + config.printing.hwp[1], true, width, height, config.hwp);
      writeFileSync(join(evidence, 'hwp-comparison-scroll.json'),
        JSON.stringify({status: 'pass', viewport: [width, height], pages: config.hwp.pages, document_viewport_ratio: ratio}));
      console.log(`HWP comparison scroll checked at ${width}×${height}`);
    } finally {
      await browser.close();
    }
    return;
  }

  const fixtureMode = process.env.GITDOC_BROWSER_NATIVE_PRINT === '1' ? 'native' : 'product';
  const server = spawn(process.env.PYTHON || 'python3', [fixtureScript, fixtures, fixtureMode], {
    stdio: ['ignore', 'pipe', 'inherit'],
    env: {...process.env,
      PYTHONPATH: [process.env.PYTHONPATH, process.cwd()].filter(Boolean).join(delimiter),
      DOCVERS_DB: join(fixtures, 'documents.sqlite3')},
  });
  const stopped = new Promise(resolve => server.once('close', resolve));
  try {
    const ready = await new Promise((resolve, reject) => {
      createInterface({input: server.stdout}).once('line', line => {
        try { resolve(JSON.parse(line)); } catch (error) { reject(error); }
      });
      server.once('error', reject);
      server.once('exit', code => reject(Error('Fixture server exited: ' + code)));
    });
    await run(ready);
  } finally {
    if (server.exitCode === null && server.signalCode === null) server.kill('SIGTERM');
    await stopped;
    rmSync(fixtures, {recursive:true, force:true});
  }
}

main().catch(error => { console.error(error); process.exitCode = 1; });
