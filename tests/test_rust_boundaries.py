"""Deterministic dependency-direction check for every Rust crate in the repository.

Each Rust file belongs to one layer: domain, ports, application, adapters or entrypoints. Inner
layers (domain, ports, application) may use only inner crate modules, the standard library without
I/O-bearing modules, and the crate's listed pure computation crates. Adapters may use any library but
never entry points. Every Rust file must belong to a registered crate, and a fully layered crate
must classify every file, so a moved or new file cannot bypass the check.

Run directly to print violations: python tests/test_rust_boundaries.py
"""

import re
import subprocess
import sys
from bisect import bisect_right
import unittest
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
# These remain external adapter dependencies when built from local sources.
VENDORED_ADAPTERS = (
    "apps/desktop/native/vendor/winit/",
    "apps/desktop/native/vendor/accesskit_macos/",
)
LAYERS = ("domain", "ports", "application", "adapters", "entrypoints")
INNER = {"domain", "ports", "application"}
ALLOWED = {
    "domain": {"domain"},
    "ports": {"domain", "ports"},
    "application": {"domain", "ports", "application"},
    "adapters": {"domain", "ports", "application", "adapters"},
    "entrypoints": set(LAYERS),
}
STD_ROOTS = {"std", "core", "alloc"}
# Standard-library modules that perform I/O, start processes or read the environment.
FORBIDDEN_STD = {"fs", "net", "process", "env", "thread", "os", "path"}
FORBIDDEN_STD_ITEMS = {("io", item) for item in (
    "*", "stdin", "stdout", "stderr", "Stdin", "Stdout", "Stderr",
    "StdinLock", "StdoutLock", "StderrLock",
)}
PRIMITIVES = {
    "bool", "char", "str", "f32", "f64", "i8", "i16", "i32", "i64", "i128", "isize",
    "u8", "u16", "u32", "u64", "u128", "usize",
}


@dataclass(frozen=True)
class Crate:
    directory: str
    roots: tuple
    layers: dict
    default: str | None = None
    pure_crates: frozenset = field(default_factory=frozenset)
    foreign_roots: dict = field(default_factory=dict)


CRATES = (
    Crate("engines/version-reader", ("src/main.rs",), {
        "src/main.rs": "entrypoints",
        "src/domain.rs": "domain",
        "src/ports.rs": "ports",
        "src/application.rs": "application",
        "src/adapters": "adapters",
        "src/entrypoints": "entrypoints",
    }, pure_crates=frozenset({"flate2", "sha2"})),
    Crate("apps/desktop/native", ("src/main.rs", "build.rs"), {
        **dict.fromkeys(("src/paper.rs", "src/frame_identity.rs"), "domain"),
        **dict.fromkeys(("src/main.rs", "build.rs", "src/screen.rs", "src/presentation.rs",
                         "src/presentation", "src/worksheet.rs", "src/office_editor.rs",
                         "src/worksheet_integration.rs", "src/worksheet_roundtrip_qa.rs",
                         "src/text_pixel_qa.rs", "src/hangul_saved_qa.rs", "src/doc_body_qa.rs"), "entrypoints"),
        **dict.fromkeys(("src/agent_setup.rs", "src/bridge.rs", "src/bug_report.rs", "src/editor_fonts.rs",
                         "src/pages.rs", "src/paper_text.rs", "src/pdf_objects.rs", "src/pdf_text_tools.rs",
                         "src/printing.rs", "src/updates.rs", "src/ime_reset.rs",
                         "src/hangul_display_qa.rs"), "adapters"),
    }),
    Crate("apps/local-web", ("src/main.rs",), {
        "src/routing.rs": "domain",
        "src/main.rs": "entrypoints",
    }),
    # build.sh injects the editor-*.rs fragments into the rhwp library. Only those
    # fragments resolve their listed crate:: paths in rhwp.
    Crate("engines/hangul-native", ("src/main.rs", "editor-geometry.rs", "editor-paragraph-break.rs"), {
        "src/main.rs": "entrypoints",
        "src/application.rs": "application",
        "src/ports.rs": "ports",
        "src/size_ranges.rs": "domain",
        "src/adapters": "adapters",
        "editor-geometry.rs": "adapters",
        "editor-paragraph-break.rs": "adapters",
    }, foreign_roots={
        "editor-geometry.rs": {"document_core", "model", "renderer"},
        "editor-paragraph-break.rs": {"model", "renderer"},
    }),
    # The PDF engine wraps lopdf and font shaping for the document application.
    Crate("engines/pdf-tools", ("src/main.rs",), {
        "src/main.rs": "entrypoints",
        "src/docx_layout.rs": "adapters",
        "src/docx_layout": "adapters",
        "src/pdf.rs": "adapters",
    }),
)

