//! المعرّف (ق‑١١ أ) ومحارفُ الأرقام فيه (ق‑١١ ب)، وصورةُ مقارنته (ك‑١).
//!
//! المفردةُ تبدأ بمحرف اسم، وتمتدّ ما دامت المحارفُ محارفَ اسم: الحروفُ والعلاماتُ والأرقامُ من بيانات
//! Unicode (`sad_unicode::is_word`)، و`_`. فيُقرأ ما لا يُقبل من المعرّف داخل
//! المفردة، ثمّ يُرفض بخطئه، ولا يقطعها، فلا تتوالى الأخطاء.
//! وجداولُ ص (الحروفُ والتشكيلُ والأرقامُ والتوحيدُ والبدائل) مولَّدةٌ من data/identifiers.toml.

use sad_check::sad_check;
use sad_diagnostics::{Diagnostic, Diagnostics};
use sad_span::{FileId, Span};

include!(concat!(env!("OUT_DIR"), "/identifiers.rs"));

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

/// يقرأ المفردةَ التي تبدأ عند `start` إن بدأت بمحرف اسم، ويرسل أخطاءَها إلى `diagnostics`.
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
    if key == "_" {
        return Some(Word {
            kind: WordKind::Underscore,
            end,
        });
    }
    // المعرّفُ البسيط صورتُه نصُّه، ولا خطأ فيه: حروفُه وأرقامُه مقبولة، وأرقامُه هنديّةٌ كلُّها ولا تبدؤه.
    if !is_digit(first) && token.chars().all(is_plain) {
        return Some(Word {
            kind: WordKind::Identifier { key },
            end,
        });
    }
    let span = |from: usize, to: usize| {
        let offset = |i: usize| u32::try_from(start + i).expect("source offsets fit in u32");
        Span::new(file, offset(from), offset(to))
    };
    let whole = span(0, len);
    let digits = DigitFix::new(token);

    // ويُحكم على أوّل المفردة وحروفها بصورتها بعد وضع البدائل، فيُذكر الآن ما كان سيظهر بعد تطبيقها:
    // `１ع` بديلُه `1ع`، فهو يبدأ برقم (ق‑١١ ب).
    let judged = comparison_key(&with_replacements(token));
    let digit_first = judged.chars().next().is_some_and(is_digit);
    let has_letter = judged.chars().any(is_name_start);

    // الصورةُ تبدأ برقم: مفردةٌ واحدة، والاقتراحُ نقلُ الأرقام إلى آخرها (ق‑١١ أ). ولا يُطبَّق بنقرةٍ إن
    // حذف ما ليس زينة (ق‑١١ ب).
    let moved = (digit_first && has_letter).then(|| digits.moved_to_end());
    if let Some((fixed, lossless)) = &moved {
        let diagnostic = Diagnostic::starts_with_digit(sad_diagnostics::StartsWithDigitArgs {
            suggestion: fixed,
            found: token,
        })
        .at(whole);
        diagnostics.emit(if *lossless {
            diagnostic.with_suggestion(whole, fixed.clone())
        } else {
            diagnostic
        });
    }

    if !token.chars().all(is_plain) {
        check_segments(token, digits.set, moved.is_some(), &span, diagnostics);
    }

    // الأرقامُ من مجموعتين: تُكتب كلُّها بمجموعة الرقم الأوّل (ق‑١١ ب). وإن بدأت برقمٍ فاقتراحُ
    // الخطأ السابق يجمع التصحيحين، فتذكره هذه الرسالةُ أيضًا، ولا تعديلَ ثانيًا على الموضع نفسه.
    if digits.mixed {
        let mixed = |suggestion: &str| {
            Diagnostic::mixed_digits(sad_diagnostics::MixedDigitsArgs {
                found: token,
                suggestion,
            })
            .at(whole)
        };
        diagnostics.emit(match &moved {
            Some((fixed, _)) => mixed(fixed),
            None => mixed(&digits.unified).with_suggestion(whole, digits.unified.clone()),
        });
    }

    // لا حرفَ في الصورة: كلُّها تشكيلٌ وتطويل، أو أرقامٌ معها ما ليس حرفًا، قبلها أو بعدها.
    if judged.is_empty() || (!has_letter && judged.chars().any(is_digit)) {
        diagnostics.emit(Diagnostic::no_letters(token).at(whole));
    }
    Some(Word {
        kind: WordKind::Identifier { key },
        end,
    })
}

/// تصحيحُ أرقام المفردة كلِّها مرّةً واحدة، فلا يعطي اقتراحٌ نصًّا يخطئ من جديد: ما بديلُه أرقامٌ يُكتب
/// بها (الفارسيُّ هنديّ، و`１` هو `1`)، ثمّ الأرقامُ كلُّها بمجموعة الرقم الأوّل.
struct DigitFix {
    /// النصُّ بعد التصحيحين.
    unified: String,
    /// مجموعةُ الرقم الأوّل، إن كان في المفردة رقم.
    set: Option<DigitSet>,
    /// أكانت الأرقامُ بعد وضع البدائل من مجموعتين.
    mixed: bool,
}

impl DigitFix {
    fn new(token: &str) -> Self {
        let mut spelled = String::with_capacity(token.len());
        for c in token.chars() {
            match replacement(c).filter(|r| is_digits(r)) {
                Some(digits) => spelled.push_str(&digits),
                None => spelled.push(c),
            }
        }
        let mut sets = spelled.chars().filter_map(digit_set);
        let set = sets.next();
        let mixed = set.is_some_and(|first| sets.any(|s| s != first));
        DigitFix {
            unified: in_digit_set(&spelled, set),
            set,
            mixed,
        }
    }

