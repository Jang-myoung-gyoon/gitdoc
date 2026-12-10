import assert from 'node:assert/strict';
import {test} from 'node:test';

const repo = 'repo-1';
const member = 'owner-1';
const prepare = (db, sql, ...args) => db.prepare(sql).bind(...args);
const addRepo = db => prepare(db, 'INSERT INTO repos VALUES(?,?,?,?,?)', repo, 'Synthetic repository', '', member, 1);
const addMember = db => prepare(db, 'INSERT INTO members VALUES(?,?,?,?)', repo, member, 'owner@example.test', 'owner');
const role = db => prepare(db, 'SELECT role FROM members WHERE repo=? AND uid=?', repo, member).first();

export function registerD1Cases(database) {
  test('d1_commit makes the repository membership visible', async context => {
    const db = await database(context);
    assert.equal(await role(db), null);
    const result = await db.batch([addRepo(db), addMember(db)]);
    assert.deepEqual(result.map(entry => entry.meta.changes), [1, 1]);
    assert.equal((await role(db)).role, 'owner');
  });

  test('d1_rollback discards the first write when the second is a duplicate', async context => {
    const db = await database(context);
    await addRepo(db).run();
    await assert.rejects(db.batch([addMember(db), addRepo(db)]), /duplicate|UNIQUE/i);
    assert.equal(await role(db), null);
    assert.equal((await addMember(db).run()).meta.changes, 1);
  });
}
