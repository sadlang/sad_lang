//! مولّدُ جداول التطبيع من ملفّات Unicode المثبَّتة في data/unicode/ (ق‑٨، القواعد ٤٤ و٤٨ و٥١).
//!
//! يضمّه build.rs بـ#[path]، وتضمّه اختباراتُ tests/ucd_gen.rs، فلكلّ مسار رفضٍ حالةٌ (القاعدة ٥١).
//! يأخذ نصَّ UnicodeData.txt ونصَّ CompositionExclusions.txt، ويُرجع شفرةَ normalization.rs:
//! - CCC: رتبةُ التركيب القانونيّة لكلّ محرفٍ رتبتُه غيرُ صفر.
//! - CANONICAL وCOMPATIBILITY: التفكيكُ الكامل لكلّ محرف، مفكَّكًا إلى آخره هنا لا وقتَ التشغيل.
//! - WORD: محارفُ الاسم عدا `_`، من الحروف أو العلامات أو الأرقام (General_Category L وM وN)، مدياتٍ مدمجة.
//! - LETTER: الحروفُ منها وحدها (L).
//! - COMPOSE: أزواجُ التركيب الأوّليّ، بعد حذف المستثنى من التركيب تامًّا (Full_Composition_Exclusion).
//! - UNICODE_VERSION من رأس CompositionExclusions.txt.
//!
//! والمقاطعُ الكوريّة (Hangul) تُفكَّك وتُركَّب بالحساب في الشفرة، فليست في الجداول.

use std::collections::BTreeMap;

/// بدايةُ المقاطع الكوريّة ونهايتُها: لا تفكيكَ لها في UnicodeData.txt، ولا يُقبل لها تفكيك.
const HANGUL_FIRST: u32 = 0xAC00;
const HANGUL_LAST: u32 = 0xD7A3;

/// وسومُ تفكيك التوافق المغلقة (UAX #44، الجدول ١٤).
const COMPAT_TAGS: &[&str] = &[
    "font", "noBreak", "initial", "medial", "final", "isolated", "circle", "super", "sub",
    "vertical", "wide", "narrow", "small", "square", "fraction", "compat",
];

// القيمُ الثلاثون لحقل الصنف العامّ (General_Category) في UnicodeData.txt.
const GENERAL_CATEGORIES: &[&str] = &[
    "Lu", "Ll", "Lt", "Lm", "Lo", "Mn", "Mc", "Me", "Nd", "Nl", "No", "Pc", "Pd", "Ps", "Pe", "Pi",
    "Pf", "Po", "Sm", "Sc", "Sk", "So", "Zs", "Zl", "Zp", "Cc", "Cf", "Cs", "Co", "Cn",
];

/// نصفا الزوج البديل: ليسا محرفين، فلا يدخلان جدولَ محارف الاسم مهما كان صنفُهما.
const SURROGATE_FIRST: u32 = 0xD800;
const SURROGATE_LAST: u32 = 0xDFFF;

/// محارفُ الاسم عدا `_`: الحروفُ والعلاماتُ والأرقام. ومنها يُعرف أين تنتهي مفردةُ المعرّف.
const WORD_CLASSES: &[char] = &['L', 'M', 'N'];
const LETTER_CLASSES: &[char] = &['L'];

struct Entry {
    ccc: u8,
    /// التفكيكُ بمستوًى واحد كما في الملفّ، ووسمُه: صحيحٌ إن كان تفكيكَ توافق.
    decomposition: Option<(bool, Vec<u32>)>,
}

/// ما في UnicodeData.txt: المحارفُ المذكورةُ وحدها، والمدياتُ المذكورةُ بحدّيها.
struct Data {
    entries: BTreeMap<u32, Entry>,
    ranges: Vec<(u32, u32)>,
    /// كلُّ محرفٍ ومدًى مذكورٍ وصنفُه العامّ.
    categories: Vec<(u32, u32, String)>,
}

impl Data {
    fn is_listed(&self, cp: u32) -> bool {
        self.entries.contains_key(&cp) || self.ranges.iter().any(|&(a, b)| (a..=b).contains(&cp))
    }

    fn ccc(&self, cp: u32) -> u8 {
        self.entries.get(&cp).map_or(0, |e| e.ccc)
    }
}

