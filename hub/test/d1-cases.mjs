import assert from 'node:assert/strict';
import {test} from 'node:test';

const repo = 'repo-1';
const member = 'owner-1';
const email = 'member@example.test';
const prepare = (db, sql, ...args) => db.prepare(sql).bind(...args);
const addRepo = db => prepare(db, 'INSERT INTO repos VALUES(?,?,?,?,?)', repo, 'Synthetic repository', '', member, 1);
const addMember = (db, role = 'owner') => prepare(db, 'INSERT INTO members VALUES(?,?,?,?)', repo, member, email, role);
const role = db => prepare(db, 'SELECT role FROM members WHERE repo=? AND uid=?', repo, member).first();
const setRole = (db, role) =>
  prepare(db, "UPDATE members SET role=? WHERE repo=? AND email=? AND role!='owner'", role, repo, email);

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

  test('d1_member_role_constraint rejects invalid inserts and updates without changing membership', async context => {
    const db = await database(context);
    await addRepo(db).run();
    for (const [value, error] of [['invalid', /CHECK constraint failed/], [null, /NOT NULL constraint failed/]]) {
      await assert.rejects(addMember(db, value).run(), error);
      assert.equal(await role(db), null);
      assert.equal((await setRole(db, value).run()).meta.changes, 0);
    }

    await addMember(db, 'read').run();
    for (const [value, error] of [['invalid', /CHECK constraint failed/], [null, /NOT NULL constraint failed/]]) {
      await assert.rejects(setRole(db, value).run(), error);
      assert.equal((await role(db)).role, 'read');
    }
    assert.equal((await setRole(db, 'write').run()).meta.changes, 1);
    assert.equal((await role(db)).role, 'write');
  });

  test('d1_member_role_constraint rolls back earlier writes in the batch', async context => {
    const db = await database(context);
    await assert.rejects(db.batch([addRepo(db), addMember(db, 'invalid')]), /CHECK constraint failed/);
    assert.equal(await role(db), null);
    // Reusing the same repository ID proves the first write was rolled back.
    assert.equal((await addRepo(db).run()).meta.changes, 1);
  });

  test('d1_invite_and_ticket_constraints reject invalid values without inserting rows', async context => {
    const db = await database(context);
    await addRepo(db).run();
    const invite = role => prepare(db, 'INSERT INTO invites VALUES(?,?,?,?,?,NULL)', 'invite-1', repo, email, role, 10);
    const ticket = kind => prepare(db, 'INSERT INTO tickets VALUES(?,?,?,?,?,?,?,?,?,?,?)',
      'ticket-1', repo, kind, 'Synthetic ticket', '', 'open', null, null, null, email, 1);
    for (const [command, invalid, valid] of [[invite, 'owner', 'read'], [ticket, 'review', 'proposal']]) {
      await assert.rejects(command(invalid).run(), /CHECK constraint failed/);
      await assert.rejects(command(null).run(), /NOT NULL constraint failed/);
      // The same primary key succeeds, proving neither rejected row was inserted.
      assert.equal((await command(valid).run()).meta.changes, 1);
    }
  });
}
