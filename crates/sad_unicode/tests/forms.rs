//! حالاتُ تطبيعٍ يعتمد عليها المعرّف (ق‑١١ أ) ويحرسها هذا الصندوق، ممّا لا يذكره ملفُّ المطابقة
//! أزواجًا: التركيبُ العربيّ، وحدودُ التركيب الكوريّ.
//!
//! الحالاتُ في tests/forms/cases.txt، كلُّ سطرٍ «الصيغة; المدخل; المتوقَّع; المصدر» بنقاط الترميز،
//! فلا عربيّةَ في الشفرة (القاعدة ٤٤). ويكتبها إنسان (القاعدة ٤٥)، والمصدرُ صفُّ الحالة في
//! صفحة «المحلل المعجمي» أو علّةُ الحالة.

use std::fs;
use std::path::Path;

use sad_unicode::{nfc, nfd, nfkc, nfkd};

fn parse(field: &str) -> Result<String, String> {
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

fn show(text: &str) -> String {
    text.chars()
        .map(|c| format!("{:04X}", u32::from(c)))
        .collect::<Vec<_>>()
        .join(" ")
}

#[test]
fn forms_cases_hold() -> Result<(), String> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/forms/cases.txt");
    let text = fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut failures = Vec::new();
    let mut count = 0;
    for (index, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let at = format!("cases.txt line {}", index + 1);
        let fields: Vec<&str> = line.split(';').map(str::trim).collect();
        let [form, input, want, source] = fields[..] else {
            return Err(format!("{at}: expected 4 fields"));
        };
        if source.is_empty() {
            return Err(format!("{at}: missing source"));
        }
        if input.is_empty() || want.is_empty() {
            return Err(format!("{at}: empty input or expected"));
        }
        let input = parse(input).map_err(|e| format!("{at}: {e}"))?;
        let want = parse(want).map_err(|e| format!("{at}: {e}"))?;
        let got = match form {
            "NFC" => nfc(&input),
            "NFD" => nfd(&input),
            "NFKC" => nfkc(&input),
            "NFKD" => nfkd(&input),
            other => return Err(format!("{at}: unknown form {other:?}")),
        };
        count += 1;
        if got != want {
            failures.push(format!(
                "{at} ({source}): {form}([{}]) = [{}], want [{}]",
                show(&input),
                show(&got),
                show(&want)
            ));
        }
    }
    match (count, failures.is_empty()) {
        (0, _) => Err("no cases".to_owned()),
        (_, true) => Ok(()),
        (_, false) => Err(failures.join("\n")),
    }
}
