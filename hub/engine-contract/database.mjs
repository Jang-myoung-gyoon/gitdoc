import assert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {mkdtempSync, readFileSync, rmSync} from 'node:fs';
import {tmpdir} from 'node:os';
import {join} from 'node:path';
import {database} from '../sqlite-d1.mjs';

const spec = JSON.parse(readFileSync(new URL('./sqlite-v1.json', import.meta.url)));

export async function physicalDatabase(context) {
  assert.equal(process.versions.node, spec.node);
  const migration = readFileSync(new URL('../drizzle/0000_hub.sql', import.meta.url));
  assert.equal(createHash('sha256').update(migration).digest('hex'), spec.schema_sha256);
  const workspace = mkdtempSync(join(tmpdir(), 'gitdoc-hub-contract-'));
  const db = database(join(workspace, 'hub.sqlite3'));
  context.after(() => {
    db.close();
    rmSync(workspace, {recursive: true, force: true});
  });
  const {version, source} = await db.prepare(
    'SELECT sqlite_version() AS version, sqlite_source_id() AS source'
  ).bind().first();
  assert.equal(version, spec.sqlite);
  assert.equal(source, spec.sqlite_source_id);
  console.log(JSON.stringify({case: context.name, version, source, schema_sha256: spec.schema_sha256}));
  return db;
}
