'use strict';

// Run both source builds through their real foreground viewer and a Chromium page.
const { createHash } = require('node:crypto');
const { execFileSync, spawn } = require('node:child_process');
const { once } = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const { setTimeout: delay } = require('node:timers/promises');

const metrics = ['startup', 'first_preview', 'comparison'];
const timeout = 10000;
const viewport = { width: 1440, height: 1000 };
const origin = 'http://127.0.0.1:58796';

function stamp() {
  return { utc: new Date().toISOString(), monotonic_ns: process.hrtime.bigint().toString() };
}

function samples(rows, planned) {
  const times = rows.filter(row => row.status === 'success')
    .map(row => Number(BigInt(row.end.monotonic_ns) - BigInt(row.start.monotonic_ns)) / 1e6)
    .sort((a, b) => a - b);
  const percentile = fraction => times[Math.ceil(fraction * times.length) - 1] ?? null;
  const attempted = rows.filter(row => row.start).length;
  return {
    attempted, succeeded: times.length,
    failed: rows.filter(row => row.status === 'failed').length,
    unmeasured: planned - attempted,
    p50_ms: percentile(.5), p95_ms: percentile(.95),
  };
}

async function waitForViewer(child, workspace) {
  const until = performance.now() + timeout;
  while (performance.now() < until) {
    if (child.exitCode !== null || child.signalCode !== null)
      throw new Error(`Viewer exited (${child.exitCode ?? child.signalCode})`);
    let response;
    try {
      response = await fetch(origin + '/healthz', { signal: AbortSignal.timeout(500) });
    } catch {
      await delay(25);
      continue;
    }
    const health = await response.json();
    if (!response.ok || health.workspace_id !== workspace) throw new Error('Unexpected loopback viewer');
    return;
  }
  throw new Error('Viewer health check timed out');
}

async function stopViewer(child) {
  if (!child?.pid || child.exitCode !== null || child.signalCode !== null) return;
  const exited = once(child, 'exit');
  child.kill('SIGTERM');
  try {
    await once(child, 'exit', { signal: AbortSignal.timeout(6000) });
  } catch (error) {
    if (error.name !== 'AbortError') throw error;
    child.kill('SIGKILL');
    await exited;
  }
}

async function observe(page, selector, marker, diff) {
  await page.waitForFunction(({ selector, marker, diff }) => {
    const row = document.querySelector(selector);
    if (!row || ![...row.querySelectorAll('img')].some(img => img.complete && img.naturalWidth > 0)) return false;
    const inViewport = node => {
      const rect = node.getBoundingClientRect();
      return rect.width > 0 && rect.height > 0 && rect.bottom > 0 && rect.top < innerHeight &&
        rect.right > 0 && rect.left < innerWidth;
    };
    if (![...row.querySelectorAll('.viewer-text span[data-line="1"]')]
      .some(line => line.textContent === marker && inViewport(line))) return false;
    return !diff || ([...row.querySelectorAll('img')].filter(img => img.complete && img.naturalWidth > 0).length === 2 &&
      [...row.querySelectorAll('canvas.viewer-overlay:not([hidden])')].some(inViewport) &&
      document.querySelector('[data-change-position]')?.textContent.includes('변경'));
  }, { selector, marker, diff }, { timeout });
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
}

async function runTrial({ browser, build, trial, output, seed, fixture, python, record }) {
  const folder = fs.mkdtempSync(path.join(output, 'trial-'));
  const db = path.join(folder, 'synthetic.sqlite3');
  const logPath = path.join(output, `${trial}-${build.role}.log`);
  const workspace = createHash('sha256').update(db).digest('hex');
  let child, log, context;
  const remaining = [...metrics];
  const key = { role: build.role, sha: build.sha, trial, server_log: path.basename(logPath) };
  async function measure(metric, action) {
    remaining.shift();
    const start = stamp();
    try {
      await action();
      record({ ...key, metric, start, end: stamp(), status: 'success' });
    } catch (error) {
      record({ ...key, metric, start, end: stamp(), status: 'failed', reason: error.message });
      throw error;
    }
  }
  try {
    fs.copyFileSync(seed, db);
    log = fs.openSync(logPath, 'wx');
    context = await browser.newContext({ viewport, serviceWorkers: 'block' });
    await context.route('**/*', route => new URL(route.request().url()).origin === origin
      ? route.continue() : route.abort());
    const page = await context.newPage();
    page.setDefaultTimeout(timeout);
    const row = page.locator('.doc-row').filter({ has: page.getByText(fixture.title, { exact: true }) });
    await measure('startup', async () => {
      const env = { ...process.env, DOCVERS_DB: db, DOCVERS_PORT: new URL(origin).port };
      delete env.DOCVERS_AXUM_TRACE;
      delete env.DOCVERS_AXUM_BIN;
      if (build.axum) env.DOCVERS_AXUM_BIN = build.axum;
      child = spawn(python, ['-E', '-s', '-B', 'app.py'], { cwd: build.root, env, stdio: ['ignore', log, log] });
      await once(child, 'spawn');
      await waitForViewer(child, workspace);
      const response = await page.goto(`${origin}/workspace/${workspace}/`, { waitUntil: 'domcontentloaded' });
      if (!response?.ok()) throw new Error(`Library HTTP status ${response?.status()}`);
      await row.click({ trial: true });
    });
    const firstPage = '.paper-row[data-page-number="1"]';
    await measure('first_preview', async () => {
      await row.click({ noWaitAfter: true });
      await observe(page, firstPage, fixture.before, false);
    });
    await page.getByRole('button', { name: '버전 이력', exact: true }).click();
    const history = page.locator('#history-dialog');
    await history.locator('select[name=base]').selectOption(fixture.base);
    await history.locator('select[name=target]').selectOption(fixture.target);
    await measure('comparison', async () => {
      await history.getByRole('button', { name: '두 버전 비교' }).click({ noWaitAfter: true });
      const comparisonPath = `/workspace/${workspace}/documents/${fixture.document}/compare`;
      await page.waitForURL(candidate => candidate.pathname === comparisonPath &&
        candidate.searchParams.get('base') === fixture.base && candidate.searchParams.get('target') === fixture.target,
      { waitUntil: 'commit' });
      await observe(page, firstPage, fixture.after, true);
    });
  } catch (error) {
    for (const metric of remaining) record({ ...key, metric, status: 'unmeasured', reason: error.message });
  } finally {
    try {
      await context?.close();
    } finally {
      if (log !== undefined) fs.closeSync(log);
      await stopViewer(child);
      fs.rmSync(folder, { recursive: true });
    }
  }
}