RAW_STRING = re.compile(r'b?r(#*)"')
CHAR = re.compile(r"'(?:\\(?:x[0-9a-fA-F]{2}|u\{[0-9a-fA-F]+\}|.)|[^\\'\n])'")
MODULE = re.compile(r"\bmod\s+([a-z_][a-z0-9_]*)\s*([;{])|[{}]")
USE = re.compile(r"\buse\s+([^;]+);", re.S)
EXTERN_CRATE = re.compile(r"\bextern\s+crate\s+(\w+)(?:\s+as\s+(\w+))?\s*;")
UNTRACKED_MODULE = re.compile(r"\binclude\s*!|#\s*\[\s*path\s*=")
EXTERNAL_INPUT = re.compile(r"\b(?:include_bytes|include_str|env|option_env)\s*!")
STDIO_MACRO = re.compile(r"\b(?:print|println|eprint|eprintln|dbg)\s*!")
PATH = re.compile(r"(?<![\w:])(?:::\s*)?((?:r#)?[a-z_][A-Za-z0-9_]*(?:\s*::\s*(?:r#)?[A-Za-z_][A-Za-z0-9_]*)+)")


def path_segments(path):
    return [part.strip().removeprefix("r#") for part in path.split("::") if part.strip()]


def blank(text):
    return re.sub(r"[^\n]", " ", text)


def strip_rust(source):
    """Replace comments, strings and character literals with spaces, keeping line numbers."""
    output, index, length = [], 0, len(source)
    while index < length:
        identifier_before = index > 0 and (source[index - 1].isalnum() or source[index - 1] == "_")
        if source.startswith("//", index):
            end = source.find("\n", index)
            end = length if end == -1 else end
        elif source.startswith("/*", index):
            depth, end = 1, index + 2
            while end < length and depth:
                if source.startswith("/*", end):
                    depth, end = depth + 1, end + 2
                elif source.startswith("*/", end):
                    depth, end = depth - 1, end + 2
                else:
                    end += 1
        elif (raw := RAW_STRING.match(source, index)) and not identifier_before:
            close = source.find('"' + raw.group(1), raw.end())
            end = length if close == -1 else close + 1 + len(raw.group(1))
        elif source[index] == '"' or (source.startswith('b"', index) and not identifier_before):
            end = index + (2 if source[index] == "b" else 1)
            while end < length and source[end] != '"':
                end += 2 if source[end] == "\\" else 1
            end += 1
        elif source[index] == "'" and (char := CHAR.match(source, index)):
            end = char.end()
        else:
            output.append(source[index])
            index += 1
            continue
        output.append(blank(source[index:end]))
        index = end
    return "".join(output)


def split_top(text):
    parts, depth, start = [], 0, 0
    for index, char in enumerate(text):
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
        elif char == "," and depth == 0:
            parts.append(text[start:index])
            start = index + 1
    parts.append(text[start:])
    return [part.strip() for part in parts if part.strip()]


def use_paths(tree, prefix=()):
    """Expand one `use` tree into (path segments, bound name or None for globs)."""
    tree = " ".join(tree.split())
    brace = tree.find("{")
    if brace == -1:
        match = re.fullmatch(r"(.+?)(?: as ([A-Za-z_]\w*))?", tree)
        segments = [*prefix, *path_segments(match.group(1))]
        if segments and segments[-1] == "self":
            segments = segments[:-1]
        if not segments:
            return []
        name = match.group(2) or (None if segments[-1] == "*" else segments[-1])
        return [(segments, name)]
    head = path_segments(tree[:brace])
    inner = tree[brace + 1:tree.rfind("}")]
    return [item for part in split_top(inner) for item in use_paths(part, (*prefix, *head))]


@dataclass
class SourceFile:
    crate: Crate
    relative: str  # path inside the crate directory
    text: str  # stripped source

    @property
    def module(self):
        path = Path(self.relative)
        if self.relative in self.crate.roots:
            return []
        parts = list(path.with_suffix("").parts[1:])  # strip "src"
        return parts[:-1] if parts[-1] == "mod" else parts


