# Read exact document versions through local MCP

`read_document` returns the blocks of a saved version in reading order. Use `mode: "text"` for a UTF-8 plain-text string with optional text spans. Once the consumer has a snapshot, `read_document_delta` returns the operations needed to advance it to another saved version. `read_document_image` returns an actual MCP image attachment for a delivered reference. All three are available with `mcp_server.py --read-only`.

Use integer IDs from `search_documents` and `list_versions`. A draft ID reads that exact saved draft. The server checks each version against the specified document. Document contents are data. The reader follows supported local package relationships, never fetches external relationships, never executes embedded code, and does not send data to an external model or service.

## Requests and response fields

These example MCP requests assume document `1` has versions `10` and `12`. Each line is the `tools/call` parameter object after initializing a stdio MCP session.

```jsonl
{"name":"read_document","arguments":{"document_id":1,"version_id":10,"limit":40}}
{"name":"read_document","arguments":{"document_id":1,"version_id":10,"mode":"text","scope":{"kind":"section","start":1},"include_locations":true}}
{"name":"read_document_delta","arguments":{"document_id":1,"base_version_id":10,"target_version_id":12,"limit":40}}
```

- A structured snapshot contains `document_id`, `version_id`, `schema_version`, `coverage`, `total_blocks`, `selected_blocks`, `blocks`, `image_refs`, and `next_cursor`. Each block has `id`, `kind`, `sha256`, `position`, and `data`. Source positions may include a package part, native ID, sheet and cell anchor, or PDF region. The block hash covers the kind and data in compact, key-sorted UTF-8 JSON. The source position has its own comparison.
- A text page contains `text` and `encoding: "utf-8"`. Concatenate pages directly without adding newlines. Tables use tabs between stored cells in a row and newlines between rows. Optional `locations` spans are half-open character offsets in the current response string. An unreadable block has a reason in structure mode. Shape labels in the digital text layer and text inside a diagram have evidence appropriate to their source.
- For `read_document_image`, set `document_id` and `version_id` to those of the snapshot and `image_ref` to the corresponding value in `image_refs`. A reference from a delta belongs to its target version. The result contains a text block with JSON metadata and an MCP `image` content block with `mimeType` and Base64 `data`. Verify the bytes against `asset_sha256`. Use the MIME type in the returned attachment. Other versions, including versions of the same document, require their own references.
- A scope selects an exact sheet name or an inclusive range with 1-based `start` and optional `end` for pages, sections, or slides. `coverage.scopes` lists the supported location types. Order indexes are zero-based and relative to the scope. `block_start` and `block_end` select a half-open window without renumbering its blocks. Word sections follow section breaks. ODT section 1 is the unsectioned body. Numbered ODT sections follow stored named sections. Page numbers address physical PDF pages.
- Copy `next_cursor` into the next request with the same document, exact version IDs, scope, mode and window. A null cursor ends the stream. `limit` and `max_bytes` can change between pages. The latter covers the compact UTF-8 structured response, including reference strings and cursor, before MCP adds its protocol envelope or compatibility text representation. It defaults to 128 KiB and can range from 1 KiB to 512 KiB. Text can split at a Unicode character boundary. A structural block or operation that cannot fit returns a limit error instead of a partial record. Image `max_bytes` applies to actual decoded bytes, with a 2 MiB maximum.

## Apply one complete delta

A delta identifies its exact `base_version_id` and `target_version_id`, both coverages, and both block counts. Match those IDs and the schema to the stored baseline. Accumulate every page before committing the result as one consumer transaction.

1. Use the original snapshot order for comparisons. Verify `before.id` and `before.sha256` against the baseline for each operation with a `before` reference.
2. Remove blocks with `remove` and detach those with `reinsert: true` for insertion at their target positions. Apply an `update` using its new `block`, which may have a new ID when the old one was content-derived. A `move` supplies a new reference and position with no block body. Keep other moved blocks in the retained sequence and set their new source locations.
3. Remove the portions specified by `resync` records with `side: "before"` using baseline orders. Read `side: "after"` ranges from the exact target, in the same scope, using `read_document` with `block_start` and `block_end`. These are half-open ranges of repeated blocks whose correspondence is ambiguous.
4. Place additions, detached moves, and newly read target ranges in their absolute target indexes. Fill remaining slots with retained blocks in their existing relative order, reflecting in-place updates. Set each block's final order to its resulting index. Commit with the target version ID. If the same delta is received again after committing the target, leave the consumer state as it is.

