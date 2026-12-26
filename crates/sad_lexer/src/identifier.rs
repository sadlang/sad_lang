//! المعرّف (ق‑١١ أ) ومحارفُ الأرقام فيه (ق‑١١ ب)، وصورةُ مقارنته (ك‑١).
//!
//! المفردةُ تبدأ بمحرف اسم، وتمتدّ ما دامت المحارفُ محارفَ اسم: الحروفُ والعلاماتُ والأرقامُ من بيانات
//! Unicode (`sad_unicode::is_word`)، و`_`. فيُقرأ ما لا يُقبل من المعرّف داخل
//! المفردة، ثمّ يُرفض بخطئه، ولا يقطعها، فلا تتوالى الأخطاء.
//! وجداولُ ص (الحروفُ والتشكيلُ والأرقامُ والتوحيدُ والبدائل) مولَّدةٌ من data/identifiers.toml.

use sad_check::sad_check;
use sad_diagnostics::Diagnostics;
use sad_span::FileId;

include!(concat!(env!("OUT_DIR"), "/identifiers.rs"));

// علاماتُ الهمزة المنفردة يستعملها فحصُ الأخطاء حين يُضاف.
const _: &[(char, char)] = HAMZA_MARKS;

/// الشرطةُ السفليّة: من محارف المعرّف، ووحدها مفردةٌ محجوزة (ق‑١١ أ).
const UNDERSCORE: char = '_';

/// مفردةٌ تبدأ بمحرف اسم.
#[derive(Clone, Debug, PartialEq, Eq)]
pub struct Word {
    /// ما هي.
    pub kind: WordKind,
    /// إزاحةُ البايت بعد آخر محرفٍ فيها.
    pub end: usize,
}

/// نوعُ المفردة.
#[derive(Clone, Debug, PartialEq, Eq)]
pub enum WordKind {
    /// معرّفٌ وصورةُ مقارنته. والنصُّ كما كتبه المطوّرُ يُقرأ من الملفّ بموضعه.
    Identifier {
        /// صورةُ المقارنة: NFC، ثمّ حذفُ التشكيل والتطويل، ثمّ توحيدُ الهمزة، ثمّ توحيدُ الأرقام.
        key: String,
    },
    /// `_` وحدها: محجوزةٌ معناها «أتجاهل هذا»، لا معرّف.
    Underscore,
}

/// يقرأ المفردةَ التي تبدأ عند `start` إن بدأت بمحرف اسم. ولا يرسل أخطاءَها إلى `diagnostics` بعد.
/// ويُرجع `None` إن بدأ المسحُ بعد آخر النصّ، أو لم تبدأ المفردةُ بمحرف اسم، أو كانت أرقامًا وحدها،
/// فالعددُ يُحسم في مرحلةٍ تالية (ق‑١١ ب). و`start` في وسط محرفٍ خطأٌ في المستدعي.
pub fn scan_word(
    file: FileId,
    text: &str,
    start: usize,
    diagnostics: &mut Diagnostics,
) -> Option<Word> {
    if start >= text.len() {
        return None;
    }
    sad_check!(
        text.is_char_boundary(start),
        "scan_word starts inside a character at byte {start}"
    );
    let rest = &text[start..];
    let first = rest.chars().next()?;
    if !is_word_char(first) {
        return None;
    }
    let len = rest
        .char_indices()
        .find(|&(_, c)| !is_word_char(c))
        .map_or(rest.len(), |(i, _)| i);
    let token = &rest[..len];
    let end = start + len;
    if token.chars().all(is_digit) {
        return None;
    }
    // الحكمُ على الصورة لا على النصّ: `_ـ` صورتُه `_`، فهي المحجوزة (ق‑١١ ب).
    let key = comparison_key(token);
    let kind = if key == "_" {
        WordKind::Underscore
    } else {
        WordKind::Identifier { key }
    };
    let _ = (file, diagnostics);
    Some(Word { kind, end })
}

/// صورةُ المقارنة (ق‑١١ أ وب، ك‑١).
fn comparison_key(token: &str) -> String {
    if token.chars().all(is_plain) {
        return token.to_owned();
    }
    full_key(token)
}

/// صورةُ المقارنة بخطواتها كلّها، بلا الطريق السريع.
fn full_key(token: &str) -> String {
    sad_unicode::nfc(token)
        .chars()
        .filter(|&c| !in_ranges(DIACRITICS, c) && c != TATWEEL)
        .map(|c| lookup(HAMZA_FOLD, c).unwrap_or(c))
        .map(|c| to_digit_set(c, DigitSet::ArabicIndic))
        .collect()
}

/// البديلُ المعروف لمحرفٍ لا يُقبل: الرقمُ الفارسيّ، ثمّ جدولُ البدائل، ثمّ NFKC ثمّ الجدولان على ما
/// يعطيه. ولا بديلَ للمقبول، ولا إن لم يكن الناتجُ كلُّه من محارف المعرّف (ق‑١١ أ).
fn replacement(c: char) -> Option<String> {
    if is_allowed(c) {
        return None;
    }
    if let Some(d) = known(c) {
        return Some(d.to_string());
    }
    let compat = sad_unicode::nfkc(&c.to_string());
    if compat.chars().eq(std::iter::once(c)) {
        return None;
    }
    let better: String = compat.chars().map(|k| known(k).unwrap_or(k)).collect();
    better.chars().all(is_allowed).then_some(better)
}

