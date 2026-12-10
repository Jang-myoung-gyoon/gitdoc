// D1 boundary for the Hub business scenarios. Unknown SQL fails immediately.
const columns = {
  repos: 'id name description owner created',
  members: 'repo uid email role',
  invites: 'id repo email role expires accepted',
  branches: 'repo name parent created',
  tickets: 'id repo kind title body status source target path actor created',
  comments: 'id ticket body actor created',
  activity: 'id repo actor event detail created',
};
const checkedValues = {
  members: ['role', ['owner', 'write', 'read']],
  invites: ['role', ['write', 'read']],
  tickets: ['kind', ['issue', 'proposal']],
};

const document = (repo, branch, path, state) => ({repo, branch, path, state, rev: 0, head: null, head_rev: null});
const key = (...parts) => JSON.stringify(parts);
const summary = (row, fields) => row && Object.fromEntries(fields.split(' ').map(field => [field, row[field]]));
const matching = (table, fields) => [...table.values()].filter(row =>
  Object.entries(fields).every(([field, value]) => row[field] === value));
const desc = (a, b) => b.created - a.created;
const granted = (state, repo, uid) => ['owner', 'write'].includes(state.members.get(key(repo, uid))?.role);

const queries = new Map();
function query(sql, handler) {
  queries.set(sql, handler);
}
function write(sql, handler) {
  query(sql, (state, ...args) => {
    const changes = handler(state, ...args);
    state.changes = changes;
    return {meta: {changes}};
  });
}
function insert(table, id, row) {
  if (table.has(id)) throw new Error('duplicate row');
  table.set(id, row);
  return 1;
}
function update(row, fields) {
  if (!row) return 0;
  Object.assign(row, fields);
  return 1;
}
function checkValue(table, row) {
  const constraint = checkedValues[table];
  if (!constraint) return;
  const [field, values] = constraint;
  if (row[field] === null) throw new Error(`NOT NULL constraint failed: ${table}.${field}`);
  if (!values.includes(row[field])) throw new Error(`CHECK constraint failed: ${table}.${field}`);
}
for (const [table, names] of Object.entries(columns)) {
  const fields = names.split(' ');
  const values = fields.map(field => table === 'invites' && field === 'accepted' ? 'NULL' : '?');
  write(`INSERT INTO ${table} VALUES(${values.join(',')})`, (state, ...args) => {
    const row = Object.fromEntries(fields.map((field, i) => [field, args[i] ?? null]));
    const id = table === 'members' ? key(row.repo, row.uid) :
      table === 'branches' ? key(row.repo, row.name) : row.id;
    checkValue(table, row);
    return insert(state[table], id, row);
  });
}

query('SELECT r.id,r.name,r.description,m.role,(SELECT COUNT(*) FROM stars WHERE repo=r.id) AS stars, EXISTS(SELECT 1 FROM stars WHERE repo=r.id AND uid=m.uid) AS starred FROM repos r JOIN members m ON m.repo=r.id WHERE m.uid=? ORDER BY r.created DESC LIMIT 100',
  (s, uid) => [...s.repos.values()].sort(desc).filter(r => s.members.has(key(r.id, uid))).slice(0, 100)
    .map(r => ({...summary(r, 'id name description'), role: s.members.get(key(r.id, uid)).role,
      stars: matching(s.stars, {repo: r.id}).length, starred: Number(s.stars.has(key(r.id, uid)))})));
query('SELECT role FROM members WHERE repo=? AND uid=?', (s, repo, uid) => summary(s.members.get(key(repo, uid)), 'role'));
query('SELECT id,name,description,created FROM repos WHERE id=?', (s, repo) => summary(s.repos.get(repo), 'id name description created'));
query('SELECT name,parent FROM branches WHERE repo=? ORDER BY created', (s, repo) =>
  matching(s.branches, {repo}).sort((a, b) => a.created - b.created).map(r => summary(r, 'name parent')));
query('SELECT email,role FROM members WHERE repo=? ORDER BY role,email', (s, repo) =>
  matching(s.members, {repo}).sort((a, b) => a.role.localeCompare(b.role) || a.email.localeCompare(b.email))
    .map(r => summary(r, 'email role')));
for (const [table, fields] of [
  ['tickets', 'id kind title status actor source target path'],
  ['releases', 'tag commit_id notes created'],
  ['activity', 'actor event detail created'],
]) {
  query(`SELECT ${fields.replaceAll(' ', ',')} FROM ${table} WHERE repo=? ORDER BY created DESC LIMIT 100`,
    (s, repo) => matching(s[table], {repo}).sort(desc).slice(0, 100).map(r => summary(r, fields)));
}