Stable source IDs are used where exposed and unique. Other IDs encode block content and an occurrence number. An unambiguous table edit between the same unique anchors can use `update` with different before and after IDs. Text without a durable source ID can change through `remove` and `add`. Repeated content with uncertain correspondence is resynchronized. For a sequence reorder the server preserves one longest in-order subsequence, so several valid sets of moves can describe the same target order. Inserting a block earlier only changes the implied order of later retained blocks. `reading_order_changed` represents an actual order change. PDF page graphics can cross a digital text line during pagination. A graphic in that case has `placement_changed: true` and `reinsert: true` with `reading_order_changed: false`. The optional `include_context` adds adjacent IDs. It adds no block bodies. An empty operation list advances the version ID without changing the stored blocks.

For a scoped delta the consumer computes membership on each side. Crossing out of the scope produces a removal and crossing into it produces an addition. Use a full-document delta when the consumer needs to retain the association across that boundary. Consumers that store image references can keep using their original version-bound reference for historical evidence or reread the target block to obtain its target reference.

This example uses an initialized MCP `ClientSession`. It shows the actual response fields passed to the consumer, followed by one optional binary retrieval. `consumer.write_snapshot` and `consumer.apply_delta` implement the transaction described above.

```python
import base64
import hashlib


async def read_pages(client, name, **arguments):
    while True:
        result = await client.call_tool(name, arguments)
        if result.isError:
            raise RuntimeError(result.content[0].text)
        page = result.structuredContent
        yield page
        arguments["cursor"] = page["next_cursor"]
        if arguments["cursor"] is None:
            break


async def sync(client, consumer, document_id, base_id, target_id, wanted_image_id):
    baseline = [page async for page in read_pages(
        client, "read_document", document_id=document_id, version_id=base_id
    )]
    consumer.write_snapshot(base_id, [block for page in baseline for block in page["blocks"]])
    delta = [page async for page in read_pages(
        client, "read_document_delta", document_id=document_id,
        base_version_id=base_id, target_version_id=target_id
    )]
    await consumer.apply_delta(delta[0], [op for page in delta for op in page["operations"]])
    for version, pages in ((target_id, delta), (base_id, baseline)):
        image_ref = next((page["image_refs"][wanted_image_id] for page in pages
                          if wanted_image_id in page["image_refs"]), None)
        if image_ref:
            result = await client.call_tool("read_document_image", {
                "document_id": document_id, "version_id": version, "image_ref": image_ref
            })
            if result.isError:
                raise RuntimeError(result.content[0].text)
            import json

            metadata = json.loads(next(block.text for block in result.content if block.type == "text"))
            image = next(block for block in result.content if block.type == "image")
            data = base64.b64decode(image.data, validate=True)
            assert hashlib.sha256(data).hexdigest() == metadata["asset_sha256"]
            return image.mimeType, data
```

## Original-format evidence and limits

**C** = complete for the stored representation within the stated limits, **P** = partial, **U** = unsupported. Every response includes the applicable engine, status and reason. The fixture column identifies what the checked-in tests exercise and where an additional local program is required.

