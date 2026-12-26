//! صيغُ التطبيع الأربع (UAX #15): NFD وNFC وNFKD وNFKC، بجداول Unicode المثبَّتة (ق‑٨).
//!
//! الجداولُ مولَّدةٌ من data/unicode/ (القاعدة ٤٤)، ويختبرها ملفُّ المطابقة الرسميّ
//! NormalizationTest.txt في tests/normalization.rs.

include!(concat!(env!("OUT_DIR"), "/normalization.rs"));

// المقاطعُ الكوريّة تُفكَّك وتُركَّب بالحساب (Unicode، الفصل ٣.١٢).
const S_BASE: u32 = 0xAC00;
const L_BASE: u32 = 0x1100;
const V_BASE: u32 = 0x1161;
const T_BASE: u32 = 0x11A7;
const L_COUNT: u32 = 19;
const V_COUNT: u32 = 21;
const T_COUNT: u32 = 28;
const N_COUNT: u32 = V_COUNT * T_COUNT;
const S_COUNT: u32 = L_COUNT * N_COUNT;

/// رتبةُ التركيب القانونيّة (Canonical_Combining_Class)، وصفرٌ لما ليس في الجدول.
pub fn canonical_combining_class(c: char) -> u8 {
    CCC.binary_search_by_key(&c, |&(k, _)| k)
        .map_or(0, |i| CCC[i].1)
}

/// محرفُ اسمٍ عدا `_`: من الحروف أو العلامات أو الأرقام في Unicode (General_Category L وM وN).
/// و`_` من سياسة ص، فيزيدها `sad_lexer`.
/// والجدولُ في الملفّ المولَّد نفسِه، فهو من UnicodeData.txt كجداول التطبيع.
pub fn is_word(c: char) -> bool {
    in_table(WORD, c)
}

/// حرفٌ في Unicode (General_Category L)، ومنه التطويل، لا العلاماتُ ولا الأرقام.
pub fn is_letter(c: char) -> bool {
    in_table(LETTER, c)
}

/// أفي مدًى من جدولٍ مدياتُه مرتّبةٌ لا تتداخل.
fn in_table(table: &[(char, char)], c: char) -> bool {
    table
        .binary_search_by(|&(start, end)| {
            if end < c {
                std::cmp::Ordering::Less
            } else if start > c {
                std::cmp::Ordering::Greater
            } else {
                std::cmp::Ordering::Equal
            }
        })
        .is_ok()
}

// نصُّ ASCII ثابتٌ في الصيغ الأربع: لا تفكيكَ لمحارفه ولا رتبة، فتنسخه الدوالُّ الأربعُ كما هو.

/// التفكيكُ القانونيّ (NFD).
pub fn nfd(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    decompose(text, false).into_iter().map(|(c, _)| c).collect()
}

/// التفكيكُ التوافقيّ (NFKD).
pub fn nfkd(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    decompose(text, true).into_iter().map(|(c, _)| c).collect()
}

/// التفكيكُ القانونيّ ثمّ التركيب (NFC).
pub fn nfc(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    compose(decompose(text, false))
}

/// التفكيكُ التوافقيّ ثمّ التركيب (NFKC).
pub fn nfkc(text: &str) -> String {
    if text.is_ascii() {
        return text.to_owned();
    }
    compose(decompose(text, true))
}

/// يفكّك كلَّ محرفٍ إلى آخره ومعه رتبتُه، ثمّ يرتّب العلاماتِ ترتيبًا قانونيًّا.
fn decompose(text: &str, compat: bool) -> Vec<(char, u8)> {
    let mut out = Vec::with_capacity(text.chars().count());
    let mut push = |c: char| out.push((c, canonical_combining_class(c)));
    for c in text.chars() {
        if let Some((l, v, t)) = hangul_parts(c) {
            push(l);
            push(v);
            if let Some(t) = t {
                push(t);
            }
        } else if let Some(parts) = lookup(c, compat) {
            parts.iter().copied().for_each(&mut push);
        } else {
            push(c);
        }
    }
    reorder(&mut out);
    out
}

