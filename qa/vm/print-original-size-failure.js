// Run in the Safari console on the synthetic PDF B viewer, then use the original-size save action.
(() => {
  const failedRequest = PRINT_DOWNLOAD_REQUEST;
  const {protocol, hostname, pathname, search} = new URL(location.href);
  const version = new URLSearchParams(search).get('version');
  if (protocol !== 'http:' || hostname !== '127.0.0.1' ||
      failedRequest !== `${pathname}/versions/${version}/preview/export.pdf?print=1&download=1`) {
    throw Error('Open the prepared PDF B fixture before injecting the download failure.');
  }
  if (window.restoreGitDocOriginalSizePDF) return;
  const fetch = window.fetch;
  const failedURL = new URL(failedRequest, location.href).href;
  window.fetch = (input, options) => {
    const url = input instanceof Request ? input.url : new URL(input, location.href).href;
    if (url === failedURL) {
      return Promise.resolve(new Response(JSON.stringify({error: '인쇄용 PDF를 준비할 수 없습니다.'}), {
        status: 422, headers: {'Content-Type': 'application/json'},
      }));
    }
    return fetch(input, options);
  };
  window.restoreGitDocOriginalSizePDF = () => {
    window.fetch = fetch;
    delete window.restoreGitDocOriginalSizePDF;
  };
})();