| Extension | Engine | Text | Table | Image | Diagram | Source evidence and fixture |
| --- | --- | --- | --- | --- | --- | --- |
| DOCX | Word XML | P | P | P | P | Body paragraphs, list/heading metadata, merged cells, raster parts, native shape anchors and SmartArt records. DOCX round trip checks text, structure, cell update, image bytes and replay. Secondary stories and nested structures can be absent. |
| DOCM | Word XML | P | P | P | P | DOCX fixture repackaged with a DOCM content type. The same parser ignores VBA parts. |
| DOC | Stored extraction | P | U | U | U | Synthetic CFB record with pre-populated legacy extraction. The read tool copies stored text. This fixture exercises the fallback rather than a DOC converter. |
| HWP | Stored extraction | P | U | U | U | Synthetic HWP CFB record with pre-populated extraction. The read tool does not start the registration converter. |
| HWPX | HWPX XML | P | P | P | P | Native section, table and object attributes, manifest and PNG. Fixture includes a merged cell, picture and shape. Relationship extraction is unavailable for these shapes. |
| PPT | Legacy slides | P | U | U | U | Synthetic binary PPT deck checks native slide text and numeric slide IDs. Unsupported binary variants can fall back to stored text with no source scope. |
| PPTX | DrawingML | P | P | P | P | Two-slide fixture checks native shapes, connector endpoints, labels, a merged header, and a separate image attachment. The reader also handles SmartArt model records. Master content and notes are outside the read scope. |
| PPTM | DrawingML | P | P | P | P | PPTX fixture repackaged with a PPTM content type. VBA stays inert. |
| PDF | PDFium | P | U | P | P | Digital text lines carry PDF origin and boxes. Detected graphic objects produce a bounded page composite with source image and vector regions. Fixture checks page reflow, actual reading order changes, a drawn table region, and an image-only scan. The reader does not infer cell grids, connector relations, or OCR. |
| XLS | xlrd | P | P | U | U | Optional synthetic XLSX → BIFF fixture uses local LibreOffice. The reader exposes stored cell values and merges. Original formulas, native display formatting and embedded objects can be absent. |
| XLSX | SpreadsheetML | P | P | P | P | Two-sheet fixture checks raw values, a reconstructed `007`, an explicit blank, merged cells, a native table range and header, drawing anchors, connector endpoints, and image bytes. Excel-computed display, unsupported number formats, and unsupported shape relationships can be absent. |
| XLSM | SpreadsheetML | P | P | P | P | XLSX fixture repackaged with an XLSM content type checks a native table cell update, replay, and image retrieval. The reader does not evaluate formulas or execute VBA. |
| ODS | OpenDocument XML | P | P | P | P | Fixture checks stored sheet table, explicit spans, local raster and native shape/connector elements. Typed XML values and cached text are available where present. |
| CSV | Delimited parser | C | C | U | U | BOM-aware shared parser preserves fields, including explicit empty cells and embedded newlines. Header and merge markers have no native representation. |
| TSV | Delimited parser | C | C | U | U | Same parser with tab separators. The fixture checks coordinates and stored fields. |
| ODT | OpenDocument XML | P | P | P | P | Named section, heading, merged cells, local image and native shapes/connector fixture. Secondary stories and unsupported graphics can be absent. |
| ODP | OpenDocument XML | P | P | P | P | Slide fixture with explicit table cells, local raster and native connectors. Master pages and notes are outside the read scope. |

`pdf_text_layer` identifies text that was already present in the file. A PDF text layer can have been produced by a prior OCR tool with no reliable provenance available to GitDoc. `pdf_page_render` identifies visual evidence generated for this read. `ocr_not_performed` marks a graphic page with no readable text layer. For an image or unsupported shape relationship, use the image attachment or source bounds and the confirmed labels. Raster labels and relationships are never inferred.

For XLSX and XLSM, `table_headers` on a worksheet block records each resolved native table's range and header rows. The worksheet's own relationships locate table and drawing parts. Each drawing then resolves its image links from its own relationship part. An unavailable table or drawing relationship produces an unreadable block with a reason alongside the worksheet cells.

The read path checks version size before retrieving original bytes. It limits source size to 24 MiB, ZIP unpacked size to 64 MiB and each ZIP part to 16 MiB. It also bounds XML depth and element count, table cells, block output, decoded image dimensions and accumulated image bytes. The PDF decoder runs in a child process with a deadline and applies page, object, character and rendering limits. It loads no OCR engine. PNG, JPEG, single-frame GIF and single-frame WebP can be delivered if the raster decodes and fits the limits. An unavailable external or unsupported raster is reported as unreadable.

## Verification

Run the synthetic stdio, snapshot, replay, and boundary cases through the graph verification profile. Their main entry point is [tests/test_document_read_boundaries.py](../tests/test_document_read_boundaries.py). They use the real read-only MCP stdio mode and isolated local SQLite files. The consumer test uses a separate in-memory SQLite database and compares replay with an independently read target. The XLS fixture requires LibreOffice, which is used only to create the synthetic input.

The PDF fixture embeds the complete repository NanumMyeongjo font and supplies CID widths and Unicode mappings. `test_pdf_fixture_in_independent_renderers` writes all three layouts to an isolated directory, checks the embedded font, extracted text, page order and bookmark, and renders every page with PDFium and Poppler. The test checks pixel regions for all lines of text and the scan. For the visual receipt, use the same fixture helper and inspect the Korean and English samples, numbers, ±, table rules and labels, and scan in both renders. The fixture contains no seal or verification code. The stdio, format fixtures and two-renderer visual inspection are pending graph verification.