/// يُرجع شفرةَ normalization.rs، أو علّةَ الرفض.
pub(crate) fn generate(unicode_data: &str, exclusions: &str) -> Result<String, String> {
    let version = version(exclusions)?;
    let data = parse_unicode_data(unicode_data)?;
    let excluded = parse_exclusions(exclusions, &data)?;

    let mut canonical = BTreeMap::new();
    let mut compatibility = BTreeMap::new();
    for (&cp, entry) in &data.entries {
        let Some((_, parts)) = &entry.decomposition else {
            continue;
        };
        for &part in parts {
            if !data.is_listed(part) {
                return Err(format!("U+{cp:04X}: decomposes to unlisted U+{part:04X}"));
            }
            // المقطعُ الكوريّ يُفكَّك بالحساب، فلا يقع جزءًا في جدول.
            if (HANGUL_FIRST..=HANGUL_LAST).contains(&part) {
                return Err(format!("U+{cp:04X}: decomposes to a Hangul syllable"));
            }
        }
        let full_canonical = expand(cp, &data, false, 0)?;
        if full_canonical != [cp] {
            canonical.insert(cp, full_canonical);
        }
        let full_compat = expand(cp, &data, true, 0)?;
        if full_compat != [cp] {
            compatibility.insert(cp, full_compat);
        }
    }

    let mut compose = BTreeMap::new();
    for (&cp, entry) in &data.entries {
        let Some((false, parts)) = &entry.decomposition else {
            continue;
        };
        // المستثنى تامًّا: ما في ملفّ الاستثناء، والمفرد، وما يبدأ تفكيكُه بمحرفٍ رتبتُه غيرُ صفر (D111).
        let singleton = parts.len() == 1;
        let non_starter = data.ccc(parts[0]) != 0;
        if excluded.contains(&cp) || singleton || non_starter {
            continue;
        }
        // ومحرفٌ رتبتُه غيرُ صفر يبدأ تفكيكُه بمحرفٍ رتبتُه صفر لا يقع في Unicode، فإن وقع فهو يحتاج نظرًا.
        if entry.ccc != 0 {
            return Err(format!(
                "U+{cp:04X}: combining character decomposes to a starter"
            ));
        }
        if parts.len() != 2 {
            return Err(format!(
                "U+{cp:04X}: canonical decomposition of {} characters is not excluded",
                parts.len()
            ));
        }
        if compose.insert((parts[0], parts[1]), cp).is_some() {
            return Err(format!(
                "U+{:04X} U+{:04X}: two primary composites",
                parts[0], parts[1]
            ));
        }
    }

    let mut out = String::new();
    out.push_str(
        "// Generated by crates/sad_unicode/ucd_gen.rs from data/unicode/. Do not edit.\n\n",
    );
    let (major, minor, update) = version;
    out.push_str(&format!(
        "/// The pinned Unicode version of these tables.\npub const UNICODE_VERSION: (u8, u8, u8) = ({major}, {minor}, {update});\n\n"
    ));
    out.push_str("const CCC: &[(char, u8)] = &[\n");
    for (&cp, entry) in &data.entries {
        if entry.ccc != 0 {
            out.push_str(&format!("    ({}, {}),\n", char_lit(cp)?, entry.ccc));
        }
    }
    out.push_str("];\n\n");
    write_decompositions(&mut out, "CANONICAL", &canonical)?;
    write_decompositions(&mut out, "COMPATIBILITY", &compatibility)?;
    write_classes(&mut out, "WORD", &data, WORD_CLASSES)?;
    write_classes(&mut out, "LETTER", &data, LETTER_CLASSES)?;
    out.push_str("const COMPOSE: &[(char, char, char)] = &[\n");
    for (&(first, second), &composite) in &compose {
        out.push_str(&format!(
            "    ({}, {}, {}),\n",
            char_lit(first)?,
            char_lit(second)?,
            char_lit(composite)?
        ));
    }
    out.push_str("];\n");
    Ok(out)
}

/// الإصدارُ من السطر الأوّل: «# CompositionExclusions-18.0.0.txt».
fn version(exclusions: &str) -> Result<(u8, u8, u8), String> {
    let first = exclusions.lines().next().unwrap_or_default();
    let number = first
        .strip_prefix("# CompositionExclusions-")
        .and_then(|rest| rest.strip_suffix(".txt"))
        .ok_or("CompositionExclusions.txt: first line must name the version")?;
    let bad = || format!("CompositionExclusions.txt: bad version {number:?}");
    let parts = number
        .split('.')
        .map(|p| decimal(p).ok_or_else(bad))
        .collect::<Result<Vec<u8>, _>>()?;
    match parts[..] {
        [major, minor, update] => Ok((major, minor, update)),
        _ => Err(bad()),
    }
}

