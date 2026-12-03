const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const [input, output, scratch] = process.argv.slice(2);
const fixture = JSON.parse(fs.readFileSync(input, 'utf8'));
const { origin, workspace, document_id, original, saved, title } = fixture;
const library = origin + '/workspace/' + workspace + '/';
const documentURL = library + 'documents/' + document_id;
const compareURL = documentURL + '/compare';
const compareQuery = { base: original.id, target: saved.id, branch: saved.branch_name };
const firstRow = '.paper-row[data-page-number="1"]';
const cases = {};
const resultPath = path.join(scratch, 'browser-results.json');

function saveResults() {
  const pending = resultPath + '.tmp';
  fs.writeFileSync(pending, JSON.stringify(cases));
  fs.renameSync(pending, resultPath);
}

function matchesURL(url, expected, query) {
  return url.origin + url.pathname === expected &&
    Object.entries(query).every(([key, value]) => {
      const values = url.searchParams.getAll(key);
      return values.length === 1 && values[0] === String(value);
    });
}

async function clickAndNavigate(page, link, expected, query = {}) {
  const [response] = await Promise.all([
    page.waitForResponse(response => response.request().isNavigationRequest() &&
      matchesURL(new URL(response.url()), expected, query), { timeout: 10000 }),
    link.click(),
  ]);
  assert.equal(response.status(), 200, response.url());
  await page.waitForURL(url => matchesURL(url, expected, query), { timeout: 10000 });
}

function versionURL(version, endpoint) {
  return documentURL + '/versions/' + version.id + '/' + endpoint;
}

async function visible(target) {
  await target.waitFor({ state: 'visible' });
}

async function comparison(page) {
  assert.ok(matchesURL(new URL(page.url()), compareURL, compareQuery), page.url());
  const viewer = page.locator('[data-visual-viewer]');
  assert.equal(await viewer.getAttribute('data-document-id'), String(document_id));
  assert.equal(await viewer.getAttribute('data-workspace-id'), workspace);
  assert.deepEqual(await viewer.locator('[data-preview]').evaluateAll(nodes =>
    nodes.map(node => [node.dataset.versionId, node.dataset.versionLabel, node.dataset.versionBranch,
      new URL(node.dataset.preview, location.href).href])),
  [original, saved].map(version => [String(version.id), version.version_label, version.branch_name,
    versionURL(version, 'preview')]));
  const header = viewer.locator('.reader-controls');
  await visible(header);
  assert.equal((await header.locator('h1').textContent()).trim(), title);
  assert.equal((await header.locator('.reader-branch').textContent()).trim(), saved.branch_name);
  assert.equal((await header.locator('.reader-filename').textContent()).trim(), saved.filename);
  assert.equal((await header.locator('.reader-history').textContent()).trim(),
    original.version_label + '→' + saved.version_label);
}

function documentRow(page) {
  return page.locator('.doc-row').filter({ has: page.getByText(title, { exact: true }) });
}

async function navigateFromLibrary(page) {
  const response = await page.goto(library);
  assert.equal(response.status(), 200);
  await page.getByRole('searchbox').fill(title);
  await clickAndNavigate(page, page.getByRole('button', { name: '검색', exact: true }), library, { q: title });
  await clickAndNavigate(page, documentRow(page), documentURL);
  if ((await page.locator('.reader-branch').textContent()).trim() !== saved.branch_name) {
    await openMenu(page);
    await page.getByRole('button', { name: /^브랜치 / }).click();
    const branches = page.locator('#branches-dialog .branch-link');
    const links = await branches.evaluateAll(nodes => nodes.map(node => node.href));
    const query = { branch: saved.branch_name };
    const index = links.findIndex(link => matchesURL(new URL(link), documentURL, query));
    assert.ok(index >= 0, `Missing branch link for ${saved.branch_name}`);
    await clickAndNavigate(page, branches.nth(index), documentURL, query);
  }
  await page.getByRole('button', { name: '버전 이력' }).click();
  const history = page.locator('#history-dialog');
  await visible(history);
  await history.locator('select[name=base]').selectOption(String(original.id));
  await history.locator('select[name=target]').selectOption(String(saved.id));
  await clickAndNavigate(page, history.getByRole('button', { name: '두 버전 비교' }), compareURL, compareQuery);
  await comparison(page);
}

