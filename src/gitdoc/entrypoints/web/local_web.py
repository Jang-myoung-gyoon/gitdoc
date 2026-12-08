"""Launch the optional local HTTP adapter with a private legacy backend."""

import hmac
import secrets
import signal
import subprocess
from threading import Thread

from werkzeug.serving import make_server
from werkzeug.wrappers import Response

from browser_viewer import HOST, WORKSPACE_PREFIX


def run_axum(app, executable, port):
    key = secrets.token_hex(32)

    def legacy_backend(environ, start_response):
        presented = environ.pop("HTTP_X_GITDOC_LOCAL_BACKEND", "")
        if not hmac.compare_digest(presented.encode("latin-1"), key.encode("ascii")):
            return Response(status=403)(environ, start_response)
        return app(environ, start_response)

    with make_server(HOST, 0, legacy_backend, threaded=True) as backend:
        process = subprocess.Popen(
            [executable, str(port), str(backend.server_port), WORKSPACE_PREFIX],
            stdin=subprocess.PIPE, start_new_session=True,
        )
        server = Thread(target=backend.serve_forever)
        server.start()

        def stop(_signum, _frame):
            raise KeyboardInterrupt

        previous = signal.signal(signal.SIGTERM, stop)
        try:
            try:
                process.stdin.write(key.encode("ascii") + b"\n")
                process.stdin.flush()
            except BrokenPipeError:
                pass
            return process.wait()
        except KeyboardInterrupt:
            return 0
        finally:
            signal.signal(signal.SIGTERM, previous)
            # EOF stops the listener even if the launcher is killed by its supervisor.
            try:
                process.stdin.close()
            except BrokenPipeError:
                pass
            try:
                process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                process.kill()
                process.wait()
            backend.shutdown()
            server.join()
