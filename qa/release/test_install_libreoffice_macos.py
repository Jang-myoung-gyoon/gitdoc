import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest


SCRIPT = Path(__file__).with_name("install-libreoffice-macos.sh").resolve()
PIN = "66524a2350123ab7dfd48c76be86f3e8e371fb2e2acb606cd0e734e9aa455454"
PACKAGE = "libreoffice/stable/26.8.3/mac/aarch64/LibreOffice_26.8.3_MacOS_aarch64.dmg"
MIRRORS = [
    f"https://ftp.osuosl.org/pub/tdf/{PACKAGE}",
    f"https://mirror.fcix.net/tdf/{PACKAGE}",
    f"https://ftp.gwdg.de/pub/tdf/{PACKAGE}",
]


@unittest.skipUnless(os.name == "posix", "requires Bash and POSIX command stubs")
class InstallLibreOfficeMacOSTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="gitdoc office ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.commands = self.root / "bin"
        self.commands.mkdir()
        self.output = self.root / "github-output"
        self.attempts = self.root / "attempts"
        self.mounts = self.root / "mounts"
        self.stub("curl", r"""
import json
import os
from pathlib import Path
import sys

args = sys.argv[1:]
assert args[0] == "--disable"
assert args[args.index("--proto") + 1] == "=https"
assert "--location" not in args
image = Path(args[args.index("--output") + 1])
assert not image.exists(), "failed download survived into the next attempt"
url = args[-1]
with open(os.environ["QA_ATTEMPTS"], "a") as log:
    print(url, file=log)
body, http_status, exit_status, effective = json.loads(os.environ["QA_DOWNLOADS"])[url]
if body is not None:
    image.write_text(body)
print(args[args.index("--write-out") + 1]
      .replace("%{http_code}", http_status).replace("%{url_effective}", effective))
if exit_status:
    print("curl diagnostic with private-token", file=sys.stderr)
sys.exit(exit_status)
""")
        self.stub("shasum", f"""
import hashlib
import sys

assert sys.argv[1:] == ["-a", "256"]
body = sys.stdin.buffer.read()
digest = "{PIN}" if body == b"pinned package" else hashlib.sha256(body).hexdigest()
print(digest + "  -")
""")
        self.stub("hdiutil", """
import os
from pathlib import Path
import sys

if sys.argv[1] == "attach":
    assert Path(sys.argv[-1]).read_bytes() == b"pinned package"
    with open(os.environ["QA_MOUNTS"], "a") as log:
        print("attached", file=log)
""")
        self.stub("ditto", """
from pathlib import Path
import sys

office = Path(sys.argv[-1]) / "Contents/MacOS/soffice"
office.parent.mkdir(parents=True)
office.touch(mode=0o700)
""")

    def stub(self, name, body):
        executable = self.commands / name
        executable.write_text(f"#!/usr/bin/env python3\n{body}", encoding="utf-8")
        executable.chmod(0o700)

    def run_helper(self, downloads):
        result = subprocess.run(
            ["bash", SCRIPT],
            env={
                **os.environ,
                "PATH": os.pathsep.join((str(self.commands), str(Path(sys.executable).parent),
                                         os.environ.get("PATH", os.defpath))),
                "RUNNER_TEMP": str(self.root),
                "GITHUB_OUTPUT": str(self.output),
                "QA_ATTEMPTS": str(self.attempts),
                "QA_MOUNTS": str(self.mounts),
                "QA_DOWNLOADS": json.dumps(dict(zip(MIRRORS, downloads))),
            },
            capture_output=True,
            text=True,
            timeout=15,
        )
        self.assertEqual(list(self.root.glob("gitdoc-office.*/*.dmg")), [])
        return result

    def test_wrong_hash_is_discarded_and_next_official_mirror_is_verified(self):
        result = self.run_helper([
            ("stale package", "200", 0, MIRRORS[0]),
            ("pinned package", "200", 0, MIRRORS[1]),
        ])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.attempts.read_text().splitlines(), MIRRORS[:2])
        stale_hash = hashlib.sha256(b"stale package").hexdigest()
        self.assertIn(f"effective_url={MIRRORS[0]} curl_status=0 sha256={stale_hash}", result.stderr)
        self.assertIn(f"effective_url={MIRRORS[1]} sha256={PIN}", result.stdout)
        self.assertEqual(self.mounts.read_text().splitlines(), ["attached"])
        key, office = self.output.read_text().strip().split("=", 1)
        self.assertEqual(key, "soffice")
        self.assertTrue(os.access(office, os.X_OK))

    def test_first_mirror_success_stops_downloads(self):
        result = self.run_helper([("pinned package", "200", 0, MIRRORS[0])])

        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(self.attempts.read_text().splitlines(), MIRRORS[:1])

    def test_failed_transfer_redirect_and_unexpected_url_never_mount(self):
        result = self.run_helper([
            ("partial download", "200", 18, MIRRORS[0]),
            ("pinned package", "302", 0, MIRRORS[1] + "?token=private-token#private-fragment"),
            ("pinned package", "200", 0, "https://user:private-token@other.invalid/private-path"),
        ])

        self.assertEqual(result.returncode, 1, result.stderr)
        self.assertEqual(self.attempts.read_text().splitlines(), MIRRORS)
        partial_hash = hashlib.sha256(b"partial download").hexdigest()
        self.assertIn(f"effective_url={MIRRORS[0]} curl_status=18 sha256={partial_hash}", result.stderr)
        self.assertIn(f"effective_url={MIRRORS[1]} curl_status=0 sha256={PIN} http_status=302", result.stderr)
        self.assertIn(f"effective_url=redacted curl_status=0 sha256={PIN}", result.stderr)
        self.assertIn("No approved mirror supplied", result.stderr)
        for secret in ("private-token", "private-fragment", "private-path"):
            self.assertNotIn(secret, result.stdout + result.stderr)
        self.assertFalse(self.mounts.exists())
        self.assertFalse(self.output.exists())