query('SELECT * FROM invites WHERE id=? AND email=? AND expires>? AND accepted IS NULL', (s, id, email, now) => {
  const row = s.invites.get(id);
  return row?.email === email && row.expires > now && row.accepted === null ? row : null;
});
write('UPDATE invites SET accepted=? WHERE id=? AND accepted IS NULL AND expires>?', (s, accepted, id, now) => {
  const row = s.invites.get(id);
  return update(row?.accepted === null && row.expires > now ? row : null, {accepted});
});
write('INSERT INTO members SELECT repo,?,?,role FROM invites WHERE id=? AND changes()=1 ON CONFLICT(repo,uid) DO NOTHING',
  (s, uid, email, id) => {
    const row = s.invites.get(id);
    if (!row || s.changes !== 1 || s.members.has(key(row.repo, uid))) return 0;
    return insert(s.members, key(row.repo, uid), {repo: row.repo, uid, email, role: row.role});
  });
write("DELETE FROM members WHERE repo=? AND email=? AND role!='owner'", (s, repo, email) => {
  const rows = matching(s.members, {repo, email}).filter(row => row.role !== 'owner');
  rows.forEach(({uid}) => s.members.delete(key(repo, uid)));
  return rows.length;
});
write("UPDATE members SET role=? WHERE repo=? AND email=? AND role!='owner'", (s, role, repo, email) => {
  const rows = matching(s.members, {repo, email}).filter(row => row.role !== 'owner');
  if (rows.length) checkValue('members', {role});
  rows.forEach(row => update(row, {role}));
  return rows.length;
});

query('SELECT * FROM documents WHERE repo=? AND branch=? AND path=?', (s, ...scope) => s.documents.get(key(...scope)));
query('SELECT path FROM documents WHERE repo=? AND branch=? LIMIT 100', (s, repo, branch) =>
  matching(s.documents, {repo, branch}).slice(0, 100).map(r => summary(r, 'path')));
query('SELECT path,rev,head,head_rev FROM documents WHERE repo=? AND branch=? ORDER BY path LIMIT 100', (s, repo, branch) =>
  matching(s.documents, {repo, branch}).sort((a, b) => a.path.localeCompare(b.path)).slice(0, 100)
    .map(r => summary(r, 'path rev head head_rev')));
write('INSERT OR IGNORE INTO documents(repo,branch,path,state) SELECT ?,?,?,? WHERE EXISTS(SELECT 1 FROM branches WHERE repo=? AND name=?)',
  (s, repo, branch, path, state, branchRepo, name) => {
    if (!s.branches.has(key(branchRepo, name)) || s.documents.has(key(repo, branch, path))) return 0;
    return insert(s.documents, key(repo, branch, path), document(repo, branch, path, state));
  });
const permission = "EXISTS(SELECT 1 FROM members WHERE repo=? AND uid=? AND role IN('owner','write'))";
write('UPDATE documents SET state=?,rev=rev+1 WHERE repo=? AND branch=? AND path=? AND rev=? AND ' + permission,
  (s, state, repo, branch, path, rev, accessRepo, uid) => {
    const row = s.documents.get(key(repo, branch, path));
    return update(row?.rev === rev && granted(s, accessRepo, uid) ? row : null, {state, rev: rev + 1});
  });
write('INSERT INTO commits SELECT ?,repo,branch,path,head,state,?,?,? FROM documents WHERE repo=? AND branch=? AND path=? AND rev=? AND head_rev IS ? AND ' + permission,
  (s, id, message, actor, created, repo, branch, path, rev, headRev, accessRepo, uid) => {
    const row = s.documents.get(key(repo, branch, path));
    if (row?.rev !== rev || row.head_rev !== headRev || !granted(s, accessRepo, uid)) return 0;
    return insert(s.commits, id, {id, repo, branch, path, parent: row.head, state: row.state, message, actor, created});
  });
write('UPDATE documents SET head=?,head_rev=rev WHERE repo=? AND branch=? AND path=? AND EXISTS(SELECT 1 FROM commits WHERE id=?)',
  (s, head, repo, branch, path, id) => {
    const row = s.documents.get(key(repo, branch, path));
    return update(s.commits.has(id) ? row : null, {head, head_rev: row?.rev});
  });
for (const event of ['document.checkpoint', 'proposal.merged']) {
  write(`INSERT INTO activity SELECT ?,?,?,'${event}',?,? WHERE EXISTS(SELECT 1 FROM commits WHERE id=?)`,
    (s, id, repo, actor, value, created, commit) => s.commits.has(commit)
      ? insert(s.activity, id, {id, repo, actor, event, detail: value, created}) : 0);
}
query('SELECT id,parent,message,actor,created FROM commits WHERE repo=? AND branch=? AND path=? ORDER BY created DESC,id DESC LIMIT 100',
  (s, repo, branch, path) => matching(s.commits, {repo, branch, path}).sort((a, b) => desc(a, b) || b.id.localeCompare(a.id))
    .slice(0, 100).map(r => summary(r, 'id parent message actor created')));
