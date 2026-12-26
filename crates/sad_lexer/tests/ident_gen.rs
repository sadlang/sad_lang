//! اختباراتُ مولّد جداول المعرّف: لكلّ مسار رفضٍ حالةٌ يثبت الاختبارُ رفضَها (القاعدة ٥١).
//!
//! كلُّ حالةٍ مجلّدٌ في tests/ident_gen/ فيه identifiers.toml على صيغة data/identifiers.toml، وexpected:
//! سطرُه `ok` إن وجب أن تُقبل، وإلّا فرسالةُ الرفض كاملة، فلا تثبت الحالةُ رفضًا من مسارٍ آخر.
//! والحالةُ المقبولة معها expected.rs: الشفرةُ المولَّدة المتوقَّعة، تُقارن بايتًا بايتًا.
//! وهي عرّافاتٌ يراجعها إنسان (القاعدة ٤٥).

#[path = "../ident_gen.rs"]
mod ident_gen;

use std::fs;
use std::path::Path;

use sad_check::sad_check;

#[test]
fn every_case_meets_its_expectation() {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/ident_gen");
    let mut cases: Vec<_> = fs::read_dir(&root)
        .expect("tests/ident_gen exists")
        .map(|e| e.expect("readable entry").path())
        .collect();
    cases.sort();
    sad_check!(!cases.is_empty());
    let read = |p: &Path| fs::read_to_string(p).expect("case file is UTF-8");
    let mut failures = Vec::new();
    for case in &cases {
        let expected = read(&case.join("expected"));
        let want = expected.trim_end();
        if want.is_empty() {
            failures.push(format!("{}: empty expected", case.display()));
            continue;
        }
        match ident_gen::generate(&read(&case.join("identifiers.toml"))) {
            Ok(code) if want == "ok" => {
                if code != read(&case.join("expected.rs")) {
                    failures.push(format!(
                        "{}: generated code differs from expected.rs",
                        case.display()
                    ));
                }
            }
            Err(e) if e == want => {}
            got => failures.push(format!("{}: want {want:?}, got {got:?}", case.display())),
        }
    }
    sad_check!(failures.is_empty(), "\n{}", failures.join("\n"));
}
