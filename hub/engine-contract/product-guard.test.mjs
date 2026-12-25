import assert from 'node:assert/strict';
import {spawnSync} from 'node:child_process';
import {test} from 'node:test';
import {fileURLToPath} from 'node:url';

const cwd = fileURLToPath(new URL('..', import.meta.url));

function guarded(source) {
  return spawnSync(process.execPath, [
    '--no-experimental-sqlite', '--permission', '--allow-fs-read=.',
    '--import', './test/product-guard.mjs', '--input-type=module', '--eval', source,
  ], {cwd, encoding: 'utf8', timeout: 10_000});
}

test('the Hub product guard fails on caught engine boundary attempts', () => {
  for (const [kind, action] of [
    ['sqlite', "await import('node:sqlite')"],
    ['sqlite', "process.getBuiltinModule('node:sqlite')"],
    ['child_process', "await import('node:child_process')"],
    ['native', "process.dlopen({}, './synthetic.node')"],
  ]) {
    const result = guarded(`try { ${action}; } catch { console.log('caught'); }`);
    assert.equal(result.stdout.trim(), 'caught');
    assert.equal(result.status, 1, result.stderr);
    assert.match(result.stderr, new RegExp(`\\b${kind}_attempts=1\\b`));
  }
});

test('the Hub product guard permits ordinary application modules', () => {
  const result = guarded("await import('node:crypto')");
  assert.equal(result.status, 0, result.stderr);
  assert.match(result.stderr, /active=true sqlite_attempts=0 child_process_attempts=0 native_attempts=0/);
});

test('an explicit successful exit still fails after a caught SQLite attempt', () => {
  const result = guarded("try { await import('node:sqlite'); } catch {} process.exit(0);");
  assert.equal(result.status, 1, result.stderr);
  assert.match(result.stderr, /sqlite_attempts=1/);
});
