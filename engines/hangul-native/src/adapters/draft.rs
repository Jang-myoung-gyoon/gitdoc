//! Transient body edits share the committed document's editing and page renderer.
use super::{Outcome, Session, body_insert, integer};
use rhwp::{DocumentCore, document_core::native_interaction::NativeTextPosition};
use serde_json::{Value, json};
use std::time::Instant;

#[derive(PartialEq, Eq)]
pub(super) struct TextEdit {
    pub section: usize,
    pub paragraph: usize,
    pub first: usize,
    pub last: usize,
    pub original: String,
    pub inserted: String,
}

impl TextEdit {
    pub fn parse(request: &Value) -> Outcome<Self> {
        let text = |key| {
            request[key]
                .as_str()
                .ok_or_else(|| format!("invalid {key}"))
        };
        let edit = Self {
            section: integer(request, "section")?.try_into()?,
            paragraph: integer(request, "paragraph")?.try_into()?,
            first: integer(request, "first")?.try_into()?,
            last: integer(request, "last")?.try_into()?,
            original: text("text")?.to_owned(),
            inserted: text("insert")?.to_owned(),
        };
        if edit.first > edit.last
            || edit.last > edit.original.chars().count()
            || edit.inserted.chars().count() > 20_000
            || !body_insert::preserves_breaks(&edit.original, edit.first, edit.last, &edit.inserted)
        {
            return Err("unsupported body text edit".into());
        }
        Ok(edit)
    }

    pub fn position(&self, offset: usize) -> Outcome<NativeTextPosition> {
        Ok(NativeTextPosition {
            section: self.section.try_into()?,
            paragraph: self.paragraph.try_into()?,
            scalar_offset: offset.try_into()?,
            cell_path: vec![],
        })
    }

    pub fn validate_base(&self, doc: &DocumentCore) -> Outcome<()> {
        let paragraph = doc
            .document()
            .sections
            .get(self.section)
            .and_then(|s| s.paragraphs.get(self.paragraph))
            .filter(|p| p.text == self.original)
            .ok_or("stale target text")?;
        if self.original.contains('\n') && !body_insert::has_scalar_addresses(paragraph) {
            return Err("unsupported body control or text address".into());
        }
        doc.check_native_interaction_support(&self.position(self.first)?)?;
        Ok(())
    }

    fn no_change(&self) -> bool {
        self.first == self.last && self.inserted.is_empty()
    }

    pub fn apply(&self, doc: &mut DocumentCore) -> Outcome<&'static str> {
        let Self {
            section,
            paragraph,
            first,
            last,
            original,
            inserted,
        } = self;
        let styles = original.contains('\n').then(|| {
            let before = &doc.document().sections[*section].paragraphs[*paragraph];
            body_insert::character_styles(before).collect::<Vec<_>>()
        });
        let model = &doc.document().sections[*section].paragraphs[*paragraph];
        let layout_update = if last - first <= 8
            && inserted.chars().count() <= 8
            && model.line_segs.len() == 1
            && model.controls.is_empty()
            && model.field_ranges.is_empty()
            && model.tab_extended.is_empty()
            && !original.contains('\n')
        {
            let reply: Value = serde_json::from_str(&doc.replace_body_text_local_native(
                *section, *paragraph, *first, last - first, inserted,
            )?)?;
            if reply["layoutReused"] == true {
                "reuse-placements"
            } else {
                "section-text-flow-changed"
            }
        } else {
            if last > first {
                doc.delete_text_native(*section, *paragraph, *first, last - first)?;
            }
            if !inserted.is_empty() {
                doc.insert_text_native(*section, *paragraph, *first, inserted)?;
            }
            "section-complex-text-replacement"
        };
        let expected = original
            .chars()
            .take(*first)
            .chain(inserted.chars())
            .chain(original.chars().skip(*last));
        let after = &doc.document().sections[*section].paragraphs[*paragraph];
        if after.text.chars().ne(expected)
            || styles.is_some_and(|styles| {
                !body_insert::preserves_styles(after, &styles, *first, *last, inserted.chars().count())
            })
        {
            return Err("native text edit diverged".into());
        }
        if !(1..=128).contains(&doc.page_count()) {
            return Err("page limit".into());
        }
        Ok(layout_update)
    }

    fn overlay(&self, range: &Value) -> Outcome<Value> {
        if range.is_null() {
            return Ok(Value::Null);
        }
        let [first, last] = range
            .as_array()
            .map(Vec::as_slice)
            .ok_or("invalid overlay")?
        else {
            return Err("invalid overlay range".into());
        };
        let first = first.as_u64().ok_or("invalid overlay start")?;
        let last = last.as_u64().ok_or("invalid overlay end")?;
        let len = self.original.chars().count() - (self.last - self.first)
            + self.inserted.chars().count();
        if first > last || last > len as u64 {
            return Err("overlay outside draft paragraph".into());
        }
        Ok(
            json!({"section": self.section, "paragraph": self.paragraph, "first": first, "last": last}),
        )
    }
}

pub(super) struct Draft {
    pub edit: TextEdit,
    snapshot: Option<u32>,
    damage: Value,
    layout_update: &'static str,
}

