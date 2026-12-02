const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { chromium } = require('playwright');

const [input, output, scratch] = process.argv.slice(2);
const fixture = JSON.parse(fs.readFileSync(input, 'utf8'));
const { origin, workspace, document_id, original, saved, title } = fixture;
const library = origin + '/workspace/' + workspace + '/';
const documentURL = library + 'documents/' + document_id;
const compareURL = documentURL + '/compare';
const cases = {};
const pageErrors = [];

function checkURL(page, expected, query = {}) {
  const url = new URL(page.url());
  assert.equal(url.origin + url.pathname, expected);
  for (const [key, value] of Object.entries(query)) {
    assert.equal(url.searchParams.get(key), String(value), key);
  }
}

async function visible(target) {
  await target.waitFor({ state: 'visible' });
}

async function comparison(page) {
  checkURL(page, compareURL, { base: original.id, target: saved.id, branch: saved.branch_name });
  const viewer = page.locator('[data-visual-viewer]');
  assert.equal(await viewer.getAttribute('data-document-id'), String(document_id));
  assert.equal(await viewer.getAttribute('data-workspace-id'), workspace);
  assert.deepEqual(await page.locator('[data-preview]').evaluateAll(nodes =>
    nodes.map(node => [Number(node.dataset.versionId), node.dataset.versionLabel])),
  [original, saved].map(version => [version.id, version.version_label]));
  const header = page.locator('.reader-controls');
  assert.equal(await header.locator('h1').innerText(), title);
  assert.equal(await header.locator('.reader-branch').innerText(), saved.branch_name);
  assert.equal(await header.locator('.reader-filename').innerText(), saved.filename);
  assert.equal((await header.locator('.reader-history').innerText()).trim(),
    original.version_label + '→' + saved.version_label);
}

async function navigateFromLibrary(page) {
  const response = await page.goto(library);
  assert.equal(response.status(), 200);
  await page.getByRole('searchbox').fill(title);
  await page.getByRole('button', { name: '검색', exact: true }).click();
  await page.locator('.doc-row').filter({ hasText: title }).click();
  checkURL(page, documentURL);
  await page.getByRole('button', { name: '버전 이력' }).click();
  const history = page.locator('#history-dialog');
  await visible(history);
  await history.locator('select[name=base]').selectOption(String(original.id));
  await history.locator('select[name=target]').selectOption(String(saved.id));
  await history.getByRole('button', { name: '두 버전 비교' }).click();
  await comparison(page);
}

async function openMenu(page) {
  const menu = page.locator('.reader-more');
  if (!await menu.evaluate(node => node.open)) await menu.locator('summary').click();
}

async function openAndDownload(page, version, file) {
  await openMenu(page);
  await page.locator(`[data-version-id="${version.id}"] [data-view-link]`).click();
  checkURL(page, documentURL, { version: version.id });
  const panel = page.locator('[data-preview]');
  assert.equal(await panel.getAttribute('data-version-id'), String(version.id));
  await openMenu(page);
  const link = panel.getByRole('link', { name: /원본 다운로드/ });
  const downloadURL = new URL(await link.getAttribute('href'), page.url());
  assert.equal(downloadURL.href, documentURL + '/versions/' + version.id + '/file');
  const [download] = await Promise.all([page.waitForEvent('download'), link.click()]);
  await download.saveAs(path.join(scratch, file));
  await page.goBack();
  await comparison(page);
}