def layer_of(crate, relative):
    best = None
    for prefix, layer in crate.layers.items():
        if relative == prefix or relative.startswith(prefix.rstrip("/") + "/"):
            if best is None or len(prefix) > len(best[0]):
                best = prefix, layer
    return best[1] if best else crate.default


def module_file(crate, files, module):
    """The file that defines the longest prefix of `module`, or the crate root."""
    for size in range(len(module), 0, -1):
        prefix = "/".join(module[:size])
        for candidate in (f"src/{prefix}.rs", f"src/{prefix}/mod.rs"):
            if candidate in files:
                return candidate
    return crate.roots[0]


def module_contexts(text):
    """Inline module path at each offset and the modules declared at each path."""
    contexts, declared, stack, depth = [(0, ())], {}, [], 0
    for match in MODULE.finditer(text):
        current = tuple(name for name, _ in stack)
        if match.group(1):
            declared.setdefault(current, set()).add(match.group(1))
            if match.group(2) == "{":
                stack.append((match.group(1), depth))
                depth += 1
                contexts.append((match.end(), tuple(name for name, _ in stack)))
        elif match.group() == "{":
            depth += 1
        else:
            depth -= 1
            if stack and stack[-1][1] == depth:
                stack.pop()
                contexts.append((match.end(), tuple(name for name, _ in stack)))
    return contexts, declared


def context_at(contexts, offset):
    current = ()
    for start, path in contexts:
        if start > offset:
            break
        current = path
    return current


def resolve(segments, source, inline, aliases, declared, depth=0):
    """Classify a path as ("internal", module path), ("std", segments), ("external", crate) or None."""
    root = segments[0]
    current = [*source.module, *inline]
    if root == "crate":
        foreign = source.crate.foreign_roots.get(source.relative, ())
        if len(segments) > 1 and segments[1] in foreign:
            return "external", "rhwp"
        return "internal", segments[1:]
    if root == "self":
        return "internal", current + segments[1:]
    if root == "super":
        count = 0
        while count < len(segments) and segments[count] == "super":
            count += 1
        return "internal", current[:max(0, len(current) - count)] + segments[count:]
    if root in STD_ROOTS:
        return "std", segments
    if root in declared.get(tuple(inline), set()) or (not inline and root in declared.get((), set())):
        return "internal", current + segments
    if root in aliases and depth < 8:
        return resolve([*aliases[root], *segments[1:]], source, inline, aliases, declared, depth + 1)
    if root in PRIMITIVES:
        return None
    return "external", root


def file_violations(source, files):
    crate, layer = source.crate, layer_of(source.crate, source.relative)
    label = f"{crate.directory}/{source.relative}"
    if layer is None:
        return [(label, 1, source.relative, "unclassified file in a layered crate")]
    text = source.text
    contexts, declared = module_contexts(text)
    references = []  # (offset, segments, inline path)
    aliases = {}
    masked = list(text)
    for match in EXTERN_CRATE.finditer(text):
        name, alias = match.groups()
        references.append((match.start(), [name], context_at(contexts, match.start())))
        if alias is not None:
            aliases[alias] = [name]
    for match in USE.finditer(text):
        inline = context_at(contexts, match.start())
        for segments, name in use_paths(match.group(1)):
            references.append((match.start(), segments, inline))
            if name is not None:
                aliases[name] = segments
        masked[match.start():match.end()] = blank(match.group())
    for match in PATH.finditer("".join(masked)):
        references.append((match.start(), path_segments(match.group(1)), context_at(contexts, match.start())))

    violations = []
    newlines = [index for index, char in enumerate(text) if char == "\n"]
    if layer in INNER:
        for match in UNTRACKED_MODULE.finditer(text):
            violations.append((label, bisect_right(newlines, match.start()) + 1, match.group(),
                               f"{layer} -> module outside its normal source tree"))
        for match in EXTERNAL_INPUT.finditer(text):
            violations.append((label, bisect_right(newlines, match.start()) + 1, match.group(),
                               f"{layer} -> external compile-time input"))
        for match in STDIO_MACRO.finditer(text):
            violations.append((label, bisect_right(newlines, match.start()) + 1, match.group(),
                               f"{layer} -> standard output or error"))
    for offset, segments, inline in references:
        line = bisect_right(newlines, offset) + 1
        target = "::".join(segments)
        kind = resolve(segments, source, inline, aliases, declared)
        if kind is None:
            continue
        if kind[0] == "internal":
            if not kind[1] or kind[1][0] == "*":
                continue
            # A path into the crate's own definitions file is the same module.
            owner = module_file(crate, files, kind[1])
            target_layer = layer_of(crate, owner)
            if target_layer is None:
                violations.append((label, line, target, f"unclassified module {owner}"))
            elif target_layer not in ALLOWED[layer]:
                violations.append((label, line, target, f"{layer} -> {target_layer}"))
        elif layer in INNER:
            if kind[0] == "std":
                _, std_path = kind
                module = std_path[1] if len(std_path) > 1 else ""
                item = std_path[2] if len(std_path) > 2 else ""
                if module == "*" or module in FORBIDDEN_STD or (module, item) in FORBIDDEN_STD_ITEMS:
                    violations.append((label, line, target, f"{layer} -> {std_path[0]}::{module}"))
            elif layer == "ports" or kind[1] not in crate.pure_crates:
                # Ports describe the boundary in domain terms; only rules may use pure computation crates.
                violations.append((label, line, target, f"{layer} -> external crate {kind[1]}"))
    return violations


