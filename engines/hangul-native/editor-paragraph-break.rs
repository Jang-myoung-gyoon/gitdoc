// Included in rhwp's rendering module by build.sh.
pub(crate) struct EditorBreakWindow {
    pub first_page: usize,
    pub first_paragraph: usize,
    pub next_page: usize,
    pub next_paragraph: usize,
    following_rows: Vec<Vec<crate::model::paragraph::LineSeg>>,
}

impl EditorBreakWindow {
    fn following_is_stable(&self, paragraphs: &[Paragraph]) -> bool {
        let following = &paragraphs[self.next_paragraph..];
        !following.is_empty()
            && following.len() == self.following_rows.len()
            && following
                .iter()
                .zip(&self.following_rows)
                .all(|(paragraph, rows)| &paragraph.line_segs == rows)
    }

    fn join(
        &self,
        old: &PaginationResult,
        mut changed: PaginationResult,
        reuse_following: bool,
    ) -> PaginationResult {
        let mut pages = old.pages[..self.first_page].to_vec();
        pages.append(&mut changed.pages);
        if reuse_following {
            // The old pages use paragraph addresses from before the split.
            let hidden = std::mem::take(&mut changed.hidden_empty_paras);
            changed.copy_converged_pages(old, self.next_page, 1);
            changed.hidden_empty_paras.extend(hidden);
            pages.append(&mut changed.pages);
        }
        changed.pages = pages;
        for (index, page) in changed.pages.iter_mut().enumerate() {
            page.page_index = index as u32;
            page.page_number = index as u32 + 1;
        }
        changed
    }
}

impl DocumentCore {
    /// Enter in the resident editor. Hard page breaks can isolate the changed
    /// flow in an ordinary one-column section. Other layouts use the full solver.
    pub fn editor_split_body_paragraph(
        &mut self,
        section: usize,
        paragraph: usize,
        offset: usize,
    ) -> Result<u32, HwpError> {
        self.editor_break_prefix = 0;
        self.editor_break_window = self.editor_plan_break(section, paragraph);
        let result = self.split_paragraph_native(section, paragraph, offset, None);
        self.editor_break_window = None;
        result.map(|_| self.editor_break_prefix)
    }

    fn editor_plan_break(&self, section: usize, paragraph: usize) -> Option<EditorBreakWindow> {
        use crate::model::{page::BindingMethod, style::HeadType};
        use crate::renderer::pagination::PageItem;

        let [body] = self.document.sections.as_slice() else {
            return None;
        };
        let [layout] = self.pagination.as_slice() else {
            return None;
        };
        let def = &body.section_def;
        let profile = self.effective_layout_profile();
        if section != 0
            || self.batch_mode
            || self.dirty_sections.first() != Some(&false)
            || paragraph == 0
            || layout.pages.len() < 2
            || def.cell_grid().is_some()
            || def.hide_empty_line
            || def.page_num > 1
            || def.page_num_type != 0
            || def.page_def.binding != BindingMethod::SingleSided
            || def.text_direction != 0
            || !def.master_pages.is_empty()
            || !layout.hidden_empty_paras.is_empty()
            || !layout.wrap_around_paras.is_empty()
            || !layout.pre_emitted_host_paras.is_empty()
            || profile.hwp3_layout()
            || profile.hwp3_native_layout()
            || body.trailing_lists.is_some()
            || !Self::editor_break_profile_is_local(&body.paragraphs, &self.styles, self.dpi)
            || Self::find_initial_column_def(&body.paragraphs).column_count > 1
        {
            return None;
        }
        if body.paragraphs.iter().enumerate().any(|(index, item)| {
            let style = self.styles.para_styles.get(item.para_shape_id as usize);
            item.controls.iter().any(|control| {
                index != 0 || !matches!(control, Control::SectionDef(_) | Control::ColumnDef(_))
            }) || style.is_some_and(|style| {
                style.keep_with_next
                    || style.border_connect
                    || style.page_break_before
                    || !matches!(style.head_type, HeadType::None)
            }) || index != 0
                && !matches!(
                    item.column_type,
                    ColumnBreakType::None | ColumnBreakType::Page
                )
        }) {
            return None;
        }

        // A synthetic break or a page starting in a split row cannot restart
        // this layout independently of the preceding page.
        let hard_start = |index: usize| {
            let page = &layout.pages[index];
            let [column] = page.column_contents.as_slice() else {
                return None;
            };
            let PageItem::FullParagraph { para_index } = column.items.first()? else {
                return None;
            };
            let item = body.paragraphs.get(*para_index)?;
            (item.column_type == ColumnBreakType::Page
                && !item.page_break_synthesized
                && !item.text.trim().is_empty()
                && column.start_height == 0.0
                && item
                    .line_segs
                    .first()
                    .is_none_or(|line| line.vertical_pos == 0))
            .then_some(*para_index)
        };
        let (first_page, first_paragraph) = (1..layout.pages.len()).rev().find_map(|page| {
            hard_start(page)
                    .filter(|&index| index < paragraph)
                .map(|index| (page, index))
        })?;
        // Nothing on the preserved pages can refer to the reflowed paragraphs.
        if layout.pages[..first_page]
            .iter()
            .flat_map(|page| &page.column_contents)
            .flat_map(|column| &column.items)
            .any(|item| item.para_index() >= first_paragraph)
        {
            return None;
        }
        let (next_page, next) = ((first_page + 1)..layout.pages.len())
            .find_map(|page| {
                hard_start(page)
                    .filter(|&index| index > paragraph)
                    .map(|index| (page, index))
            })
            .filter(|&(page, index)| {
                layout.pages[page..]
                    .iter()
                    .flat_map(|page| &page.column_contents)
                    .flat_map(|column| &column.items)
                    .all(|item| item.para_index() >= index)
            })
            .unwrap_or((layout.pages.len(), body.paragraphs.len()));
        Some(EditorBreakWindow {
            first_page,
            first_paragraph,
            next_page,
            next_paragraph: next + 1,
            following_rows: body.paragraphs[next..]
                .iter()
                .map(|item| item.line_segs.clone())
                .collect(),
        })
    }

    fn editor_break_profile_is_local(
        paragraphs: &[Paragraph],
        styles: &crate::renderer::style_resolver::ResolvedStyleSet,
        dpi: f64,
    ) -> bool {
        !crate::renderer::stored_line_ladder_is_uniform_filler(paragraphs, styles)
            && !crate::renderer::typeset::ladder_spacing_omitted_signature(paragraphs, styles, dpi)
    }
}