async function openMenu(page) {
  const menu = page.locator('.reader-more');
  if (!await menu.evaluate(node => node.open)) await menu.locator('summary').click();
}

async function openAndDownload(page, version, side, observed, capture) {
  await openMenu(page);
  const viewLink = page.locator(`[data-preview][data-version-id="${version.id}"] [data-view-link]`);
  const viewURL = new URL(await viewLink.getAttribute('href'), page.url());
  // The viewer can add the paired page while its preview is loading.
  const query = { version: version.id };
  assert.ok(matchesURL(viewURL, documentURL, query), viewURL.href);
  observed.view_url = viewURL.href;
  await clickAndNavigate(page, viewLink, documentURL, query);
  observed.opened_url = page.url();
  const viewer = page.locator('[data-visual-viewer]');
  assert.equal(await viewer.getAttribute('data-document-id'), String(document_id));
  assert.equal(await viewer.getAttribute('data-workspace-id'), workspace);
  const panel = viewer.locator('[data-preview]');
  assert.equal(await panel.getAttribute('data-version-id'), String(version.id));
  assert.equal(await panel.getAttribute('data-version-label'), version.version_label);
  assert.equal(await panel.getAttribute('data-version-branch'), version.branch_name);
  assert.equal(new URL(await panel.getAttribute('data-preview'), page.url()).href,
    versionURL(version, 'preview'));
  const header = viewer.locator('.reader-controls');
  await visible(header);
  assert.equal((await header.locator('h1').textContent()).trim(), title);
  assert.equal((await header.locator('.reader-branch').textContent()).trim(), version.branch_name);
  assert.equal((await header.locator('.reader-filename').textContent()).trim(), version.filename);
  observed.header = { title, branch: version.branch_name, filename: version.filename };
  await openMenu(page);
  const link = panel.getByRole('link', { name: /원본 다운로드/ });
  const downloadURL = new URL(await link.getAttribute('href'), page.url());
  assert.equal(downloadURL.href, versionURL(version, 'file'));
  const versionTitle = panel.locator('.viewer-side-title strong');
  const expectedTitle = [version.branch_name, version.version_label, version.filename].join(' · ');
  assert.equal((await versionTitle.innerText()).trim(), expectedTitle);
  await visible(link);
  await capture(`reader-${side}.png`);
  const [download] = await Promise.all([page.waitForEvent('download', { timeout: 10000 }), link.click()]);
  assert.equal(download.url(), downloadURL.href);
  assert.equal(download.suggestedFilename(), version.filename);
  await download.saveAs(path.join(scratch, `${side}.docx`));
  observed.download_url = downloadURL.href;
  observed.filename = download.suggestedFilename();
  await page.getByRole('button', { name: '버전 이력', exact: true }).click();
  const history = page.getByRole('dialog', { name: '버전 이력', exact: true });
  await visible(history);
  const opened = history.locator('.version[aria-current="true"]');
  assert.equal((await opened.locator('.version-heading strong').innerText()).trim(), version.version_label);
  const historyDownload = opened.getByRole('link', { name: /^원본 다운로드/ });
  assert.equal(new URL(await historyDownload.getAttribute('href'), page.url()).href, downloadURL.href);
  observed.history_version = version.version_label;
  await capture(`reader-history-${side}.png`);
  await history.getByRole('button', { name: '닫기' }).click();
  await history.waitFor({ state: 'hidden' });
  await page.goBack();
  await comparison(page);
}

async function loadComparison(page) {
  const response = await page.goto(compareURL + '?' + new URLSearchParams(compareQuery));
  assert.equal(response.status(), 200);
  await comparison(page);
}

async function waitForPairedImages(page) {
  const rendered = await page.waitForFunction(selector => {
    const row = document.querySelector(selector);
    const images = [...(row?.querySelectorAll('.viewer-sheet img') || [])];
    const message = document.querySelector('[data-reader-alert]')?.textContent.trim() ||
      row?.querySelector('.viewer-placeholder')?.textContent.trim();
    if (message) return { error: message };
    if (images.length === 2 && images.every(image =>
      image.complete && image.naturalWidth > 0 && image.naturalHeight > 0)) {
      return { dimensions: images.map(image => [image.naturalWidth, image.naturalHeight]),
        bounds: images.map(image => image.getBoundingClientRect().toJSON()) };
    }
  }, firstRow, { timeout: 100000 });
  try {
    const result = await rendered.jsonValue();
    assert.ok(!result.error, result.error);
    return result;
  } finally {
    await rendered.dispose();
  }
}