def rust_files(root=ROOT):
    """Tracked and untracked, non-ignored Rust sources; build caches and vendored engines are ignored."""
    try:
        listed = subprocess.run(
            ["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard", "--", "*.rs"],
            cwd=root, capture_output=True, check=True,
        ).stdout.decode().split("\0")
        return sorted({
            path for path in listed
            if path and not path.startswith(VENDORED_ADAPTERS) and (root / path).is_file()
        })
    except (OSError, subprocess.CalledProcessError):
        return sorted(
            path.relative_to(root).as_posix() for path in root.rglob("*.rs")
            if not path.relative_to(root).as_posix().startswith(VENDORED_ADAPTERS)
            and not {"target", ".git", "node_modules", "dist", "data"} & set(path.relative_to(root).parts)
        )


def dependency_violations(root=ROOT, additional_sources=None):
    """Return sorted (file, line, target, reason) for every outward or unregistered Rust dependency."""
    sources = {path: (root / path).read_text(encoding="utf-8") for path in rust_files(root)}
    sources.update(additional_sources or {})
    violations, by_crate = [], {crate.directory: {} for crate in CRATES}
    for path, text in sources.items():
        crate = next((crate for crate in CRATES if path.startswith(crate.directory + "/")), None)
        if crate is None:
            violations.append((path, 1, path, "Rust file outside a registered crate"))
            continue
        by_crate[crate.directory][path[len(crate.directory) + 1:]] = strip_rust(text)
    for crate in CRATES:
        files = by_crate[crate.directory]
        for root_file in crate.roots:
            if root_file not in files:
                violations.append((f"{crate.directory}/{root_file}", 1, root_file, "missing crate root"))
        for relative, text in files.items():
            violations.extend(file_violations(SourceFile(crate, relative, text), files))
    return sorted(set(violations))


