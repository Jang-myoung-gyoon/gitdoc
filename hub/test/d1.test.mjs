import assert from 'node:assert/strict';
import {test} from 'node:test';
import {registerD1Cases} from './d1-cases.mjs';
import {memoryD1} from './memory-d1.mjs';

test('product launch has disabled SQLite, shell children and native addons', () => {
  assert.ok(process.execArgv.includes("--no-experimental-sqlite"));
  assert.equal(process.permission.has('child'), false);
  assert.equal(process.permission.has('addons'), false);
});
registerD1Cases(memoryD1);
