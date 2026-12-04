//! مطابقةُ التطبيع لملفّ Unicode الرسميّ NormalizationTest.txt بالإصدار المثبَّت (ق‑٨، القاعدة ٧٢).
//!
//! لكلّ سطرٍ خمسةُ أعمدة c1..c5، ويجب (UAX #15، الفقرة «Conformance Testing»):
//!   c2 == NFC(c1) == NFC(c2) == NFC(c3)،  c4 == NFC(c4) == NFC(c5)
//!   c3 == NFD(c1) == NFD(c2) == NFD(c3)،  c5 == NFD(c4) == NFD(c5)
//!   c4 == NFKC(c1..c5)،  c5 == NFKD(c1..c5)
//! وكلُّ محرفٍ لم يُذكر وحده في الجزء الأوّل لا يغيّره التطبيعُ بصيغه الأربع.
//! والملفُّ يجب أن يكون كاملًا: أجزاؤه الستّة بترتيبها، فلا يمرّ ملفٌّ ناقص.

use std::collections::BTreeSet;
use std::fs;
use std::path::Path;

use sad_unicode::{nfc, nfd, nfkc, nfkd};

/// صيغةُ تطبيع.
type Form = fn(&str) -> String;

/// اسمُ الصيغة، والصيغة، والأعمدةُ التي تُطبَّق عليها، والعمودُ الذي يجب أن تساويه.
type Check = (&'static str, Form, &'static [usize], usize);

const CHECKS: [Check; 6] = [
    ("NFC", nfc, &[0, 1, 2], 1),
    ("NFC", nfc, &[3, 4], 3),
    ("NFD", nfd, &[0, 1, 2], 2),
    ("NFD", nfd, &[3, 4], 4),
    ("NFKC", nfkc, &[0, 1, 2, 3, 4], 3),
    ("NFKD", nfkd, &[0, 1, 2, 3, 4], 4),
];

/// أجزاءُ الملفّ بترتيبها، وعددُ أسطرها في 18.0.0 حدًّا أدنى: فالترقيةُ لا تُنقص منها،
/// والملفُّ الذي حُذف منه شيءٌ يفشل.
const PARTS: [(&str, usize); 6] = [
    ("Part0", 46),
    ("Part1", 17_154),
    ("Part2", 2_004),
    ("Part3", 194),
    ("Part4", 735),
    ("Part5", 38),
];

struct Line {
    number: usize,
    part: &'static str,
    columns: [String; 5],
}

fn parse_column(field: &str) -> Result<String, String> {
    field
        .split(' ')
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

/// يقرأ الملفّ ويتحقّق من إصداره وأجزائه.
fn load() -> Result<Vec<Line>, String> {
    let path =
        Path::new(env!("CARGO_MANIFEST_DIR")).join("../../data/unicode/NormalizationTest.txt");
    let text = fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let (major, minor, update) = sad_unicode::UNICODE_VERSION;
    let want = format!("# NormalizationTest-{major}.{minor}.{update}.txt");
    let version = text.lines().next().unwrap_or_default();
    if version != want {
        return Err(format!(
            "NormalizationTest.txt is {version:?}, tables are {want:?}"
        ));
    }

    let mut lines = Vec::new();
    let mut seen: Vec<(&'static str, usize)> = Vec::new();
    for (index, line) in text.lines().enumerate() {
        let number = index + 1;
        if let Some(rest) = line.strip_prefix('@') {
            let name = rest.split_whitespace().next().unwrap_or_default();
            let expected = PARTS
                .get(seen.len())
                .ok_or_else(|| format!("line {number}: unexpected part {name:?}"))?;
            if name != expected.0 {
                return Err(format!(
                    "line {number}: part {name:?}, want {:?}",
                    expected.0
                ));
            }
            seen.push((expected.0, 0));
            continue;
        }
        let data = line.split('#').next().unwrap_or_default();
        if data.trim().is_empty() {
            continue;
        }
        let Some(current) = seen.last_mut() else {
            return Err(format!("line {number}: test line before any part"));
        };
        current.1 += 1;
        // خمسةُ أعمدةٍ يتبعها حقلٌ فارغٌ بعد الفاصلة المنقوطة الأخيرة.
        let fields: Vec<&str> = data.split(';').collect();
        if fields.len() != 6 || !fields[5].trim().is_empty() {
            return Err(format!("line {number}: expected 5 columns"));
        }
        let mut columns: [String; 5] = Default::default();
        for (slot, field) in columns.iter_mut().zip(&fields[..5]) {
            *slot = parse_column(field).map_err(|e| format!("line {number}: {e}"))?;
        }
        lines.push(Line {
            number,
            part: current.0,
            columns,
        });
    }
    if seen.len() != PARTS.len() {
        return Err(format!(
            "NormalizationTest.txt has {} parts, want {}",
            seen.len(),
            PARTS.len()
        ));
    }
    for ((name, count), (_, least)) in seen.iter().zip(PARTS) {
        if *count < least {
            return Err(format!("{name} has {count} lines, want at least {least}"));
        }
    }
    Ok(lines)
}

fn report(failures: &[String]) -> Result<(), String> {
    match failures.len() {
        0 => Ok(()),
        n => Err(format!(
            "{n} failures, first ones:\n{}",
            failures
                .iter()
                .take(20)
                .cloned()
                .collect::<Vec<_>>()
                .join("\n")
        )),
    }
}

#[test]
fn conforms_to_normalization_test() -> Result<(), String> {
    let mut failures = Vec::new();
    for line in load()? {
        let c = &line.columns;
        for (name, form, sources, target) in CHECKS {
            for &s in sources {
                let got = form(&c[s]);
                if got != c[target] {
                    failures.push(format!(
                        "line {}: {name}(c{}) = [{}], want c{} = [{}]",
                        line.number,
                        s + 1,
                        show(&got),
                        target + 1,
                        show(&c[target])
                    ));
                }
            }
        }
    }
    report(&failures)
}

#[test]
fn characters_outside_part1_are_unchanged() -> Result<(), String> {
    let mut part1 = BTreeSet::new();
    for line in load()? {
        if line.part != "Part1" {
            continue;
        }
        // الجزءُ الأوّل محرفٌ واحدٌ في كلّ سطر، فغيرُ ذلك ملفٌّ تالف.
        let mut chars = line.columns[0].chars();
        match (chars.next(), chars.next()) {
            (Some(only), None) => {
                part1.insert(only);
            }
            _ => {
                return Err(format!(
                    "line {}: Part1 line is not one character",
                    line.number
                ));
            }
        }
    }

    let forms: [(&str, Form); 4] = [("NFC", nfc), ("NFD", nfd), ("NFKC", nfkc), ("NFKD", nfkd)];
    let mut failures = Vec::new();
    for c in (0..=0x10_FFFF_u32).filter_map(char::from_u32) {
        if part1.contains(&c) {
            continue;
        }
        let one = c.to_string();
        for (name, form) in forms {
            if form(&one) != one {
                failures.push(format!(
                    "{name}(U+{:04X}) changes a character not in Part1",
                    u32::from(c)
                ));
            }
        }
    }
    report(&failures)
}
