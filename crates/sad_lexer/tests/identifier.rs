//! حالاتُ المعرّف (ق‑١١ أ وب): حدودُ المفردة، وصورةُ مقارنتها، وأخطاؤها بمواضعها واقتراحاتها.
//!
//! الحالاتُ في tests/identifier/cases.txt بنقاط الترميز، فلا عربيّةَ في الشفرة (القاعدة ٤٤)،
//! ويكتبها إنسان (القاعدة ٤٥). وصيغتُها في رأس الملفّ.

use std::fs;
use std::path::Path;

use sad_check::sad_check;
use sad_diagnostics::Diagnostics;
use sad_lexer::{Word, WordKind, scan_word};
use sad_span::{FileId, SourceMap};

/// معرِّفُ ملفٍّ مصدرٍ تُنسب إليه المواضع، يُكتب في مجلّدٍ مؤقّتٍ باسم الاختبار ويُقرأ كما يقرؤه المترجم.
fn file_id(test: &str) -> FileId {
    let dir = std::env::temp_dir().join(format!("sad_lexer_{test}_{}", std::process::id()));
    fs::create_dir_all(&dir).expect("temp dir");
    let path = dir.join(format!("a.{}", sad_span::SOURCE_EXTENSION));
    fs::write(&path, "x").expect("write source");
    let file = sad_span::read_source(&path).expect("read source");
    let _ = fs::remove_dir_all(&dir);
    SourceMap::new(0).add(file)
}

fn parse_points(field: &str) -> Result<String, String> {
    field
        .split_whitespace()
        .map(|hex| {
            u32::from_str_radix(hex, 16)
                .ok()
                .and_then(char::from_u32)
                .ok_or_else(|| format!("bad code point {hex:?}"))
        })
        .collect()
}

fn parse_usize(field: &str) -> Result<usize, String> {
    field
        .trim()
        .parse()
        .map_err(|_| format!("bad offset {field:?}"))
}

/// النتيجةُ بصيغة الملفّ.
fn show_word(word: Option<&Word>) -> String {
    let points = |s: &str| {
        s.chars()
            .map(|c| format!(" {:04X}", u32::from(c)))
            .collect::<String>()
    };
    match word {
        None => "none".to_owned(),
        Some(Word {
            kind: WordKind::Underscore,
            end,
        }) => format!("underscore {end}"),
        Some(Word {
            kind: WordKind::Identifier { key },
            end,
        }) => format!("key {end}{}", points(key)),
    }
}

/// الأخطاءُ بصيغة الملفّ.
fn show_errors(diagnostics: &Diagnostics, file: FileId) -> String {
    let shown: Vec<String> = diagnostics
        .iter()
        .map(|d| {
            let span = d.span().expect("identifier errors have a span");
            sad_check!(span.file() == file);
            let mut s = format!("{} {}..{}", d.id().code(), span.start(), span.end());
            if let Some(fix) = d.suggestion() {
                sad_check!(fix.span() == span, "the fix replaces the reported span");
                s.push_str(" ->");
                for c in fix.replacement().chars() {
                    s.push_str(&format!(" {:04X}", u32::from(c)));
                }
            }
            s
        })
        .collect();
    if shown.is_empty() {
        "-".to_owned()
    } else {
        shown.join("; ")
    }
}

fn normalize_result(field: &str) -> Result<String, String> {
    let mut parts = field.split_whitespace();
    match parts.next() {
        Some("none") => Ok("none".to_owned()),
        Some("underscore") => Ok(format!(
            "underscore {}",
            parse_usize(parts.next().unwrap_or_default())?
        )),
        Some("key") => {
            let end = parse_usize(parts.next().unwrap_or_default())?;
            let rest: Vec<&str> = parts.collect();
            let key = parse_points(&rest.join(" "))?;
            let points: String = key
                .chars()
                .map(|c| format!(" {:04X}", u32::from(c)))
                .collect();
            Ok(format!("key {end}{points}"))
        }
        _ => Err(format!("bad result {field:?}")),
    }
}

#[test]
fn identifier_cases_hold() {
    let file = file_id("identifier_cases_hold");
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/identifier/cases.txt");
    let text = fs::read_to_string(&path).expect("cases.txt is UTF-8");
    let mut failures = Vec::new();
    let mut count = 0;
    for (index, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let at = format!("cases.txt:{}", index + 1);
        let fields: Vec<&str> = line.split('|').map(str::trim).collect();
        let [input, start, result, errors] = fields.as_slice() else {
            failures.push(format!("{at}: expected 4 fields"));
            continue;
        };
        let parsed = parse_points(input).and_then(|input| {
            let start = parse_usize(start)?;
            let want = normalize_result(result)?;
            Ok((input, start, want))
        });
        let (input, start, want) = match parsed {
            Ok(p) => p,
            Err(e) => {
                failures.push(format!("{at}: {e}"));
                continue;
            }
        };
        let mut diagnostics = Diagnostics::new();
        let word = scan_word(file, &input, start, &mut diagnostics);
        let got = show_word(word.as_ref());
        let got_errors = show_errors(&diagnostics, file);
        let want_errors = errors.split_whitespace().collect::<Vec<_>>().join(" ");
        if got != want || got_errors != want_errors {
            failures.push(format!(
                "{at}: want {want} | {want_errors}\n{:width$}  got  {got} | {got_errors}",
                "",
                width = at.len()
            ));
        }
        count += 1;
    }
    sad_check!(count > 0, "no cases");
    sad_check!(failures.is_empty(), "\n{}", failures.join("\n"));
}

#[test]
#[should_panic(expected = "inside a character")]
fn a_word_starting_inside_a_character_is_a_bug() {
    let file = file_id("a_word_starting_inside_a_character_is_a_bug");
    let mut diagnostics = Diagnostics::new();
    let mut text = String::from("a");
    text.push(char::from_u32(0x00E9).expect("a two-byte character"));
    let _ = scan_word(file, &text, 2, &mut diagnostics);
}

#[test]
fn a_word_starting_past_the_end_is_none() {
    let file = file_id("a_word_starting_past_the_end_is_none");
    let mut diagnostics = Diagnostics::new();
    sad_check!(scan_word(file, "ab", 2, &mut diagnostics).is_none());
    sad_check!(scan_word(file, "ab", 7, &mut diagnostics).is_none());
    sad_check!(diagnostics.iter().count() == 0);
}
