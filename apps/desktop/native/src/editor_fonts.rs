use eframe::egui::{
    Color32, Context, FontData, FontDefinitions, FontFamily, FontId, Galley, Id, Stroke, Ui, text,
};
use serde_json::Value;
use std::{collections::BTreeMap, env, fs, path::PathBuf, sync::Arc};

const BASE: &str = "gitdoc-base-font-definitions";
const FONT_LIMIT: usize = 80 * 1024 * 1024;
pub const PREVIEW_ALIAS: &str = "gitdoc-current-font-preview";

#[derive(Clone, Debug, serde::Deserialize)]
pub struct Span(pub usize, pub String, pub f32, pub Option<[u8; 3]>);

#[derive(Clone, Copy, Default, PartialEq, Eq)]
pub struct RunEffects {
    pub italic: Option<bool>,
    pub underline: bool,
    pub strike: bool,
}

struct Face {
    data: Arc<FontData>,
    family: FontFamily,
    slanted: bool,
}

pub struct PreviewFont {
    pub name: String,
    key: String,
    face: Face,
}

fn source_key(source: &Value) -> Option<(&str, u32, String)> {
    let path = source["path"].as_str()?;
    let index = source["index"].as_u64().unwrap_or(0) as u32;
    Some((path, index, format!("gitdoc-document-face:{path}#{index}")))
}

fn load_face(path: &str, index: u32, key: &str, source: &Value, budget: usize) -> Option<Face> {
    if source["size"].as_u64()? > budget as u64 {
        return None;
    }
    let bytes = fs::read(path).ok()?;
    if bytes.len() > budget {
        return None;
    }
    let face = ttf_parser::Face::parse(&bytes, index).ok()?;
    let slanted = face.is_italic() || face.is_oblique();
    let mut data = FontData::from_owned(bytes);
    data.index = index;
    Some(Face {
        data: Arc::new(data),
        family: FontFamily::Name(key.into()),
        slanted,
    })
}

impl PreviewFont {
    pub fn load(source: &Value) -> Option<Self> {
        let name = source["family"].as_str()?.to_owned();
        let (path, index, key) = source_key(source)?;
        let face = load_face(path, index, &key, source, FONT_LIMIT)?;
        Some(Self { name, key, face })
    }
}

#[derive(Default)]
pub struct Fonts {
    resources: BTreeMap<String, Face>,
    names: BTreeMap<String, (String, String)>,
}

pub fn remember_base(ctx: &Context, definitions: &FontDefinitions) {
    ctx.data_mut(|data| data.insert_temp(Id::new(BASE), definitions.clone()));
}

fn base(ctx: &Context) -> Option<FontDefinitions> {
    ctx.data(|data| data.get_temp(Id::new(BASE)))
}

impl Fonts {
    pub fn update(&mut self, ctx: &Context, value: &Value, retain_unused: bool) {
        let old_keys: Vec<_> = self.resources.keys().cloned().collect();
        let mut previous = std::mem::take(&mut self.resources);
        let mut names = BTreeMap::new();
        let mut used = 0;
        for (name, source) in value.as_object().into_iter().flatten() {
            let Some((path, index, key)) = source_key(source) else {
                continue;
            };
            if !self.resources.contains_key(&key) {
                let Some(face) = previous.remove(&key)
                    .or_else(|| load_face(path, index, &key, source, FONT_LIMIT - used))
                else {
                    continue;
                };
                if face.data.font.len() > FONT_LIMIT - used {
                    continue;
                }
                used += face.data.font.len();
                self.resources.insert(key.clone(), face);
            }
            let label = source["label"].as_str().unwrap_or(name).to_owned();
            names.insert(name.clone(), (key, label));
        }
        if retain_unused {
            for (key, face) in previous {
                let bytes = face.data.font.len();
                if bytes <= FONT_LIMIT - used {
                    used += bytes;
                    self.resources.insert(key, face);
                }
            }
        }
        if !self.resources.keys().eq(old_keys.iter()) {
            self.refresh(ctx);
        }
        self.names = names;
    }

    pub fn show_preview(&mut self, ctx: &Context, preview: PreviewFont) -> bool {
        let already_loaded = self.resources.contains_key(&preview.key);
        if !already_loaded {
            let used: usize = self.resources.values().map(|face| face.data.font.len()).sum();
            if used + preview.face.data.font.len() > FONT_LIMIT {
                return false;
            }
            self.resources.insert(preview.key.clone(), preview.face);
            self.refresh(ctx);
        }
        self.names.insert(PREVIEW_ALIAS.into(), (preview.key, preview.name));
        true
    }

    pub fn clear_preview(&mut self, ctx: &Context) {
        if let Some((key, _)) = self.names.remove(PREVIEW_ALIAS)
            && !self.names.values().any(|(existing, _)| existing == &key)
        {
            self.resources.remove(&key);
            self.refresh(ctx);
        }
    }