async function main() {
  const [pythonArg, baseRoot, baseSha, candidateRoot, candidateSha, axumArg, outputArg, countArg = '30'] =
    process.argv.slice(2);
  const count = Number(countArg);
  if (!outputArg || ![baseSha, candidateSha].every(sha => /^[0-9a-f]{40}$/.test(sha)) ||
      !Number.isSafeInteger(count) || count < 1) {
    throw new Error('Usage: node latency.cjs PYTHON BASE_ROOT BASE_SHA CANDIDATE_ROOT CANDIDATE_SHA AXUM NEW_OUTPUT [ROUNDS]');
  }
  const python = fs.realpathSync(pythonArg);
  const axum = fs.realpathSync(axumArg);
  const candidateSource = fs.realpathSync(candidateRoot);
  const relocatedLock = path.join(candidateSource, 'apps/local-web/Cargo.lock');
  const lock = fs.readFileSync(fs.existsSync(relocatedLock) ? relocatedLock :
    path.join(candidateSource, 'desktop/local_web/Cargo.lock'), 'utf8');
  const axumVersion = lock.match(/^name = "axum"\r?\nversion = "([^"]+)"/m)?.[1];
  if (!axumVersion) throw new Error('The candidate Cargo.lock has no resolved axum version');
  const builds = [
    { role: 'baseline', root: fs.realpathSync(baseRoot), sha: baseSha, engine: 'Flask/Werkzeug' },
    { role: 'candidate', root: candidateSource, sha: candidateSha,
      engine: 'axum with Flask/Werkzeug backend', axum, axumVersion,
      axum_sha256: createHash('sha256').update(fs.readFileSync(axum)).digest('hex'),
      cargo_lock_sha256: createHash('sha256').update(lock).digest('hex') },
  ];
  fs.mkdirSync(outputArg);
  const output = fs.realpathSync(outputArg);
  const scratch = fs.mkdtempSync(path.join(output, 'seed-'));
  const seed = path.join(scratch, 'seed.sqlite3');
  const rows = [];
  const record = row => {
    rows.push(row);
    fs.appendFileSync(path.join(output, 'samples.jsonl'), JSON.stringify(row) + '\n');
  };
  const metadata = {
    builds, rounds: count, origin, viewport, installed: false, headless: true, node: process.version,
    os: { name: os.type(), version: os.version(), release: os.release(), arch: os.arch() },
    cache: 'Fresh process, browser context and synthetic DB copy per trial; HTTP cache disabled; OS caches unchanged; compare follows preview.',
  };
  let browser;
  try {
    metadata.fixture = JSON.parse(execFileSync(python, ['-E', '-s', '-B', path.join(__dirname, 'latency_fixture.py'),
      builds[0].root], { env: { ...process.env, DOCVERS_DB: seed }, encoding: 'utf8' }));
    const { chromium } = require('playwright');
    metadata.playwright = require('playwright/package.json').version;
    browser = await chromium.launch({ headless: true, timeout });
    metadata.chromium = browser.version();
    for (let trial = 1; trial <= count; trial++) {
      for (const build of trial % 2 ? builds : [...builds].reverse()) {
        await runTrial({ browser, build, trial, output, seed, fixture: metadata.fixture, python, record });
      }
    }
  } catch (error) {
    metadata.run_error = error.message;
    process.exitCode = 1;
  } finally {
    try {
      await browser?.close();
    } finally {
      const summary = Object.fromEntries(builds.map(build => [build.role,
        Object.fromEntries(metrics.map(metric => {
          const matching = rows.filter(row => row.role === build.role && row.metric === metric);
          return [metric, samples(matching, count)];
        }))]));
      if (rows.filter(row => row.status === 'success').length !== count * builds.length * metrics.length)
        process.exitCode = 1;
      fs.writeFileSync(path.join(output, 'summary.json'), JSON.stringify({ ...metadata, summary }, null, 2) + '\n');
      fs.rmSync(scratch, { recursive: true });
    }
  }
}

if (require.main === module) main().catch(error => { console.error(error.message); process.exitCode = 1; });
module.exports = { samples };
