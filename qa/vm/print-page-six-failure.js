// Run in the Safari console on the synthetic PDF B viewer, then click Print.
(() => {
  const failedRequest = PRINT_PAGE_REQUEST;
  const {protocol, hostname, pathname, search} = new URL(location.href);
  const version = new URLSearchParams(search).get('version');
  if (protocol !== 'http:' || hostname !== '127.0.0.1' ||
      failedRequest !== `${pathname}/versions/${version}/preview/6.png?print=1`) {
    throw Error('Open the prepared PDF B fixture before injecting the print failure.');
  }
  if (window.restoreGitDocPrintPageSix) return;
  const original = Object.getOwnPropertyDescriptor(HTMLImageElement.prototype, 'src');
  Object.defineProperty(HTMLImageElement.prototype, 'src', {
    ...original,
    set(value) {
      const request = new URL(value, location.href);
      const fail = request.origin === location.origin && request.pathname + request.search === failedRequest;
      original.set.call(this, fail ? 'data:image/png,invalid' : value);
    },
  });
  window.restoreGitDocPrintPageSix = () => {
    Object.defineProperty(HTMLImageElement.prototype, 'src', original);
    delete window.restoreGitDocPrintPageSix;
  };
})();
