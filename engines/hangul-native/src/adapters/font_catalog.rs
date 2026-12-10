use std::{
    collections::{BTreeSet, HashMap},
    path::PathBuf,
};

use rhwp::{
    error::HwpError,
    model::document::DocInfo,
    renderer::{
        font_environment::{AvailableFontProgram, FontEnvironment},
        font_paths,
    },
};
use sha2::{Digest, Sha256};
use usvg::fontdb::{Database, Family, Query};

/// A document worker scans the installed font programs once. The environment
/// can then be refreshed as the document acquires new font-face declarations.
pub struct FontCatalog {
    database: Database,
    programs: HashMap<String, Option<AvailableFontProgram>>,
}

impl FontCatalog {
    pub fn new(paths: &[PathBuf]) -> Self {
        let mut database = Database::new();
        for directory in font_paths::search_dirs(paths) {
            if directory.is_dir() {
                database.load_fonts_dir(directory);
            }
        }
        Self {
            database,
            programs: HashMap::new(),
        }
    }

    pub fn environment(&mut self, info: &DocInfo) -> Result<Option<FontEnvironment>, HwpError> {
        let mut needed = BTreeSet::new();
        for request in FontEnvironment::document_requests(info) {
            needed.extend(request.primary);
            needed.extend(request.substitute);
            needed.extend(request.public_fallback);
        }
        if needed.len() > 1024 || self.programs.len() > 1024 {
            return Err(HwpError::RenderError("native font catalog limit".into()));
        }
        let mut programs = Vec::new();
        for query in needed {
            let program = self
                .programs
                .entry(query.clone())
                .or_insert_with(|| installed_program(&self.database, &query));
            if let Some(program) = program {
                programs.push(program.clone());
            }
        }
        let snapshot = serde_json::to_string(&programs)
            .map_err(|error| HwpError::RenderError(error.to_string()))?;
        FontEnvironment::from_available_programs(info, &snapshot)
    }
}

fn installed_program(database: &Database, query: &str) -> Option<AvailableFontProgram> {
    let face = database
        .query(&Query {
            families: &[Family::Name(query)],
            ..Default::default()
        })
        .and_then(|id| database.face(id))
        .or_else(|| database.faces().find(|face| face.post_script_name == query))?;

    // Keep rhwp's native substitution precedence for installed faces. An exact
    // PostScript name wins. For equivalent family entries prefer TrueType.
    let face =
        if face.post_script_name == query && !face.families.iter().any(|(name, _)| name == query) {
            face
        } else {
            database
                .faces()
                .filter(|candidate| {
                    candidate.style == face.style
                        && candidate.weight == face.weight
                        && candidate.stretch == face.stretch
                        && candidate
                            .families
                            .iter()
                            .any(|(name, _)| face.families.iter().any(|(other, _)| name == other))
                })
                .min_by_key(|candidate| {
                    database
                        .with_face_data(candidate.id, |bytes, index| {
                            ttf_parser::Face::parse(bytes, index).map_or(2, |program| {
                                if program.tables().glyf.is_some() {
                                    u8::from(bytes.starts_with(b"ttcf"))
                                } else if program.tables().cff.is_some()
                                    || program.tables().cff2.is_some()
                                {
                                    2
                                } else {
                                    3
                                }
                            })
                        })
                        .unwrap_or(2)
                })
                .unwrap_or(face)
        };

    let family = face.families.first()?.0.clone();
    database.with_face_data(face.id, |bytes, index| {
        let collection_face = bytes.starts_with(b"ttcf");
        let offset = if collection_face {
            let record = 12usize.checked_add((index as usize).checked_mul(4)?)?;
            u32::from_be_bytes(bytes.get(record..record + 4)?.try_into().ok()?) as usize
        } else {
            0
        };
        let magic = bytes.get(offset..offset.checked_add(4)?)?;
        let mut digest = Sha256::new();
        digest.update(bytes);
        digest.update(index.to_be_bytes());
        Some(AvailableFontProgram {
            query: query.into(),
            family,
            true_type: matches!(magic, b"\0\x01\0\0" | b"true"),
            open_type_cff: magic == b"OTTO",
            collection_face,
            program_id: digest
                .finalize()
                .iter()
                .map(|byte| format!("{byte:02x}"))
                .collect(),
        })
    })?
}
