"""Check the handoff and actual viewer routes without opening a network socket."""

import argparse
import asyncio
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from run import (
    MCP, MCP_CSV, call, check_downloads, digest, exercise_mcp, isolated_env, make_docx, mcp_session,
    preview_arguments, preview_env, read_web_fixture, require, seed_web, snapshot, write_json,
)
from release_driver import desktop_fixture


ROUTE_CHECK = r"""
import json
from pathlib import Path
import sys

from io import BytesIO
from lxml import html
from PIL import Image, ImageChops

from app import app
from browser_viewer import WORKSPACE_PREFIX

fixture = json.load(sys.stdin)
downloads = Path(sys.argv[1])
client = app.test_client()
assert client.get("/healthz").json["workspace_id"] == fixture["workspace"]
library = WORKSPACE_PREFIX + "/"
document = library + "documents/" + str(fixture["document_id"])
assert fixture["title"] in client.get(library, query_string={"q": fixture["title"]}).get_data(as_text=True)
detail = client.get(document)
assert detail.status_code == 200
for version in ("original", "saved"):
    assert f'<option value="{fixture[version]["id"]}"' in detail.get_data(as_text=True)
comparison = client.get(document + "/compare", query_string=fixture["compare_query"])
assert comparison.status_code == 200
markup = comparison.get_data(as_text=True)
assert f'data-document-id="{fixture["document_id"]}"' in markup
assert f'data-workspace-id="{fixture["workspace"]}"' in markup
for side in ("original", "saved"):
    version = fixture[side]
    identifier = version["id"]
    endpoint = f"{document}/versions/{identifier}"
    assert f'data-preview="{endpoint}/preview"' in markup
    assert f'href="{document}?version={identifier}"' in markup
    detail = client.get(document, query_string={"version": identifier})
    assert detail.status_code == 200
    reader = html.fromstring(detail.get_data(as_text=True))
    assert reader.xpath('//article[@data-preview and @data-version-id=$id]//strong/text()',
                        id=str(identifier)) == [" · ".join(version[key] for key in
                                                           ("branch_name", "version_label", "filename"))]
    opened = reader.xpath('//dialog[@id="history-dialog"]//article[@aria-current="true"]')
    assert len(opened) == 1
    assert opened[0].xpath('.//strong/text()') == [version["version_label"]]
    assert opened[0].xpath('.//a[@href=$href]/@href', href=endpoint + "/file") == [endpoint + "/file"]
    download = client.get(endpoint + "/file")
    assert download.status_code == 200 and download.headers["Content-Disposition"].startswith("attachment;")
    (downloads / f"{side}.docx").write_bytes(download.data)

if fixture["render_preview"]:
    endpoints = [f'{document}/versions/{fixture[side]["id"]}/preview' for side in ("original", "saved")]
    replies = [client.get(endpoint) for endpoint in endpoints]
    for reply in replies:
        assert reply.status_code == 200 and reply.json["pages"] == 1, reply.get_data(as_text=True)
    alignment = client.get(document + "/page-alignment", query_string=fixture["compare_query"])
    assert alignment.status_code == 200 and alignment.json["pairs"] == [[1, 1]], alignment.get_data(as_text=True)
    renderer = "?renderer=poppler" if any(reply.json["requires_poppler"] for reply in replies) else ""
    pages = []
    for endpoint in endpoints:
        image = client.get(endpoint + "/1.png" + renderer)
        assert image.status_code == 200 and image.mimetype == "image/png", image.status_code
        with Image.open(BytesIO(image.data), formats=["PNG"]) as decoded:
            pages.append(decoded.convert("RGB"))
    assert pages[0].size == pages[1].size, "Preview sizes differ"
    assert ImageChops.difference(*pages).getbbox(), "The bold edit did not change the preview pixels"
"""