impl Draft {
    fn apply(doc: &mut DocumentCore, edit: TextEdit) -> Outcome<Self> {
        if edit.no_change() {
            return Ok(Self {
                edit,
                snapshot: None,
                damage: json!({"pages": []}),
                layout_update: "unchanged",
            });
        }
        let address = [(edit.section, edit.paragraph)];
        let old_pages = doc
            .editor_cached_pages_covering_paragraphs(&address)
            .ok_or("draft target has no page")?;
        let old_count = doc.page_count();
        let old_flow = doc.document().sections[edit.section].paragraphs[edit.paragraph]
            .line_segs
            .clone();
        let snapshot = doc.save_snapshot_native();
        let layout_update = edit.apply(doc)?;
        let pages = doc.editor_cached_pages_covering_paragraphs(&address).unwrap_or_default();
        let new_flow = &doc.document().sections[edit.section].paragraphs[edit.paragraph].line_segs;
        let same_count = old_count == doc.page_count();
        let stable = same_count
            && old_pages == pages
            && old_flow.len() == new_flow.len()
            && old_flow.into_iter().zip(new_flow).all(|(mut old, new)| {
                old.text_start = new.text_start;
                old == *new
            });
        // When flow changes, consumers invalidate from the first affected page through
        // the end, including any pages removed by the edit. Only the requested page is rasterized.
        let damage = if stable {
            json!({"pages": pages})
        } else if same_count {
            json!({"fromPage": old_pages.iter().chain(&pages).min().copied().unwrap_or(0)})
        } else {
            // A total-page field can change even on a page preceding the target.
            json!({"fromPage": 0})
        };
        Ok(Self {
            edit,
            snapshot: Some(snapshot),
            damage,
            layout_update,
        })
    }
}

impl Session {
    pub fn render_committed_preview(
        &mut self, page: u32, catalog: bool, caret: &Value,
    ) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let Some(base) = self.draft.as_ref().and_then(|draft| draft.snapshot) else {
            return self.render(page, catalog, caret, true, &Value::Null);
        };
        // Passive scroll previews use committed layout and leave the draft available for promotion.
        let composed = self.doc.save_snapshot_native();
        let result = self.doc.restore_snapshot_native(base)
            .map_err(Into::into)
            .and_then(|_| self.render(page, catalog, caret, true, &Value::Null));
        let restored = self.doc.restore_snapshot_native(composed);
        self.doc.discard_snapshot_native(composed);
        restored?;
        result
    }

    pub fn discard_draft(&mut self) -> Outcome<()> {
        if let Some(snapshot) = self.draft.take().and_then(|draft| draft.snapshot) {
            self.doc.restore_snapshot_native(snapshot)?;
            self.doc.discard_snapshot_native(snapshot);
        }
        Ok(())
    }

    pub fn apply_committed_text(&mut self, edit: TextEdit) -> Outcome<&'static str> {
        if self.draft.as_ref().is_some_and(|draft| draft.edit == edit) {
            let draft = self.draft.take().expect("matching draft");
            if let Some(snapshot) = draft.snapshot {
                self.doc.discard_snapshot_native(snapshot);
            }
            return Ok(draft.layout_update);
        }
        self.discard_draft()?;
        edit.validate_base(&self.doc)?;
        edit.apply(&mut self.doc)
    }

    pub fn render_draft(&mut self, request: &Value) -> Outcome<(Value, Vec<u8>, Vec<u8>)> {
        let started = Instant::now();
        let trees_before = rhwp::diagnostics::perf_counters::thread_page_tree_builds();
        let generation = integer(request, "generation")?;
        if generation <= self.draft_generation {
            return Ok((
                json!({"revision": self.revision, "generation": generation, "rejected": true}),
                vec![],
                vec![],
            ));
        }
        let edit = TextEdit::parse(request)?;
        let selection = edit.overlay(&request["selection"])?;
        let composition = edit.overlay(&request["composition"])?;
        let mut page = integer(request, "page")?.try_into()?;
        // Keep the composed layout for geometry-only requests and exact promotion.
        if self.draft.as_ref().is_none_or(|draft| draft.edit != edit) {
            self.discard_draft()?;
            if edit.validate_base(&self.doc).is_err() {
                return Ok((
                    json!({"revision": self.revision, "generation": generation, "rejected": true}),
                    vec![],
                    vec![],
                ));
            }
            self.draft = Some(Draft::apply(&mut self.doc, edit)?);
        }
        self.draft_generation = generation;
        let draft = self.draft.as_ref().unwrap();
        let mut focus = Value::Null;
        if let Some(offset) = request["focus"].as_u64() {
            let position = draft.edit.position(offset.try_into()?)?;
            let caret = self.doc.native_caret_rect(&position)?;
            if request["followCaret"] == true {
                page = caret.page;
            }
            focus = json!(caret);
        }
        let edit_ms = started.elapsed().as_secs_f64() * 1000.0;
        let damage = draft.damage.clone();
        let layout_update = draft.layout_update;
        let (mut frame, xml, pixels) = self.render(page, false, &selection, true, &Value::Null)?;
        let page = integer(&frame["geometry"], "page")?.try_into()?;
        frame["generation"] = json!(generation);
        frame["damage"] = damage;
        frame["focus"] = focus;
        frame["composition"] = if composition.is_null() {
            Value::Null
        } else {
            self.caret(page, &composition)?
        };
        frame["treeBuilds"] =
            json!(rhwp::diagnostics::perf_counters::thread_page_tree_builds() - trees_before);
        frame["timings"]["draftMs"] = json!(edit_ms);
        frame["timings"]["exports"] = json!(0);
        frame["timings"]["layoutUpdate"] = json!(layout_update);
        Ok((frame, xml, pixels))
    }
}