async function responsive(page) {
  for (const width of [390, 320]) {
    await page.setViewportSize({ width, height: 720 });
    await comparison(page);
    const layout = await page.locator('.reader-controls').evaluate(header => {
      const controls = ['.reader-home', '.reader-history', '.reader-more summary', '[data-zoom]'];
      return {
        overflow: document.documentElement.scrollWidth > innerWidth + 1,
        controlsFit: controls.every(selector => {
          const box = header.querySelector(selector).getBoundingClientRect();
          return box.width > 0 && box.left >= -1 && box.right <= innerWidth + 1;
        }),
      };
    });
    assert.deepEqual(layout, { overflow: false, controlsFit: true }, `${width}px toolbar`);
    await page.getByRole('button', { name: '버전 이력' }).click();
    await visible(page.locator('#history-dialog'));
    await page.locator('#history-dialog').getByRole('button', { name: '닫기' }).click();
    await page.locator('.reader-more summary').click();
    await visible(page.locator('.fullscreen-mobile'));
    await page.screenshot({ path: path.join(output, `compare-${width}.png`) });
    await page.locator('.reader-more summary').click();
  }
  await page.getByRole('link', { name: '문서함' }).click();
  checkURL(page, library);
  await visible(page.locator('.doc-row').filter({ hasText: title }));
}

async function record(page, id, action, evidence = {}) {
  try {
    await action();
    cases[id] = { status: 'pass', evidence };
  } catch (error) {
    const screenshot = id + '-failure.png';
    try {
      await page.screenshot({ path: path.join(output, screenshot), timeout: 5000 });
      evidence = { ...evidence, failure_screenshot: screenshot };
    } catch (captureError) {
      evidence = { ...evidence, screenshot_error: captureError.message };
    }
    cases[id] = { status: 'fail', evidence: { ...evidence, error: error.message } };
  }
}

async function main() {
  const browser = await chromium.launch({ args: ['--disable-background-networking', '--no-proxy-server'] });
  try {
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      acceptDownloads: true,
      serviceWorkers: 'block',
    });
    const externalRequests = [];
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      externalRequests.push(route.request().url());
      return route.abort();
    });
    await context.tracing.start({ screenshots: true, snapshots: true, sources: true });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.on('pageerror', error => pageErrors.push(error.message));
    try {
      await record(page, 'web.docx.compare', async () => {
        await navigateFromLibrary(page);
        await page.screenshot({ path: path.join(output, 'compare-desktop.png') });
        await openAndDownload(page, original, 'original.docx');
        await openAndDownload(page, saved, 'saved.docx');
      }, { screenshot: 'compare-desktop.png' });
      await record(page, 'web.docx.preview', async () => {
        await page.goto(compareURL + `?base=${original.id}&target=${saved.id}&branch=${encodeURIComponent(saved.branch_name)}`);
        await comparison(page);
        const previews = page.locator('.paper-row[data-page-number="1"] .viewer-sheet img');
        try {
          await page.waitForFunction(() => {
            const images = [...document.querySelectorAll('.paper-row[data-page-number="1"] .viewer-sheet img')];
            return document.querySelector('[data-reader-alert]').textContent.trim() ||
              document.querySelector('.viewer-placeholder') ||
              (images.length === 2 && images.every(image => image.complete && image.naturalWidth > 0));
          }, undefined, { timeout: 50000 });
          assert.equal(await previews.count(), 2);
          assert.ok(await previews.evaluateAll(images => images.every(image => image.naturalWidth > 0)));
        } catch {
          throw Error('DOCX paired preview did not render. ' + await page.locator('[data-reader-alert]').innerText() +
            ' ' + await page.locator('.viewer-placeholder').allTextContents());
        }
        await visible(previews.first());
        await visible(previews.last());
        await page.screenshot({ path: path.join(output, 'compare-preview.png') });
      }, { screenshot: 'compare-preview.png' });
      await record(page, 'web.docx.responsive', () => responsive(page),
        { screenshots: ['compare-390.png', 'compare-320.png'] });
    } finally {
      await context.tracing.stop({ path: path.join(output, 'browser-trace.zip') });
      await context.close();
    }
    assert.deepEqual(externalRequests, [], 'unexpected non-loopback browser requests');
    assert.deepEqual(pageErrors, [], 'uncaught browser errors');
  } finally {
    await browser.close();
  }
}

main().catch(error => {
  cases.browser_error = error.stack;
  process.exitCode = 1;
}).finally(() => fs.writeFileSync(path.join(scratch, 'browser-results.json'), JSON.stringify(cases)));