/// بديلُ المحرف من الجدولين: الرقمُ الفارسيّ ← الهنديّ، والحرفُ الشبيه ← العربيّ.
fn known(c: char) -> Option<char> {
    digit_value(c, PERSIAN_ZERO)
        .and_then(|d| char::from_u32(u32::from(ARABIC_INDIC_ZERO) + d))
        .or_else(|| lookup(LOOKALIKE, c))
}

/// محرفُ اسم، يُقرأ مع المعرّف قُبل فيه أو رُفض: من الحروف أو العلامات أو الأرقام في Unicode، أو `_`.
fn is_word_char(c: char) -> bool {
    c == UNDERSCORE || sad_unicode::is_word(c)
}

/// من محارف المعرّف المقبولة بعد التطبيع.
fn is_allowed(c: char) -> bool {
    c == UNDERSCORE
        || in_ranges(LETTERS, c)
        || in_ranges(DIACRITICS, c)
        || c == TATWEEL
        || digit_set(c).is_some()
}

/// محرفٌ لا يغيّره التطبيعُ ولا الحذفُ ولا التوحيد، فصورةُ ما كان كلُّه منه نصُّه (الطريقُ السريع).
fn is_plain(c: char) -> bool {
    c == UNDERSCORE
        || (in_ranges(LETTERS, c) && lookup(HAMZA_FOLD, c).is_none())
        || digit_value(c, ARABIC_INDIC_ZERO).is_some()
}

/// رقمٌ مقبول، أو ما بديلُه أرقام: الفارسيُّ، والرقمُ بعرضٍ كامل، والفوقيّ، والمحوَّط.
fn is_digit(c: char) -> bool {
    digit_set(c).is_some() || replacement(c).is_some_and(|r| is_digits(&r))
}

/// أرقامٌ مقبولةٌ وحدها.
fn is_digits(text: &str) -> bool {
    !text.is_empty() && text.chars().all(|c| digit_set(c).is_some())
}

/// مجموعتا الأرقام المقبولتان.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
enum DigitSet {
    ArabicIndic,
    Latin,
}

impl DigitSet {
    fn zero(self) -> char {
        match self {
            DigitSet::ArabicIndic => ARABIC_INDIC_ZERO,
            DigitSet::Latin => LATIN_ZERO,
        }
    }
}

fn digit_set(c: char) -> Option<DigitSet> {
    [DigitSet::ArabicIndic, DigitSet::Latin]
        .into_iter()
        .find(|s| digit_value(c, s.zero()).is_some())
}

/// قيمةُ الرقم في مجموعةٍ صفرُها `zero`.
fn digit_value(c: char, zero: char) -> Option<u32> {
    u32::from(c)
        .checked_sub(u32::from(zero))
        .filter(|&d| d <= 9)
}

/// الرقمُ المقبول بمجموعة `set`، وغيرُه كما هو.
fn to_digit_set(c: char, set: DigitSet) -> char {
    digit_set(c)
        .and_then(|s| digit_value(c, s.zero()))
        .and_then(|d| char::from_u32(u32::from(set.zero()) + d))
        .unwrap_or(c)
}

fn in_ranges(ranges: &[(char, char)], c: char) -> bool {
    ranges
        .iter()
        .any(|&(first, last)| (first..=last).contains(&c))
}

fn lookup(pairs: &[(char, char)], c: char) -> Option<char> {
    pairs
        .binary_search_by_key(&c, |&(from, _)| from)
        .ok()
        .map(|i| pairs[i].1)
}

#[cfg(test)]
mod tests {
    use super::*;

    /// الطريقُ السريع يفترض أنّ المحرف البسيط لا يغيّره التطبيعُ ولا الحذفُ ولا التوحيد، وحدَه أو
    /// بجانب غيره. فيُفحص كلُّ محرفٍ بسيط وكلُّ زوجٍ منها بالطريق الكامل، فإن أضاف تعديلٌ في
    /// data/identifiers.toml حرفًا يخالف ذلك فشل هنا.
    #[test]
    fn plain_characters_keep_their_full_key() {
        let plain: Vec<char> = LETTERS
            .iter()
            .flat_map(|&(first, last)| first..=last)
            .chain((0..10).filter_map(|d| char::from_u32(u32::from(ARABIC_INDIC_ZERO) + d)))
            .chain([UNDERSCORE])
            .filter(|&c| is_plain(c))
            .collect();
        sad_check!(plain.len() > 60, "{} plain characters", plain.len());
        let mut wrong = Vec::new();
        for &a in &plain {
            for b in std::iter::once(None).chain(plain.iter().copied().map(Some)) {
                let text: String = std::iter::once(a).chain(b).collect();
                if full_key(&text) != text {
                    wrong.push(text);
                }
            }
        }
        sad_check!(wrong.is_empty(), "{wrong:?}");
    }
}