fn lookup(c: char, compat: bool) -> Option<&'static [char]> {
    let (table, data) = if compat {
        (COMPATIBILITY, COMPATIBILITY_DATA)
    } else {
        (CANONICAL, CANONICAL_DATA)
    };
    let i = table.binary_search_by_key(&c, |&(k, _, _)| k).ok()?;
    let (_, start, len) = table[i];
    let start = usize::from(start);
    // الفهرسةُ تنهار إن خرج الصفُّ عن مصفوفته، وهو خطأٌ في المولّد لا يُبتلع.
    Some(&data[start..start + usize::from(len)])
}

/// أجزاءُ المقطع الكوريّ: L وV، وT إن كان.
fn hangul_parts(c: char) -> Option<(char, char, Option<char>)> {
    let index = u32::from(c).checked_sub(S_BASE).filter(|&i| i < S_COUNT)?;
    let jamo = |cp: u32| char::from_u32(cp).expect("Hangul jamo are scalar values");
    let t = index % T_COUNT;
    Some((
        jamo(L_BASE + index / N_COUNT),
        jamo(V_BASE + (index % N_COUNT) / T_COUNT),
        (t != 0).then(|| jamo(T_BASE + t)),
    ))
}

/// ترتيبٌ مستقرٌّ لكلّ سلسلة علاماتٍ رتبُها غيرُ صفر.
fn reorder(chars: &mut [(char, u8)]) {
    let mut start = 0;
    while start < chars.len() {
        if chars[start].1 == 0 {
            start += 1;
            continue;
        }
        let mut end = start;
        while end < chars.len() && chars[end].1 != 0 {
            end += 1;
        }
        chars[start..end].sort_by_key(|&(_, ccc)| ccc);
        start = end;
    }
}

/// التركيبُ القانونيّ: يُركَّب المحرفُ مع آخر محرفٍ رتبتُه صفر إن لم يُحجب عنه.
fn compose(chars: Vec<(char, u8)>) -> String {
    let mut out: Vec<char> = Vec::with_capacity(chars.len());
    let mut starter: Option<usize> = None;
    // رتبةُ آخر محرفٍ أُضيف بعد المحرف الأساس، ولا شيءَ إن تلاه مباشرة.
    // والمدخلُ مرتّبٌ قانونيًّا، فهي أكبرُ رتبةٍ بينهما، وتكفي للحجب.
    let mut last_ccc: Option<u8> = None;
    for (c, ccc) in chars {
        if let Some(s) = starter {
            let blocked = last_ccc.is_some_and(|last| last >= ccc);
            if !blocked && let Some(composite) = pair(out[s], c) {
                out[s] = composite;
                continue;
            }
        }
        if ccc == 0 {
            starter = Some(out.len());
            last_ccc = None;
        } else {
            last_ccc = Some(ccc);
        }
        out.push(c);
    }
    out.into_iter().collect()
}

fn pair(first: char, second: char) -> Option<char> {
    let (a, b) = (u32::from(first), u32::from(second));
    // يتركّب L مع V مقطعَ LV.
    if let (Some(l), Some(v)) = (a.checked_sub(L_BASE), b.checked_sub(V_BASE))
        && l < L_COUNT
        && v < V_COUNT
    {
        return char::from_u32(S_BASE + (l * V_COUNT + v) * T_COUNT);
    }
    // ويتركّب LV مع T مقطعَ LVT.
    if let (Some(s), Some(t)) = (a.checked_sub(S_BASE), b.checked_sub(T_BASE))
        && s < S_COUNT
        && s % T_COUNT == 0
        && t > 0
        && t < T_COUNT
    {
        return char::from_u32(a + t);
    }
    COMPOSE
        .binary_search_by(|&(x, y, _)| (x, y).cmp(&(first, second)))
        .ok()
        .map(|i| COMPOSE[i].2)
}
