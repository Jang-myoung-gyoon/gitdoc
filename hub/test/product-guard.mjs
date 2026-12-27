import {registerHooks} from 'node:module';

const attempts = {sqlite: 0, child_process: 0, native: 0};

function reject(kind) {
  attempts[kind]++;
  throw new Error(`Hub product checks attempted to use ${kind}`);
}

function inspectModule(name) {
  const builtin = typeof name === 'string' ? name.replace(/^node:/, '') : name;
  if (builtin === 'sqlite') reject('sqlite');
  if (builtin === 'child_process' || builtin === 'cluster') reject('child_process');
  if (typeof builtin === 'string' && builtin.endsWith('.node')) {
    reject('native');
  }
}

const getBuiltinModule = process.getBuiltinModule;
process.getBuiltinModule = function (name) {
  inspectModule(name);
  return getBuiltinModule.call(this, name);
};
process.dlopen = () => reject('native');

registerHooks({
  resolve(specifier, context, nextResolve) {
    inspectModule(specifier);
    return nextResolve(specifier, context);
  },
});
process.on('exit', () => {
  const counts = Object.entries(attempts).map(([kind, count]) => `${kind}_attempts=${count}`);
  console.error(`GitDoc Hub product guard active=true ${counts.join(' ')}`);
  if (Object.values(attempts).some(Boolean)) process.exitCode = 1;
});