fn parse_unicode_data(text: &str) -> Result<Data, String> {
    let mut entries = BTreeMap::new();
    let mut ranges = Vec::new();
    let mut categories = Vec::new();
    let mut open_range: Option<(u32, String, String)> = None;
    for (index, line) in text.lines().enumerate() {
        let at = || format!("UnicodeData.txt line {}", index + 1);
        if line.is_empty() {
            continue;
        }
        let fields: Vec<&str> = line.split(';').collect();
        if fields.len() != 15 {
            return Err(format!(
                "{}: expected 15 fields, found {}",
                at(),
                fields.len()
            ));
        }
        let raw =
            hex(fields[0]).ok_or_else(|| format!("{}: bad code point {:?}", at(), fields[0]))?;
        let ccc = decimal(fields[3])
            .ok_or_else(|| format!("{}: bad combining class {:?}", at(), fields[3]))?;
        let name = fields[1];
        let category = fields[2];
        if !GENERAL_CATEGORIES.contains(&category) {
            return Err(format!("{}: unknown general category {category:?}", at()));
        }

        // المدى يُذكر بسطرين «<الاسم, First>» و«<الاسم, Last>»، ولا رتبةَ له ولا تفكيك.
        let range_first = name
            .strip_prefix('<')
            .and_then(|n| n.strip_suffix(", First>"));
        let range_last = name
            .strip_prefix('<')
            .and_then(|n| n.strip_suffix(", Last>"));
        let is_bound = range_first.is_some() || range_last.is_some();
        if is_bound && (ccc != 0 || !fields[5].is_empty()) {
            return Err(format!("{}: range bound with properties", at()));
        }
        if is_bound && raw > 0x10_FFFF {
            return Err(format!("{}: range bound beyond U+10FFFF", at()));
        }
        match (range_first, range_last, open_range.take()) {
            (Some(n), None, None) => {
                open_range = Some((raw, n.to_owned(), category.to_owned()));
                continue;
            }
            (None, Some(n), Some((start, open, open_category))) if n == open && start < raw => {
                if let Some((&cp, _)) = entries.range(start..=raw).next() {
                    return Err(format!("{}: U+{cp:04X} inside the range", at()));
                }
                if open_category != category {
                    return Err(format!("{}: range bounds differ in general category", at()));
                }
                // ونصفا الزوج البديل ليسا محرفين، فلا يدخلان جدولًا إلّا بصنفهما Cs.
                if start <= SURROGATE_LAST && raw >= SURROGATE_FIRST && category != "Cs" {
                    return Err(format!(
                        "{}: surrogate range in general category {category}",
                        at()
                    ));
                }
                ranges.push((start, raw));
                categories.push((start, raw, category.to_owned()));
                continue;
            }
            (None, None, None) => {}
            _ => return Err(format!("{}: unmatched range bound", at())),
        }

        // ونصفا الزوج البديل مذكوران مدياتٍ بحدّيها فيما سبق، وليسا محرفين.
        let cp = scalar(raw).ok_or_else(|| format!("{}: bad code point {:?}", at(), fields[0]))?;
        let decomposition = parse_decomposition(fields[5]).map_err(|e| format!("{}: {e}", at()))?;
        if decomposition.is_some() && (HANGUL_FIRST..=HANGUL_LAST).contains(&cp) {
            return Err(format!(
                "{}: Hangul syllables decompose algorithmically",
                at()
            ));
        }
        if ranges.iter().any(|&(a, b)| (a..=b).contains(&cp)) {
            return Err(format!("{}: U+{cp:04X} inside a range", at()));
        }
        let entry = Entry { ccc, decomposition };
        if entries.insert(cp, entry).is_some() {
            return Err(format!("{}: U+{cp:04X} listed twice", at()));
        }
        categories.push((cp, cp, category.to_owned()));
    }
    if open_range.is_some() {
        return Err("UnicodeData.txt: range without its last line".to_owned());
    }
    if entries.is_empty() {
        return Err("UnicodeData.txt: no characters".to_owned());
    }
    Ok(Data {
        entries,
        ranges,
        categories,
    })
}

/// جدولُ ما أوّلُ صنفه من `classes`: المحارفُ والمدياتُ مرتّبةً، وما تجاور منها مدًى واحد.
fn write_classes(
    out: &mut String,
    name: &str,
    data: &Data,
    classes: &[char],
) -> Result<(), String> {
    let mut spans: Vec<(u32, u32)> = data
        .categories
        .iter()
        .filter(|(_, _, category)| category.starts_with(classes))
        .map(|&(start, end, _)| (start, end))
        .collect();
    spans.sort_unstable();
    let mut merged: Vec<(u32, u32)> = Vec::new();
    for (start, end) in spans {
        match merged.last_mut() {
            Some(last) if last.1.checked_add(1) == Some(start) => last.1 = end,
            _ => merged.push((start, end)),
        }
    }
    out.push_str(&format!("const {name}: &[(char, char)] = &[\n"));
    for (start, end) in merged {
        out.push_str(&format!(
            "    ({}, {}),\n",
            char_lit(start)?,
            char_lit(end)?
        ));
    }
    out.push_str("];\n\n");
    Ok(())
}

