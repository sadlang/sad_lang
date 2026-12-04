//! اختباراتُ مولّد جداول التطبيع: لكلّ مسار رفضٍ حالةٌ يثبت الاختبارُ رفضَها (القاعدة ٥١).
//!
//! كلُّ حالةٍ مجلّدٌ في tests/ucd_gen/ فيه UnicodeData.txt وCompositionExclusions.txt على صيغة ملفّات
//! Unicode، وexpected: سطرُه `ok` إن وجب أن تُقبل، وإلّا فرسالةُ الرفض كاملةً بموضعها، فلا تثبت
//! الحالةُ رفضًا من مسارٍ آخر. والحالةُ المقبولة معها expected.rs: الشفرةُ المولَّدة المتوقَّعة،
//! تُقارن بايتًا بايتًا، فتثبت الخرج. وحتميّتُه بين بناءين ستثبتها خطوةُ البوّابة حين يُدمج طلبُ الفحوص التالي (القاعدة ١٤). وهي عرّافاتٌ يراجعها إنسان (القاعدة ٤٥).

#[path = "../ucd_gen.rs"]
mod ucd_gen;

use std::fs;
use std::path::Path;

#[test]
fn every_case_meets_its_expectation() -> Result<(), String> {
    let root = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/ucd_gen");
    let mut cases = Vec::new();
    for entry in fs::read_dir(&root).map_err(|e| format!("{}: {e}", root.display()))? {
        cases.push(entry.map_err(|e| e.to_string())?.path());
    }
    cases.sort();
    if cases.is_empty() {
        return Err("no cases".to_owned());
    }
    let read = |p: &Path| fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()));
    let mut failures = Vec::new();
    for case in &cases {
        let data = read(&case.join("UnicodeData.txt"))?;
        let exclusions = read(&case.join("CompositionExclusions.txt"))?;
        let expected = read(&case.join("expected"))?;
        let want = expected.trim_end();
        if want.is_empty() {
            failures.push(format!("{}: empty expected", case.display()));
            continue;
        }
        match ucd_gen::generate(&data, &exclusions) {
            Ok(code) if want == "ok" => {
                let code_want = read(&case.join("expected.rs"))?;
                if code != code_want {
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
    match failures.is_empty() {
        true => Ok(()),
        false => Err(failures.join("\n")),
    }
}