async def check(args, scratch):
    # Python uses the executable's invocation path to discover pyvenv.cfg.
    python, engine = args.python.absolute(), args.engine.resolve(strict=True)
    require(python.is_file(), "The requested Python executable is missing")
    source = scratch / "desktop"
    runner = scratch / "runner"
    source.mkdir()
    runner.mkdir()
    source_db = source / "documents.sqlite3"
    handoff = source / "handoff.json"
    identity = dict(commit="0" * 40, version="0.0.0", package_sha256="0" * 64)
    database = runner / "copy.sqlite3"
    with (scratch / "mcp.log").open("w+", encoding="utf-8") as log:
        async with mcp_session(python, engine, isolated_env(source, source_db), source, log) as (session, _):
            if args.desktop_fixture:
                # Nontrivial IDs make accidental fixture re-registration detectable.
                await seed_web(session, source)
                manifest = await seed_desktop_handoff(session, source, source_db.name)
                manifest.update(identity, synthetic=True)
            else:
                spec = await seed_web(session, source)
        before = digest(source_db)
        if args.desktop_fixture:
            context = dict(workspace=str(source), database=str(source_db), handoff=str(handoff))
            write_json(handoff, dict(manifest, commit=None))
            check_rejected(desktop_fixture, context, identity, runner, "commit differs")
            write_json(handoff, dict(manifest, database="wrong.sqlite3"))
            check_rejected(desktop_fixture, context, identity, runner, "database differs")
            write_json(handoff, manifest)
            spec = desktop_fixture(context, identity, database)
        else:
            write_json(handoff, dict(spec, **identity, synthetic=True, database=source_db.name))
            check_rejected(snapshot, handoff, dict(identity, package_sha256="1" * 64), runner, "package_sha256 differs")
            spec = snapshot(handoff, identity, database)
        environment = isolated_env(runner, database)
        async with mcp_session(python, engine, environment, runner, log) as (session, _):
            fixture = await read_web_fixture(session, spec)
            if args.desktop_fixture:
                await check_rejected_versions(session, spec)
    query = dict(base=spec["original_version_id"], target=spec["saved_version_id"],
                 branch=fixture["saved"]["branch_name"])
    subprocess.run(
        [str(python), "-E", "-s", "-B", "-c", ROUTE_CHECK, str(runner)],
        cwd=engine, env=preview_env(args, environment),
        input=json.dumps(dict(fixture, compare_query=query, render_preview=args.render_preview)),
        text=True, encoding="utf-8", check=True, timeout=150 if args.render_preview else 30,
    )
    check_downloads(runner, fixture, spec)
    require(digest(source_db) == before, "The desktop handoff database changed")
    if args.stdio:
        for csv_fixture, ids in ((False, MCP), (True, MCP_CSV)):
            mcp_work = scratch / ids[1]
            mcp_work.mkdir()
            cases = {}
            await exercise_mcp(python, engine, isolated_env(mcp_work, mcp_work / "documents.sqlite3"),
                               mcp_work, mcp_work, cases, csv_fixture=csv_fixture)
            require(all(cases.get(case, {}).get("status") == "pass" for case in ids), str(cases))


def check_rejected(loader, source, identity, runner, message):
    destination = runner / "rejected.sqlite3"
    try:
        loader(source, identity, destination)
    except ValueError as error:
        require(message in str(error) and not destination.exists(), str(error))
    else:
        raise AssertionError("Invalid handoff was accepted")


async def check_rejected_versions(session, spec):
    bad_digest = ("0" if spec["saved_sha256"][0] != "0" else "1") + spec["saved_sha256"][1:]
    wrong_version = dict(spec, saved_version_id=spec["original_version_id"])
    for invalid, message in (
        (dict(spec, saved_sha256=bad_digest), "Saved version differs from the desktop digest"),
        (wrong_version, "Desktop handoff IDs do not describe an original and its saved DOCX revision"),
    ):
        try:
            await read_web_fixture(session, invalid)
        except ValueError as error:
            require(str(error) == message, str(error))
        else:
            raise AssertionError(f"Invalid handoff accepted: {message}")


async def seed_desktop_handoff(session, source, database):
    path = source / "gitdoc desktop qa.docx"
    make_docx(path, [])
    base_sha256 = digest(path)
    base = (await call(session, "register_document", title=path.stem, file_path=str(path)))["version"]
    document_id, base_id = base["document_id"], base["id"]
    make_docx(path, [("left ", False), ("new", True), (" right", False)])
    target = (await call(session, "submit_revision", document_id=document_id, base_version_id=base_id,
                         file_path=str(path), reason="Synthetic desktop save"))["version"]
    await call(session, "review_draft", document_id=document_id, version_id=target["id"],
               base_version_id=base_id, action="approve")
    return dict(database=database, document_id=document_id, base_version_id=base_id,
                target_version_id=target["id"], branch="main", base_sha256=base_sha256,
                target_sha256=digest(path), expected_text="left new right")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("python", type=Path)
    parser.add_argument("engine", type=Path)
    parser.add_argument("--render-preview", action="store_true")
    parser.add_argument("--desktop-fixture", action="store_true", help="Validate the controller's desktop handoff shape")
    parser.add_argument("--stdio", action="store_true", help="Also check tool inventory and both MCP editing fixtures")
    preview_arguments(parser)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="gitdoc-route-check-") as directory:
        asyncio.run(check(args, Path(directory).resolve()))
    print("Synthetic handoff, exact version routes and DOCX downloads passed")
    if args.render_preview:
        print("Paired page alignment and changed preview pixels passed")
    if args.stdio:
        print("Stdio tool inventory and DOCX and CSV edit, reopen and rejection passed")