    fn refresh(&self, ctx: &Context) {
        let Some(mut definitions) = base(ctx) else {
            return;
        };
        let fallback = definitions.families.get(&FontFamily::Proportional)
            .cloned().unwrap_or_default();
        for (key, face) in &self.resources {
            definitions.font_data.insert(key.clone(), Arc::clone(&face.data));
            definitions.families.insert(face.family.clone(),
                std::iter::once(key.clone()).chain(fallback.iter().cloned()).collect());
        }
        ctx.set_fonts(definitions);
    }

    pub fn reset(&mut self, ctx: &Context) {
        if !self.resources.is_empty()
            && let Some(definitions) = base(ctx)
        {
            ctx.set_fonts(definitions);
        }
        self.resources.clear();
        self.names.clear();
    }

    pub fn label<'a>(&'a self, name: &'a str) -> &'a str {
        self.names.get(name).map_or(name, |(_, label)| label)
    }

    pub fn layout(
        &self,
        ui: &Ui,
        input: &str,
        reference: &str,
        spans: &[Span],
        scale: f32,
        fallback: FontId,
        color: Color32,
        width: f32,
        justify: bool,
        raster_prefix: usize,
        sizes: &[Option<u16>],
        effects: &[RunEffects],
    ) -> Arc<Galley> {
        let mut job = text::LayoutJob::default();
        job.wrap.max_width = width;
        job.justify = justify;
        if spans.is_empty() && sizes.is_empty() && effects.is_empty() {
            job.append(input, 0.0, text::TextFormat::simple(fallback, color));
        } else {
            let families = ui.fonts(|fonts| fonts.families());
            let mut styles: Vec<_> = spans
                .iter()
                .map(|Span(_, name, size, ink)| {
                    let face = self
                        .names
                        .get(name)
                        .and_then(|(key, _)| self.resources.get(key))
                        .filter(|face| families.contains(&face.family));
                    let family = face.map_or_else(|| fallback.family.clone(), |face| face.family.clone());
                    let size = if size.is_finite() && *size > 0.0 {
                        (size * scale).clamp(4.0, 160.0)
                    } else {
                        fallback.size
                    };
                    let color = if color == Color32::TRANSPARENT {
                        color
                    } else {
                        ink.map_or(color, |[r, g, b]| Color32::from_rgb(r, g, b))
                    };
                    (text::TextFormat::simple(FontId::new(size, family), color), face.is_some_and(|face| face.slanted))
                })
                .collect();

            if styles.is_empty() {
                styles.push((text::TextFormat::simple(fallback.clone(), color), false));
            }
            let indices = (!spans.is_empty()).then(|| style_offsets(reference, input));
            let style_at = |i| {
                let span = indices.as_ref().map_or(0, |index| {
                    spans.partition_point(|span| span.0 <= index(i)).saturating_sub(1)
                });
                (span, i < raster_prefix, sizes.get(i).copied().flatten(),
                    effects.get(i).copied().unwrap_or_default())
            };
            let mut append = |start, end, (index, raster, size, effects): (usize, bool, Option<u16>, RunEffects)| {
                let (mut format, slanted) = styles[index].clone();
                if let Some(points) = size {
                    format.font_id.size = (f32::from(points) * scale).clamp(4.0, 160.0);
                }
                if let Some(italic) = effects.italic {
                    format.italics = italic && !slanted;
                    if !italic && slanted {
                        // The saved PDF face still has the italic style that the draft removed.
                        format.font_id.family = fallback.family.clone();
                    }
                }
                if raster {
                    format.color = Color32::TRANSPARENT;
                }
                if format.color != Color32::TRANSPARENT && (effects.underline || effects.strike) {
                    let stroke = Stroke::new((format.font_id.size / 16.0).max(1.0), format.color);
                    if effects.underline {
                        format.underline = stroke;
                    }
                    if effects.strike {
                        format.strikethrough = stroke;
                    }
                }
                job.append(&input[start..end], 0.0, format);
            };
            let mut first = 0;
            let mut style = style_at(0);
            for (index, (byte, _)) in input.char_indices().enumerate().skip(1) {
                let next = style_at(index);
                if next != style {
                    append(first, byte, style);
                    first = byte;
                    style = next;
                }
            }
            append(first, input.len(), style);
        }
        ui.fonts_mut(|fonts| fonts.layout_job(job))
    }
}

// Map a character in a draft back to the style it inherits in the previous text.
pub(crate) fn style_offsets(reference: &str, input: &str) -> impl Fn(usize) -> usize + use<> {
    let (prefix, old_suffix, new_suffix) = change_bounds(reference, input);
    let inserted = multiline_insertion_offsets(reference, input);
    move |i| {
        if let Some(index) = inserted.as_ref().and_then(|map| map.get(i)) {
            *index
        } else if i < prefix {
            i
        } else if i >= new_suffix {
            old_suffix + i - new_suffix
        } else if old_suffix > prefix {
            prefix
        } else {
            prefix.saturating_sub(1)
        }
    }
}