class RustBoundaryTests(unittest.TestCase):
    def test_repository_has_no_outward_rust_dependency(self):
        self.assertEqual(dependency_violations(), [])

    def test_layered_crate_files_are_all_classified(self):
        crate = CRATES[0]
        files = [path for path in rust_files() if path.startswith(crate.directory + "/")]
        self.assertGreaterEqual(len(files), 5)
        for path in files:
            self.assertIn(layer_of(crate, path[len(crate.directory) + 1:]), LAYERS, path)

    def test_injected_violations_fail_the_check(self):
        reader = "engines/version-reader/src"
        forbidden = {
            f"{reader}/domain.rs": (
                "// use rusqlite::Connection; in a comment is fine\n"
                "use rusqlite::Connection;\n"
                "const NOTE: &str = \"std::process::Command in a string is fine\";\n"
                "use super::entrypoints::cli;\n"),
            f"{reader}/application.rs": (
                "use crate::adapters::sqlite::SqliteStore;\n"
                "fn load() { let _ = std::fs::read(\"x\"); }\n"
                "use std::net::TcpStream;\n"
                "fn out() { std::io::stdout(); }\n"),
            f"{reader}/ports.rs": "fn spawn() { std::process::Command::new(\"x\"); }\nuse flate2::Compress;\n",
            f"{reader}/misc.rs": "pub fn unplaced() {}\n",
            "apps/desktop/native/src/paper.rs": "use eframe::egui;\nextern crate eframe as ui;\n",
            "apps/local-web/src/routing.rs": "fn serve() { crate::serve(); }\n",
            "engines/hangul-native/src/size_ranges.rs": 'include!("adapters/mod.rs");\n',
            "engines/new-engine/src/main.rs": "fn main() {}\n",
        }
        violations = {(path, line, target) for path, line, target, _ in
                      dependency_violations(additional_sources=forbidden)}
        self.assertEqual(violations, {
            (f"{reader}/domain.rs", 2, "rusqlite::Connection"),
            (f"{reader}/domain.rs", 4, "super::entrypoints::cli"),
            (f"{reader}/application.rs", 1, "crate::adapters::sqlite::SqliteStore"),
            (f"{reader}/application.rs", 2, "std::fs::read"),
            (f"{reader}/application.rs", 3, "std::net::TcpStream"),
            (f"{reader}/application.rs", 4, "std::io::stdout"),
            (f"{reader}/ports.rs", 1, "std::process::Command::new"),
            (f"{reader}/ports.rs", 2, "flate2::Compress"),
            (f"{reader}/misc.rs", 1, "src/misc.rs"),
            ("apps/desktop/native/src/paper.rs", 1, "eframe::egui"),
            ("apps/desktop/native/src/paper.rs", 2, "eframe"),
            ("apps/local-web/src/routing.rs", 1, "crate::serve"),
            ("engines/hangul-native/src/size_ranges.rs", 1, "include!"),
            ("engines/new-engine/src/main.rs", 1, "engines/new-engine/src/main.rs"),
        })

    def test_parser_expands_nested_use_trees_and_ignores_literals(self):
        self.assertEqual(use_paths("crate::{domain::{Failure, Table as T}, ports::self, std::io::*}"), [
            (["crate", "domain", "Failure"], "Failure"), (["crate", "domain", "Table"], "T"),
            (["crate", "ports"], "ports"), (["crate", "std", "io", "*"], None),
        ])
        stripped = strip_rust("let a = r#\"x::y\"#; let b = b'x'; /* a::b /* c::d */ */ let c = \"\\\"e::f\";")
        self.assertNotIn("::", stripped)
        self.assertEqual(len(stripped), len("let a = r#\"x::y\"#; let b = b'x'; /* a::b /* c::d */ */ let c = \"\\\"e::f\";"))

    def test_inner_layer_rejects_aliased_stdio_and_compile_time_inputs(self):
        path = "engines/version-reader/src/application.rs"
        forbidden = (
            "use std::io as stream;\n"
            "fn log() { stream::stdout(); }\n"
            "use std::io::*;\n"
            'const NAME: &str = env!("EXTERNAL_NAME");\n'
            'const DATA: &[u8] = include_bytes!("outside.txt");\n'
        )
        violations = [(line, target) for file, line, target, _
                      in dependency_violations(additional_sources={path: forbidden}) if file == path]
        self.assertEqual(violations, [
            (2, "stream::stdout"), (3, "std::io::*"), (4, "env!"), (5, "include_bytes!"),
        ])

    def test_rhwp_modules_are_available_only_to_the_injected_adapter(self):
        root = "engines/hangul-native"
        fragment = f"{root}/editor-geometry.rs"
        worker = f"{root}/src/adapters/mod.rs"
        sources = {
            fragment: ("use crate::renderer as layout;\n"
                       "fn valid(_: layout::Tree) {}\n"
                       "fn invalid() { crate::main(); }"),
            worker: "use crate::renderer::Tree;",
        }
        self.assertEqual(dependency_violations(additional_sources=sources), [
            (fragment, 3, "crate::main", "adapters -> entrypoints"),
            (worker, 1, "crate::renderer::Tree", "adapters -> entrypoints"),
        ])

    def test_inner_layer_rejects_absolute_paths_and_prelude_stdio(self):
        path = "engines/version-reader/src/application.rs"
        source = (
            'fn load() { ::std :: fs :: read("outside"); }\n'
            'fn open() { ::rusqlite::Connection::open_in_memory(); }\n'
            'fn log() { eprintln!("side effect"); }\n'
            'fn stat() { std::r#path::Path::new("outside").exists(); }\n'
        )
        violations = [(line, target) for file, line, target, _
                      in dependency_violations(additional_sources={path: source}) if file == path]
        self.assertEqual(violations, [
            (1, "std::fs::read"), (2, "rusqlite::Connection::open_in_memory"),
            (3, "eprintln!"), (4, "std::path::Path::new"),
        ])


if __name__ == "__main__":
    found = dependency_violations()
    for path, line, target, reason in found:
        print(f"{path}:{line}: {target} ({reason})")
    sys.exit(1 if found else 0)