async function pairedPreview(page, capture, evidence) {
  const metadataURLs = [original, saved].map(version => versionURL(version, 'preview'));
  const pageURLs = metadataURLs.map(url => url + '/1.png');
  const alignmentURL = documentURL + '/page-alignment';
  const expected = new Set([...metadataURLs, ...pageURLs, alignmentURL]);
  const responses = new Map();
  const failedResponses = [];
  evidence.preview_responses = {};
  const recordResponse = response => {
    const url = new URL(response.url());
    const endpoint = url.origin + url.pathname;
    if (expected.has(endpoint)) {
      responses.set(endpoint, response);
      const observed = {
        url: response.url(),
        status: response.status(),
        content_type: response.headers()['content-type'],
      };
      evidence.preview_responses[endpoint] = observed;
      if (response.status() === 422 && observed.content_type === 'application/json') {
        failedResponses.push(response.json().then(payload => {
          if (typeof payload?.error === 'string') observed.server_error = payload.error;
        }, error => { observed.body_error = error.message; }));
      }
    }
  };
  page.on('response', recordResponse);
  try {
    await loadComparison(page);
    const { dimensions, bounds } = await waitForPairedImages(page);
    const previews = page.locator(firstRow).locator('.viewer-sheet img');
    assert.deepEqual(await previews.evaluateAll(images => images.map(image => image.alt)),
      ['기준 버전 1쪽', '비교 버전 1쪽']);
    for (const version of [original, saved]) {
      const link = page.locator(`[data-preview][data-version-id="${version.id}"] [data-view-link]`);
      const destination = new URL(await link.getAttribute('href'), page.url());
      assert.ok(matchesURL(destination, documentURL, { version: version.id, page: 1 }), destination.href);
    }
    for (const endpoint of expected) {
      const response = evidence.preview_responses[endpoint];
      assert.equal(response?.status, 200, endpoint);
      assert.equal(response.content_type, pageURLs.includes(endpoint) ? 'image/png' : 'application/json', endpoint);
    }
    for (const url of metadataURLs) assert.equal((await responses.get(url).json()).pages, 1, url);
    const alignment = responses.get(alignmentURL);
    assert.ok(matchesURL(new URL(alignment.url()), alignmentURL, { base: original.id, target: saved.id }),
      alignment.url());
    evidence.page_pairs = (await alignment.json()).pairs;
    assert.deepEqual(evidence.page_pairs, [[1, 1]]);
    assert.deepEqual(dimensions[0], dimensions[1], 'The single-page fixtures must have matching page sizes');
    assert.ok(bounds[0].width > 0 && bounds[1].width > 0 && bounds[0].right <= bounds[1].left + 1,
      'The Desktop comparison must show the original to the left of the save');
    const differingPixels = await previews.evaluateAll(([left, right]) => {
      const canvas = document.createElement('canvas');
      canvas.width = left.naturalWidth;
      canvas.height = left.naturalHeight;
      const context = canvas.getContext('2d');
      const pixels = image => {
        context.clearRect(0, 0, canvas.width, canvas.height);
        context.drawImage(image, 0, 0);
        return context.getImageData(0, 0, canvas.width, canvas.height).data;
      };
      const original = pixels(left);
      const saved = pixels(right);
      let count = 0;
      for (let i = 0; i < original.length; i += 4) {
        if (original[i] !== saved[i] || original[i + 1] !== saved[i + 1] ||
            original[i + 2] !== saved[i + 2] || original[i + 3] !== saved[i + 3]) count++;
      }
      return count;
    });
    assert.ok(differingPixels > 0, 'The saved edit must appear in the rendered comparison');
    await visible(previews.first());
    await visible(previews.last());
    await capture('compare-preview.png');
    return {
      differing_pixels: differingPixels,
      rendered_pages: pageURLs.map((url, i) => ({ ...evidence.preview_responses[url], pixels: dimensions[i] })),
    };
  } finally {
    page.off('response', recordResponse);
    await Promise.all(failedResponses);
  }
}

