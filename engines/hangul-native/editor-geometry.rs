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
