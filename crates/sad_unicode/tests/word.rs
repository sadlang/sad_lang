//! محارفُ الاسم عدا `_` من بيانات Unicode المثبَّتة: الحروفُ والعلاماتُ والأرقام (L وM وN)، والحروفُ منها (L).
//! والحالاتُ في tests/word/cases.txt بنقاط الترميز، فلا عربيّةَ في الشفرة (القاعدة ٤٤)، وصيغتُها في
//! رأسه. والصندوقُ في الطبقة ٠ بلا اعتماد، فالاختبارُ يُرجع `Result` ولا يستعمل sad_check.

use std::fs;
use std::path::Path;

/// المحرفُ وصنفُه وأهو منها، من سطرٍ في الحالات.
fn parse(line: &str) -> Result<(char, &str, bool), String> {
    let [point, category, kind] = line.split_whitespace().collect::<Vec<_>>()[..] else {
        return Err(format!("{line:?}: expected 3 fields"));
    };
    let c = u32::from_str_radix(point, 16)
        .ok()
        .and_then(char::from_u32)
        .ok_or_else(|| format!("{line:?}: bad code point"))?;
    let word = match kind {
        "word" => true,
        "other" => false,
        _ => return Err(format!("{line:?}: bad kind {kind:?}")),
    };
    Ok((c, category, word))
}

#[test]
fn word_characters_follow_their_general_category() -> Result<(), String> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/word/cases.txt");
    let text = fs::read_to_string(&path).map_err(|e| format!("{}: {e}", path.display()))?;
    let mut wrong = Vec::new();
    let mut count = 0;
    for line in text.lines().map(str::trim) {
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let (c, category, want) = parse(line)?;
        if sad_unicode::is_word(c) != want {
            wrong.push(format!("is_word U+{:04X} {category}", u32::from(c)));
        }
        if sad_unicode::is_letter(c) != category.starts_with('L') {
            wrong.push(format!("is_letter U+{:04X} {category}", u32::from(c)));
        }
        count += 1;
    }
    if count == 0 {
        return Err("no cases".to_owned());
    }
    if wrong.is_empty() {
        Ok(())
    } else {
        Err(format!("wrong for: {}", wrong.join(", ")))
    }
}
