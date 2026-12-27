"""Deterministic synthetic storage benchmark.

Run with python -m qa.engine_contracts.benchmark_version_storage.
"""

import io
import json
import random
import sqlite3
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

from PIL import Image

import store
from uploads import prepare_upload

COUNT = 80
CONTENT_TYPES = """<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
<Default Extension="png" ContentType="image/png"/>
<Override PartName="/word/document.xml"
ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>
</Types>"""
REL_TYPES = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
REL_NS = "http://schemas.openxmlformats.org/package/2006/relationships"


def docx_bytes(number, pixels):
    png = io.BytesIO()
    Image.frombytes("RGB", (256, 256), pixels).save(png, format="PNG")
    output = io.BytesIO()
    with ZipFile(output, "w") as package:
        parts = {
            "[Content_Types].xml": CONTENT_TYPES,
            "_rels/.rels": f'<Relationships xmlns="{REL_NS}"><Relationship Id="rId1" '
                           f'Type="{REL_TYPES}/officeDocument" Target="word/document.xml"/></Relationships>',
            "word/document.xml": '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                                 f'<w:body><w:p><w:r><w:t>Synthetic version {number}</w:t></w:r></w:p>'
                                 '</w:body></w:document>',
            "word/_rels/document.xml.rels": f'<Relationships xmlns="{REL_NS}"><Relationship Id="rId1" '
                                            f'Type="{REL_TYPES}/image" Target="media/image.png"/></Relationships>',
            "word/media/image.png": png.getvalue(),
        }
        for name, data in parts.items():
            package.writestr(ZipInfo(name), data, compress_type=ZIP_DEFLATED)
    return output.getvalue()


def make_legacy(originals):
    """Recreate the previous inline schema and populate its BLOBs for comparison."""
    with store.database(write=True) as db:
        db.executemany("UPDATE versions SET legacy_content = ?, content_object = NULL WHERE id = ?",
                       ((data, identifier) for identifier, data in originals.items()))
        db.execute("DROP INDEX version_pack_candidates")
        db.execute("DROP INDEX versions_legacy")
        db.execute("ALTER TABLE versions DROP COLUMN content_object")
        db.execute("ALTER TABLE versions RENAME COLUMN legacy_content TO content")
        db.execute("DROP TABLE version_objects")


def measure(path, unrelated):
    randomizer = random.Random(42)
    pixels = randomizer.randbytes(256 * 256 * 3)
    originals = {}
    with patch.object(store, "DATABASE", path):
        store.initialize()
        with store.database(write=True) as db:
            for number in range(COUNT):
                if unrelated and number:
                    pixels = randomizer.randbytes(len(pixels))
                data = docx_bytes(number, pixels)
                upload = prepare_upload("fixture.docx", data)
                if not number:
                    doc = store.create_document(db, "Benchmark", upload)
                    identifier = store.find_document(db, doc)["current_id"]
                else:
                    identifier = store.append_version(db, store.find_branch(db, doc, "main"), upload,
                                                      "Synthetic revision")
                originals[identifier] = data
        store.reclaim_storage()
        fresh = store.storage_stats()
        assert fresh["database_bytes"] == path.stat().st_size
        make_legacy(originals)
        store.reclaim_storage()
        before = store.storage_stats()
        assert before["database_bytes"] == path.stat().st_size
        store.initialize()
        assert store.optimize_storage() == COUNT
        before_vacuum = store.storage_stats()
        store.reclaim_storage()
        after_vacuum = store.storage_stats()
        assert after_vacuum["database_bytes"] == path.stat().st_size
        with store.database(readonly=True) as db:
            for identifier, data in originals.items():
                assert store.find_version(db, doc, identifier, "content")["content"] == data
            codecs = dict(db.execute("SELECT codec, count(*) FROM version_objects GROUP BY codec"))
            assert db.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert list(db.execute("PRAGMA foreign_key_check")) == []
    return dict(fresh=fresh, inline=before, migrated=before_vacuum, vacuumed=after_vacuum,
                codecs=codecs, exact_matches=len(originals))


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="gitdoc-storage-benchmark-") as folder:
        print(json.dumps({
            "python": sys.version.split()[0],
            "sqlite": sqlite3.sqlite_version,
            "similar": measure(Path(folder) / "similar.sqlite", unrelated=False),
            "unrelated": measure(Path(folder) / "unrelated.sqlite", unrelated=True),
        }, indent=2))