async function checkZoom(page, width, observed) {
  const zoom = page.getByRole('combobox', { name: '확대', exact: true });
  const paper = page.locator('[data-paper-scroll]');
  const geometry = () => paper.evaluate(scroll => ({
    viewport: scroll.clientWidth,
    paper: scroll.querySelector('[data-paper-stack]').getBoundingClientRect().width,
    overflow: scroll.scrollWidth - scroll.clientWidth,
    outerOverflow: document.documentElement.scrollWidth - innerWidth,
  }));
  assert.equal(await zoom.inputValue(), '100');
  const fitted = await geometry();
  observed.fitted = fitted;
  assert.ok(fitted.viewport > 0 && fitted.paper > 0, `${width}px visible page viewport`);
  assert.ok(fitted.overflow <= 1, `${width}px fit mode must fit horizontally`);
  await zoom.selectOption('150');
  const enlarged = await geometry();
  observed.enlarged = enlarged;
  assert.ok(enlarged.paper > fitted.paper && enlarged.overflow > 1,
    `${width}px zoom must enlarge the paper inside its scroll container`);
  assert.ok(enlarged.outerOverflow <= 1, `${width}px zoom must keep the outer page fitted`);
  assert.equal(enlarged.viewport, fitted.viewport, `${width}px zoom must keep the reader width`);
  await zoom.selectOption('100');
  observed.restored = await geometry();
  assert.deepEqual(observed.restored, fitted, `${width}px return to fit mode`);
}

async function responsive(page, capture, evidence, previewRendered) {
  const viewportWidths = [390, 320];
  if (!matchesURL(new URL(page.url()), compareURL, compareQuery)) await loadComparison(page);
  evidence.viewport_widths = [];
  evidence.zoom = [];
  for (const width of viewportWidths) {
    await page.setViewportSize({ width, height: 720 });
    await comparison(page);
    const layout = await page.locator('.reader-controls').evaluate(header => {
      const controls = ['.reader-home', '.screen-title', '.reader-history', '.reader-branch', '.reader-filename',
        '.reader-more summary', '[data-zoom]', '[data-previous]', '[data-page]', '[data-next]',
        '[data-previous-change]', '[data-next-change]'];
      return {
        overflow: document.documentElement.scrollWidth > innerWidth + 1,
        clipped: controls.filter(selector => {
          const box = header.querySelector(selector)?.getBoundingClientRect();
          return !box || box.width <= 0 || box.left < -1 || box.right > innerWidth + 1;
        }),
      };
    });
    assert.deepEqual(layout, { overflow: false, clipped: [] }, `${width}px toolbar`);
    await page.getByRole('button', { name: '버전 이력' }).click();
    await visible(page.locator('#history-dialog'));
    await page.locator('#history-dialog').getByRole('button', { name: '닫기' }).click();
    await page.locator('#history-dialog').waitFor({ state: 'hidden' });
    await openMenu(page);
    const menu = page.locator('.reader-popover');
    await visible(menu.locator('.fullscreen-mobile'));
    assert.equal((await menu.locator('.reader-details strong').textContent()).trim(), title);
    const bounds = await menu.boundingBox();
    assert.ok(bounds && bounds.x >= 0 && bounds.x + bounds.width <= width + 1, `${width}px overflow menu`);
    await capture(`compare-menu-${width}.png`);
    if (previewRendered) {
      const highlight = menu.getByRole('checkbox', { name: '시각적 차이 표시' });
      const overlays = page.locator(firstRow).locator('canvas.viewer-overlay');
      await visible(overlays.nth(0));
      await visible(overlays.nth(1));
      assert.equal(await overlays.count(), 2);
      await highlight.uncheck();
      for (const overlay of await overlays.all()) await overlay.waitFor({ state: 'hidden' });
      await highlight.check();
      for (const overlay of await overlays.all()) await visible(overlay);
      const painted = await overlays.evaluateAll(nodes => nodes.map(canvas => {
        const pixels = canvas.getContext('2d').getImageData(0, 0, canvas.width, canvas.height).data;
        return pixels.some((value, index) => index % 4 === 3 && value > 0);
      }));
      assert.deepEqual(painted, [true, true], `${width}px restored highlights`);
    }
    await page.locator('.reader-more summary').click();
    if (previewRendered) {
      const observed = { width };
      evidence.zoom.push(observed);
      await checkZoom(page, width, observed);
    }
    await capture(`compare-${width}.png`);
    evidence.viewport_widths.push(width);
  }
  await clickAndNavigate(page, page.getByRole('link', { name: '문서함' }), library);
  assert.equal(new URL(page.url()).search, '');
  await visible(documentRow(page));
  if (!previewRendered) {
    return { status: 'blocked', failure_kind: 'preview_dependency',
      error: 'Responsive layout and navigation passed. Overlay toggling and zoom require the paired preview.' };
  }
}