/// الحقلُ السادس: فارغ، أو «<وسم> نقاط» لتفكيك التوافق، أو «نقاط» للتفكيك القانونيّ.
fn parse_decomposition(field: &str) -> Result<Option<(bool, Vec<u32>)>, String> {
    if field.is_empty() {
        return Ok(None);
    }
    let (compat, rest) = match field.strip_prefix('<') {
        Some(tagged) => {
            let (tag, rest) = tagged
                .split_once("> ")
                .ok_or_else(|| format!("bad decomposition {field:?}"))?;
            if !COMPAT_TAGS.contains(&tag) {
                return Err(format!("unknown decomposition tag {tag:?}"));
            }
            (true, rest)
        }
        None => (false, field),
    };
    let parts = rest
        .split(' ')
        .map(|p| {
            hex(p)
                .and_then(scalar)
                .ok_or_else(|| format!("bad code point {p:?}"))
        })
        .collect::<Result<Vec<_>, _>>()?;
    Ok(Some((compat, parts)))
}

fn parse_exclusions(text: &str, data: &Data) -> Result<Vec<u32>, String> {
    let mut excluded = Vec::new();
    for (index, line) in text.lines().enumerate() {
        let content = line.split('#').next().unwrap_or_default().trim();
        if content.is_empty() {
            continue;
        }
        let at = format!("CompositionExclusions.txt line {}", index + 1);
        let cp = hex(content)
            .and_then(scalar)
            .ok_or_else(|| format!("{at}: bad code point {content:?}"))?;
        if excluded.contains(&cp) {
            return Err(format!("{at}: U+{cp:04X} listed twice"));
        }
        match data.entries.get(&cp).and_then(|e| e.decomposition.as_ref()) {
            Some((false, _)) => excluded.push(cp),
            _ => {
                return Err(format!("{at}: U+{cp:04X} has no canonical decomposition"));
            }
        }
    }
    Ok(excluded)
}

/// يفكّك المحرفَ إلى آخره: القانونيَّ وحده، أو القانونيَّ والتوافقيَّ معًا.
fn expand(cp: u32, data: &Data, compat: bool, depth: u32) -> Result<Vec<u32>, String> {
    if depth > 32 {
        return Err(format!("U+{cp:04X}: decomposition does not end"));
    }
    match data.entries.get(&cp).and_then(|e| e.decomposition.as_ref()) {
        Some((is_compat, parts)) if compat || !is_compat => {
            let mut out = Vec::new();
            for &part in parts {
                out.extend(expand(part, data, compat, depth + 1)?);
            }
            Ok(out)
        }
        _ => Ok(vec![cp]),
    }
}

/// الجدولُ صفوفٌ (المحرف، البداية، الطول) في مصفوفةٍ مسطّحةٍ واحدة.
fn write_decompositions(
    out: &mut String,
    name: &str,
    table: &BTreeMap<u32, Vec<u32>>,
) -> Result<(), String> {
    let mut flat = Vec::new();
    out.push_str(&format!("const {name}: &[(char, u16, u8)] = &[\n"));
    for (&cp, parts) in table {
        // البدايةُ وحدها بعرض u16، والنهايةُ تُحسب وقتَ التشغيل بـusize، فلا يُفحص مجموعُهما.
        let start = u16::try_from(flat.len()).map_err(|_| format!("{name}: table too large"))?;
        let len =
            u8::try_from(parts.len()).map_err(|_| format!("U+{cp:04X}: decomposition too long"))?;
        out.push_str(&format!("    ({}, {start}, {len}),\n", char_lit(cp)?));
        flat.extend_from_slice(parts);
    }
    out.push_str("];\n\n");
    out.push_str(&format!("const {name}_DATA: &[char] = &[\n"));
    for &cp in &flat {
        out.push_str(&format!("    {},\n", char_lit(cp)?));
    }
    out.push_str("];\n\n");
    Ok(())
}

/// نقطةُ ترميزٍ بحروفٍ ستّ عشريّةٍ كبيرة، من أربع خاناتٍ إلى ستّ، كما في ملفّات Unicode.
fn hex(text: &str) -> Option<u32> {
    let well_formed = (4..=6).contains(&text.len())
        && text
            .bytes()
            .all(|b| b.is_ascii_digit() || (b'A'..=b'F').contains(&b));
    if !well_formed {
        return None;
    }
    u32::from_str_radix(text, 16).ok()
}

/// عددٌ عشريٌّ بأرقامٍ وحدها، بلا إشارة.
fn decimal(text: &str) -> Option<u8> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_digit()) {
        return None;
    }
    text.parse().ok()
}

fn scalar(cp: u32) -> Option<u32> {
    char::from_u32(cp).map(|_| cp)
}

fn char_lit(cp: u32) -> Result<String, String> {
    char::from_u32(cp)
        .map(|_| format!("'\\u{{{cp:04X}}}'"))
        .ok_or_else(|| format!("U+{cp:04X} is not a scalar value"))
}