query('SELECT id,path,state FROM commits WHERE repo=? AND id=?', (s, repo, id) =>
  summary(matching(s.commits, {repo, id})[0], 'id path state'));
query('SELECT name FROM branches WHERE repo=? LIMIT 50', (s, repo) =>
  matching(s.branches, {repo}).slice(0, 50).map(r => summary(r, 'name')));
query('SELECT name FROM branches WHERE repo=? AND name=?', (s, repo, name) => summary(s.branches.get(key(repo, name)), 'name'));
write('INSERT INTO documents(repo,branch,path,state) SELECT repo,?,path,state FROM documents WHERE repo=? AND branch=?',
  (s, branch, repo, parent) => matching(s.documents, {repo, branch: parent}).reduce((n, row) =>
    n + insert(s.documents, key(repo, branch, row.path), document(repo, branch, row.path, row.state)), 0));

query('SELECT * FROM tickets WHERE repo=? AND id=?', (s, repo, id) => matching(s.tickets, {repo, id})[0]);
query('SELECT body,actor,created FROM comments WHERE ticket=? ORDER BY created LIMIT 100', (s, ticket) =>
  matching(s.comments, {ticket}).sort((a, b) => a.created - b.created).slice(0, 100).map(r => summary(r, 'body actor created')));
write("UPDATE tickets SET status=? WHERE repo=? AND id=? AND status!='merged'", (s, status, repo, id) => {
  const row = matching(s.tickets, {repo, id})[0];
  return update(row?.status !== 'merged' ? row : null, {status});
});
write("INSERT INTO commits SELECT ?,d.repo,d.branch,d.path,d.head,?,?,?,? FROM documents d JOIN documents s ON s.repo=d.repo AND s.path=d.path AND s.branch=? JOIN tickets t ON t.id=? AND t.status='open' WHERE d.repo=? AND d.branch=? AND d.path=? AND d.rev=? AND s.rev=?",
  (s, id, state, message, actor, created, source, ticket, repo, branch, path, targetRev, sourceRev) => {
    const row = s.documents.get(key(repo, branch, path));
    const from = s.documents.get(key(repo, source, path));
    if (s.tickets.get(ticket)?.status !== 'open' || row?.rev !== targetRev || from?.rev !== sourceRev) return 0;
    return insert(s.commits, id, {id, repo, branch, path, parent: row.head, state, message, actor, created});
  });
write('UPDATE documents SET state=?,rev=?,head=?,head_rev=? WHERE repo=? AND branch=? AND path=? AND EXISTS(SELECT 1 FROM commits WHERE id=?)',
  (s, state, rev, head, head_rev, repo, branch, path, id) =>
    update(s.commits.has(id) ? s.documents.get(key(repo, branch, path)) : null, {state, rev, head, head_rev}));
write("UPDATE tickets SET status='merged' WHERE id=? AND EXISTS(SELECT 1 FROM commits WHERE id=?)", (s, ticket, id) =>
  update(s.commits.has(id) ? s.tickets.get(ticket) : null, {status: 'merged'}));
write('INSERT OR IGNORE INTO releases SELECT repo,?,id,?,? FROM commits WHERE repo=? AND id=?', (s, tag, notes, created, repo, id) =>
  s.commits.get(id)?.repo === repo && !s.releases.has(key(repo, tag))
    ? insert(s.releases, key(repo, tag), {repo, tag, commit_id: id, notes, created}) : 0);
write('INSERT OR IGNORE INTO stars VALUES(?,?)', (s, repo, uid) =>
  s.stars.has(key(repo, uid)) ? 0 : insert(s.stars, key(repo, uid), {repo, uid}));
write('DELETE FROM stars WHERE repo=? AND uid=?', (s, repo, uid) => Number(s.stars.delete(key(repo, uid))));

export function memoryD1() {
  const tables = [...Object.keys(columns), 'documents', 'commits', 'releases', 'stars'];
  let state = {...Object.fromEntries(tables.map(name => [name, new Map()])), changes: 0};
  return {
    prepare(sql) {
      const handler = queries.get(sql);
      if (!handler) throw new Error(`unmodeled D1 statement: ${sql}`);
      return {bind(...args) {
        return {
          async first() { return structuredClone(handler(state, ...args) ?? null); },
          async all() { return {results: structuredClone(handler(state, ...args))}; },
          syncRun() { return handler(state, ...args); },
          async run() { return this.syncRun(); },
        };
      }};
    },
    async batch(commands) {
      const previous = structuredClone(state);
      try {
        return commands.map(command => command.syncRun());
      } catch (error) {
        state = previous;
        throw error;
      }
    },
  };
}
