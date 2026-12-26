//! الموضعُ والتعديلُ الجاهز في سجلّ التشخيص (ق‑٦ و). ويحتاجان معرِّفَ ملفٍّ حقيقيًّا من خريطة المصادر.

use std::fs;
use std::path::PathBuf;

use sad_check::sad_check;
use sad_diagnostics::Diagnostic;
use sad_span::{FileId, SourceMap, Span};

/// معرِّفُ ملفٍّ مصدرٍ يُكتب في مجلّدٍ مؤقّتٍ ويُقرأ كما يقرؤه المترجم.
fn file_id(test: &str) -> FileId {
    let dir: PathBuf = std::env::temp_dir().join(format!("sad_diag_{test}_{}", std::process::id()));
    fs::create_dir_all(&dir).expect("temp dir");
    let path = dir.join(format!("a.{}", sad_span::SOURCE_EXTENSION));
    fs::write(&path, "x").expect("write source");
    let file = sad_span::read_source(&path).expect("read source");
    let _ = fs::remove_dir_all(&dir);
    SourceMap::new(0).add(file)
}

#[test]
fn a_diagnostic_has_no_span_until_given_one() {
    let file = file_id("span");
    let d = Diagnostic::no_input_file();
    sad_check!(d.span().is_none() && d.suggestion().is_none());
    let span = Span::new(file, 2, 5);
    let d = d.at(span);
    sad_check!(d.span() == Some(span));
    sad_check!(d.suggestion().is_none());
}

#[test]
fn a_suggestion_keeps_its_span_and_text() {
    let file = file_id("suggestion");
    let span = Span::new(file, 0, 1);
    let d = Diagnostic::no_input_file().with_suggestion(span, "y".to_owned());
    let s = d.suggestion().expect("suggestion was given");
    sad_check!(s.span() == span && s.replacement() == "y");
    sad_check!(d.span().is_none());
}

#[test]
fn span_and_suggestion_do_not_change_the_message() {
    let file = file_id("message");
    let plain = Diagnostic::no_input_file();
    let placed = plain
        .clone()
        .at(Span::new(file, 0, 1))
        .with_suggestion(Span::new(file, 0, 1), "y".to_owned());
    let numerals = sad_diagnostics::Numerals::Latin;
    sad_check!(plain.render(numerals) == placed.render(numerals));
}