    /// النصُّ المصحَّح وقد نُقلت أرقامُ أوّله إلى آخره، وحُذف ما قبل أوّل حرفٍ أو `_` من غيرها، فلا يبدأ
    /// الاقتراحُ إلّا بأحدهما. ومعه: ألم يُحذف إلّا تشكيلٌ وتطويل؟ فما حُذف منه غيرُهما، كهمزةٍ منفردة
    /// أو كسر، لا يُطبَّق بنقرة.
    fn moved_to_end(&self) -> (String, bool) {
        let lead = self
            .unified
            .char_indices()
            .find(|&(_, c)| is_name_start(c))
            .map_or(self.unified.len(), |(i, _)| i);
        let (head, tail) = self.unified.split_at(lead);
        let digits: String = head.chars().filter(|&c| is_digit(c)).collect();
        let lossless = head.chars().all(|c| is_digit(c) || is_ornament(c));
        (format!("{tail}{digits}"), lossless)
    }
}

/// المفردةُ مطبَّعةً وقد وُضع بديلُ كلّ محرفٍ له بديل. تُبنى للحكم، ولا تُعرض.
fn with_replacements(token: &str) -> String {
    if token.chars().all(is_allowed) {
        return token.to_owned();
    }
    let mut out = String::with_capacity(token.len());
    for c in sad_unicode::nfc(token).chars() {
        match replacement(c) {
            Some(better) => out.push_str(&better),
            None => out.push(c),
        }
    }
    out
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

/// يفحص المفردةَ جزءًا جزءًا: المحرفُ الذي رتبتُه صفر وما يليه من علامات رتبتُها غيرُ صفر. فمحارفُ
/// المعرّف لا يركّبها التطبيعُ إلّا داخل الجزء، والخطأُ يُشار به إلى الجزء كلِّه في الملفّ.
/// و`set` مجموعةُ الرقم الأوّل في المفردة، يُكتب بها كلُّ بديلٍ رقميّ، فلا يعارض خطأَ الخلط (ق‑١١ ب).
/// و`digits_moved` أنّ المفردةَ تبدأ برقم، فاقتراحُ ذلك الخطأ يصلح أرقامَها كلَّها، ولا تعديلَ جاهزًا
/// لبديلٍ رقميٍّ وحده.
fn check_segments(
    token: &str,
    set: Option<DigitSet>,
    digits_moved: bool,
    span: &impl Fn(usize, usize) -> Span,
    diagnostics: &mut Diagnostics,
) {
    let mut bounds: Vec<usize> = token
        .char_indices()
        .filter(|&(i, c)| i == 0 || sad_unicode::canonical_combining_class(c) == 0)
        .map(|(i, _)| i)
        .collect();
    bounds.push(token.len());
    for w in bounds.windows(2) {
        let (from, to) = (w[0], w[1]);
        let segment = &token[from..to];
        let here = span(from, to);
        let composed = sad_unicode::nfc(segment);
        for c in composed.chars() {
            if is_allowed(c) {
                continue;
            }
            if in_ranges(HAMZA_MARKS, c) {
                diagnostics.emit(Diagnostic::lone_hamza_mark(&code_point(c)).at(here));
                continue;
            }
            let found = c.to_string();
            match replacement(c) {
                Some(better) => {
                    let better = in_digit_set(&better, set);
                    let diagnostic =
                        Diagnostic::lookalike_character(sad_diagnostics::LookalikeCharacterArgs {
                            found: &found,
                            code_point: &code_point(c),
                            suggestion: &better,
                        })
                        .at(here);
                    diagnostics.emit(if digits_moved && is_digits(&better) {
                        diagnostic
                    } else {
                        diagnostic.with_suggestion(here, composed.replacen(c, &better, 1))
                    });
                }
                None => diagnostics.emit(
                    Diagnostic::letter_not_allowed(sad_diagnostics::LetterNotAllowedArgs {
                        found: &found,
                        code_point: &code_point(c),
                    })
                    .at(here),
                ),
            }
        }
    }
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

/// تشكيلٌ أو تطويل، أو ما بديلُه منهما وحدهما كـU+FE77: يُحذف من الصورة.
fn is_ornament(c: char) -> bool {
    let plain = |c: char| c == TATWEEL || in_ranges(DIACRITICS, c);
    plain(c) || replacement(c).is_some_and(|r| r.chars().all(plain))
}

/// ما يصحّ أن يبدأ به الاسم: `_`، أو حرفٌ في Unicode ليس زينةً، أو ما في بديله حرفٌ كذلك كـU+2167.
/// ومنه الحرفُ الذي لا يُقبل، فله خطؤه. وليس منه الكسرُ ولا رقمُ كتابةٍ أخرى ولا علامة.
fn is_name_start(c: char) -> bool {
    let letter = |c: char| sad_unicode::is_letter(c) && c != TATWEEL;
    c == UNDERSCORE
        || match replacement(c) {
            Some(better) => better.chars().any(letter),
            None => letter(c),
        }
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

/// النصُّ وأرقامُه المقبولةُ بمجموعة `set`، أو كما هو إن لم تكن.
fn in_digit_set(text: &str, set: Option<DigitSet>) -> String {
    text.chars()
        .map(|c| set.map_or(c, |s| to_digit_set(c, s)))
        .collect()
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

fn code_point(c: char) -> String {
    format!("U+{:04X}", u32::from(c))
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