pub fn preview_spans(
    reference: &str,
    submitted: &str,
    original: &[Span],
    selection: std::ops::Range<usize>,
    default_size: f32,
) -> Vec<Span> {
    let index_at = style_offsets(reference, submitted);
    let mut decorated: Vec<Span> = Vec::new();
    for index in 0..submitted.chars().count().max(1) {
        let prior = original.partition_point(|span| span.0 <= index_at(index));
        let mut style = original.get(prior.saturating_sub(1)).cloned()
            .unwrap_or_else(|| Span(index, String::new(), default_size, None));
        style.0 = index;
        if selection.contains(&index) {
            style.1 = PREVIEW_ALIAS.into();
        }
        if decorated.last().is_none_or(|last| (last.1.as_str(), last.2, last.3) != (style.1.as_str(), style.2, style.3)) {
            decorated.push(style);
        }
    }
    decorated
}

fn multiline_insertion_offsets(before: &str, after: &str) -> Option<Vec<usize>> {
    if after.len() <= before.len()
        || after.bytes().filter(|byte| *byte == b'\n').count() <= before.bytes().filter(|byte| *byte == b'\n').count()
    {
        return None;
    }
    // Anchor the unchanged suffix before matching insertions. The first typed
    // character on a new line can equal the next original character.
    let (_, old_suffix, new_suffix) = change_bounds(before, after);
    let mut original = before.chars().take(old_suffix).enumerate().peekable();
    let mut last = 0;
    let mut offsets = Vec::new();
    for character in after.chars().take(new_suffix) {
        if let Some(&(index, old)) = original.peek()
            && old == character
        {
            last = index;
            original.next();
        }
        offsets.push(last);
    }
    offsets.extend(old_suffix..before.chars().count());
    original.peek().is_none().then_some(offsets)
}

pub(crate) fn change_bounds(before: &str, after: &str) -> (usize, usize, usize) {
    let prefix = before
        .chars()
        .zip(after.chars())
        .take_while(|(a, b)| a == b)
        .count();
    let old = before.chars().count();
    let new = after.chars().count();
    let suffix = before
        .chars()
        .rev()
        .zip(after.chars().rev())
        .take((old.min(new)).saturating_sub(prefix))
        .take_while(|(a, b)| a == b)
        .count();
    (prefix, old - suffix, new - suffix)
}

#[cfg(test)]
mod tests {
    use super::{change_bounds, multiline_insertion_offsets};

    #[test]
    fn insertion_and_replacement_keep_unicode_suffix_indexes() {
        assert_eq!(change_bounds("원본 Arial", "원본 새😀 Arial"), (3, 3, 6));
        assert_eq!(change_bounds("Bold normal", "새 normal"), (0, 4, 1));
        assert_eq!(change_bounds("한글", "한글"), (2, 2, 2));
    }

    #[test]
    fn separate_line_breaks_keep_each_original_font_run() {
        assert_eq!(
            multiline_insertion_offsets("한A글B", "한\nA글\nB"),
            Some(vec![0, 0, 1, 2, 2, 3]),
        );
        assert_eq!(
            multiline_insertion_offsets("가나 다라 마바", "가나\n첫 다라\n둘 마바"),
            Some(vec![0, 1, 1, 1, 2, 3, 4, 4, 4, 5, 6, 7]),
        );
        assert_eq!(
            multiline_insertion_offsets("가나다라마바", "가나다라\n마줄마바"),
            Some(vec![0, 1, 2, 3, 3, 3, 3, 4, 5]),
        );
        assert_eq!(multiline_insertion_offsets("한A글B", "한\n바뀐B"), None);
    }
}

pub(crate) fn font_directories() -> Vec<PathBuf> {
    let home = env::var_os("HOME").map(PathBuf::from);
    let mut dirs: Vec<_> = env::var_os("DOCVERS_FONT_DIRS")
        .map(|value| env::split_paths(&value).collect())
        .unwrap_or_default();
    if cfg!(target_os = "macos") {
        dirs.extend(home.map(|path| path.join("Library/Fonts")));
        dirs.extend(
            [
                "/Library/Fonts",
                "/System/Library/Fonts",
                "/System/Library/Fonts/Supplemental",
            ]
            .map(PathBuf::from),
        );
    } else if cfg!(windows) {
        dirs.extend(
            env::var_os("LOCALAPPDATA")
                .map(|path| PathBuf::from(path).join("Microsoft/Windows/Fonts")),
        );
        dirs.push(
            PathBuf::from(env::var_os("WINDIR").unwrap_or_else(|| "C:\\Windows".into()))
                .join("Fonts"),
        );
    } else {
        dirs.extend(home.map(|path| path.join(".local/share/fonts")));
        dirs.extend(
            [
                "/usr/share/fonts",
                "/usr/local/share/fonts",
                "/usr/share/fonts/opentype/noto",
                "/usr/share/fonts/truetype/dejavu",
            ]
            .map(PathBuf::from),
        );
    }
    dirs.retain(|path| path.is_dir());
    dirs
}