async function record(page, id, action) {
  const evidence = { screenshots: [] };
  const capture = async filename => {
    await page.screenshot({ path: path.join(output, filename), timeout: 5000 });
    evidence.screenshots.push(filename);
  };
  try {
    const observed = await action(capture, evidence);
    if (observed?.status === 'blocked') {
      const { status, failure_kind, error } = observed;
      cases[id] = { status, failure_kind, evidence: { ...evidence, error } };
    } else {
      Object.assign(evidence, observed);
      cases[id] = { status: 'pass', evidence };
    }
  } catch (error) {
    const screenshot = id + '-failure.png';
    try {
      await page.screenshot({ path: path.join(output, screenshot), timeout: 5000 });
      evidence.failure_screenshot = screenshot;
    } catch (captureError) {
      evidence.screenshot_error = captureError.message;
    }
    evidence.error = error.message;
    cases[id] = { status: 'fail', evidence };
  }
  saveResults();
  return cases[id].status === 'pass';
}

async function main() {
  let stage = 'playwright_load';
  let browser;
  try {
    const { chromium } = require('playwright');
    stage = 'chromium_launch';
    browser = await chromium.launch({
      args: ['--disable-background-networking', '--no-proxy-server'],
      timeout: 20000,
    });
    console.log(`Node ${process.version}; Playwright ${require('playwright/package.json').version}; Chromium ${browser.version()}`);
    stage = 'browser_runtime';
    const context = await browser.newContext({
      viewport: { width: 1440, height: 900 },
      acceptDownloads: true,
      serviceWorkers: 'block',
    });
    const issues = [];
    await context.route('**/*', route => {
      if (new URL(route.request().url()).origin === origin) return route.continue();
      issues.push({ external_request: route.request().url() });
      return route.abort();
    });
    await context.tracing.start({ screenshots: true, snapshots: true, sources: true });
    const page = await context.newPage();
    page.setDefaultTimeout(10000);
    page.setDefaultNavigationTimeout(10000);
    page.on('pageerror', error => issues.push({ page_error: error.message }));
    try {
      await record(page, 'web.docx.compare', async (capture, evidence) => {
        await navigateFromLibrary(page);
        evidence.comparison_url = page.url();
        evidence.versions = [];
        await capture('compare-desktop.png');
        await openMenu(page);
        const links = page.locator('.reader-popover [data-view-link]');
        assert.equal(await links.count(), 2);
        await visible(links.first());
        await visible(links.last());
        await capture('compare-version-links.png');
        for (const [version, side] of [[original, 'original'], [saved, 'saved']]) {
          const observed = { version_id: version.id };
          evidence.versions.push(observed);
          await openAndDownload(page, version, side, observed, capture);
        }
      });
      const previewRendered = await record(page, 'web.docx.preview', (capture, evidence) => {
        if (fixture.preview_blocker) {
          return { status: 'blocked', failure_kind: 'preview_environment', error: fixture.preview_blocker };
        }
        return pairedPreview(page, capture, evidence);
      });
      await record(page, 'web.docx.responsive',
        (capture, evidence) => responsive(page, capture, evidence, previewRendered));
    } finally {
      try {
        await context.tracing.stop({ path: path.join(output, 'browser-trace.zip') });
      } finally {
        await context.close();
      }
    }
    if (issues.length) {
      cases.browser_assertions = { browser_issues: issues };
      process.exitCode = 1;
    }
  } catch (error) {
    cases.browser_error = { kind: stage, message: error.message };
    console.error(error.stack);
    process.exitCode = 1;
  } finally {
    await browser?.close();
  }
}

main().catch(error => {
  cases.browser_error = { kind: 'browser_teardown', message: error.message };
  console.error(error.stack);
  process.exitCode = 1;
}).finally(saveResults);
