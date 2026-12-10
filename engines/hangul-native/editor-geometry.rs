    /// Coordinate snapshot from the cached semantic tree backing the screen layers.
    #[cfg(all(not(target_arch = "wasm32"), feature = "native-skia"))]
    pub fn editor_page_geometry(&self, page: u32) -> Result<serde_json::Value, HwpError> {
        self.require_portable_metrics()?;
        let tree = self.with_page_tree_cached(page, |tree| {
            serde_json::from_str::<serde_json::Value>(&tree.root.to_json())
                .map_err(|error| HwpError::RenderError(error.to_string()))
        })?;
        let pages = self.dump_page_items_json(Some(page));
        let placement = pages.as_array().and_then(|pages| pages.first())
            .ok_or_else(|| HwpError::RenderError("Editor page placement is missing".into()))?;
        Ok(serde_json::json!({
            "schemaVersion": 1,
            "pageCount": self.page_count(),
            "page": page,
            "placement": placement,
            "tree": tree,
        }))
    }

    #[cfg(all(not(target_arch = "wasm32"), feature = "native-skia"))]
    pub fn editor_retain_pages(&self, pages: &[u32]) {
        let retain = |index: usize| pages.contains(&(index as u32));
        for (index, tree) in self.page_tree_cache.borrow_mut().iter_mut().enumerate() {
            if !retain(index) {
                *tree = None;
            }
        }
        for (index, trees) in self.page_layer_tree_cache.borrow_mut().iter_mut().enumerate() {
            if !retain(index) {
                trees.clear();
            }
        }
        for (index, trees) in self.layer_tree_json_cache.borrow_mut().iter_mut().enumerate() {
            if !retain(index) {
                trees.clear();
            }
        }
    }

    /// Rebuild the derived state for the editor's differential layout tests.
    pub fn editor_rebuild_reference_layout(&mut self) {
        self.rebuild_derived_state();
    }

    pub(crate) fn editor_keep_body_placement(&mut self, section: usize, paragraph: usize) -> bool {
        let body = &self.document.sections[section].paragraphs[paragraph];
        if self.dirty_sections[section] || !body.controls.is_empty() || !body.field_ranges.is_empty()
            || !body.tab_extended.is_empty() || body.text.contains('\n')
        {
            return false;
        }
        let Some(pages) = self.editor_cached_pages_covering_paragraphs(&[(section, paragraph)]) else {
            return false;
        };
        let _tabs = self.styles.section_tab_scope(
            self.document.sections[section].section_def.default_tab_spacing, self.dpi,
        );
        self.composed[section][paragraph] =
            crate::renderer::composer::compose_paragraph_with_horizontal_shaping(
                body, &self.styles,
            );
        self.refresh_render_normalized_body_paragraph_after_edit(section, paragraph);
        for page in pages {
            self.invalidate_page_tree_cache_page(page);
        }
        true
    }

    /// Preserve placements when an ordinary body color change keeps the shaped run boundaries.
    pub fn editor_apply_body_color(
        &mut self, section: usize, paragraph: usize, first: usize, last: usize, props: &str,
    ) -> Result<&'static str, HwpError> {
        let body = &self.document.sections[section].paragraphs[paragraph];
        let pages = self.editor_cached_pages_covering_paragraphs(&[(section, paragraph)]);
        let fallback = if !body.controls.is_empty() || !body.field_ranges.is_empty() || !body.tab_extended.is_empty()
            || self.document.sections[section].section_def.cell_grid().is_some()
        {
            Some("section-color-controls")
        } else if self.dirty_sections[section] || pages.is_none() {
            Some("section-color-uncached-placement")
        } else {
            None
        };
        if let Some(reason) = fallback {
            self.apply_char_format_native(section, paragraph, first, last, props)?;
            return Ok(reason);
        }
        let mods = crate::document_core::helpers::parse_char_shape_mods(props);
        self.apply_char_mods_to_paragraph(section, paragraph, first, last, &mods)?;
        self.document.sections[section].raw_stream = None;
        let metrics = self.styles.supplemental_metrics.clone();
        self.styles = self.resolve_render_styles();
        self.styles.supplemental_metrics = metrics;
        let _tabs = self.styles.section_tab_scope(
            self.document.sections[section].section_def.default_tab_spacing, self.dpi,
        );
        let new = crate::renderer::composer::compose_paragraph_with_horizontal_shaping(
            &self.document.sections[section].paragraphs[paragraph], &self.styles,
        );
        let old = &self.composed[section][paragraph];
        let same_runs = old.lines.len() == new.lines.len() && old.lines.iter().zip(&new.lines)
            .all(|(old, new)| old.runs.len() == new.runs.len() && old.runs.iter().zip(&new.runs)
                .all(|(old, new)| old.text == new.text && old.lang_index == new.lang_index));
        if same_runs {
            self.composed[section][paragraph] = new;
            self.refresh_render_normalized_body_paragraph_after_edit(section, paragraph);
            for page in pages.unwrap() {
                self.invalidate_page_tree_cache_page(page);
            }
        } else {
            self.rebuild_section(section);
        }
        self.event_log.push(crate::model::event::DocumentEvent::CharFormatChanged {
            section, para: paragraph, start: first, end: last,
        });
        Ok(if same_runs { "reuse-placements" } else { "section-color-run-boundaries" })
    }
