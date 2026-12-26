//! حالاتُ المعرّف (ق‑١١ أ وب): حدودُ المفردة، وصورةُ مقارنتها، وأخطاؤها بمواضعها واقتراحاتها.
//!
//! الحالاتُ في tests/identifier/cases.txt بنقاط الترميز، فلا عربيّةَ في الشفرة (القاعدة ٤٤)،
//! ويكتبها إنسان (القاعدة ٤٥). وصيغتُها في رأس الملفّ.

use std::fs;
use std::path::Path;

use sad_check::sad_check;
use sad_diagnostics::{Diagnostics, ErrorId, Numerals};
use sad_lexer::{Word, WordKind, scan_word};
use sad_span::{FileId, SourceMap};

/// معرِّفُ ملفٍّ مصدرٍ تُنسب إليه المواضع، يُكتب في مجلّدٍ مؤقّتٍ باسم الاختبار ويُقرأ كما يقرؤه المترجم.
fn file_id(test: &str) -> FileId {
    let dir = std::env::temp_dir().join(format!("sad_lexer_{test}_{}", std::process::id()));
    fs::create_dir_all(&dir).expect("temp dir");
    let path = dir.join(format!("a.{}", sad_span::SOURCE_EXTENSION));
    fs::write(&path, "x").expect("write source");
    let file = sad_span::read_source(&path).expect("read source");
    let _ = fs::remove_dir_all(&dir);
    SourceMap::new(0).add(file)
}

fn parse_points(field: &str) -> Result<String, String> {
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

fn parse_usize(field: &str) -> Result<usize, String> {
    field
        .trim()
        .parse()
        .map_err(|_| format!("bad offset {field:?}"))
}

/// النتيجةُ بصيغة الملفّ.
fn show_word(word: Option<&Word>) -> String {
    let points = |s: &str| {
        s.chars()
            .map(|c| format!(" {:04X}", u32::from(c)))
            .collect::<String>()
    };
    match word {
        None => "none".to_owned(),
        Some(Word {
            kind: WordKind::Underscore,
            end,
        }) => format!("underscore {end}"),
        Some(Word {
            kind: WordKind::Identifier { key },
            end,
        }) => format!("key {end}{}", points(key)),
    }
}

/// الأخطاءُ بصيغة الملفّ.
fn show_errors(diagnostics: &Diagnostics, file: FileId) -> String {
    let shown: Vec<String> = diagnostics
        .iter()
        .map(|d| {
            let span = d.span().expect("identifier errors have a span");
            sad_check!(span.file() == file);
            let mut s = format!("{} {}..{}", d.id().code(), span.start(), span.end());
            if let Some(fix) = d.suggestion() {
                sad_check!(fix.span() == span, "the fix replaces the reported span");
                s.push_str(" ->");
                for c in fix.replacement().chars() {
                    s.push_str(&format!(" {:04X}", u32::from(c)));
                }
            }
            s
        })
        .collect();
    if shown.is_empty() {
        "-".to_owned()
    } else {
        shown.join("; ")
    }
}

fn normalize_result(field: &str) -> Result<String, String> {
    let mut parts = field.split_whitespace();
    match parts.next() {
        Some("none") => Ok("none".to_owned()),
        Some("underscore") => Ok(format!(
            "underscore {}",
            parse_usize(parts.next().unwrap_or_default())?
        )),
        Some("key") => {
            let end = parse_usize(parts.next().unwrap_or_default())?;
            let rest: Vec<&str> = parts.collect();
            let key = parse_points(&rest.join(" "))?;
            let points: String = key
                .chars()
                .map(|c| format!(" {:04X}", u32::from(c)))
                .collect();
            Ok(format!("key {end}{points}"))
        }
        _ => Err(format!("bad result {field:?}")),
    }
}

#[test]
fn identifier_cases_hold() {
    let file = file_id("identifier_cases_hold");
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("tests/identifier/cases.txt");
    let text = fs::read_to_string(&path).expect("cases.txt is UTF-8");
    let mut failures = Vec::new();
    let mut count = 0;
    for (index, line) in text.lines().enumerate() {
        let line = line.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        let at = format!("cases.txt:{}", index + 1);
        let fields: Vec<&str> = line.split('|').map(str::trim).collect();
        let [input, start, result, errors] = fields.as_slice() else {
            failures.push(format!("{at}: expected 4 fields"));
            continue;
        };
        let parsed = parse_points(input).and_then(|input| {
            let start = parse_usize(start)?;
            let want = normalize_result(result)?;
            Ok((input, start, want))
        });
        let (input, start, want) = match parsed {
            Ok(p) => p,
            Err(e) => {
                failures.push(format!("{at}: {e}"));
                continue;
            }
        };
        let mut diagnostics = Diagnostics::new();
        let word = scan_word(file, &input, start, &mut diagnostics);
        let got = show_word(word.as_ref());
        let got_errors = show_errors(&diagnostics, file);
        let want_errors = errors.split_whitespace().collect::<Vec<_>>().join(" ");
        if got != want || got_errors != want_errors {
            failures.push(format!(
                "{at}: want {want} | {want_errors}\n{:width$}  got  {got} | {got_errors}",
                "",
                width = at.len()
            ));
        }
        count += 1;
    }
    sad_check!(count > 0, "no cases");
    sad_check!(failures.is_empty(), "\n{}", failures.join("\n"));
}

/// نصٌّ من الحالات: نقاطُ ترميز، أو نصٌّ لاتينيّ بين علامتي تنصيص.
fn parse_text(field: &str) -> Result<String, String> {
    match field.strip_prefix('"').and_then(|f| f.strip_suffix('"')) {
        Some(ascii) => Ok(ascii.to_owned()),
        None => parse_points(field),
    }
}

/// الأسطرُ ذاتُ المعنى في ملفّ حالات، مع رقم كلٍّ منها.
fn case_lines(name: &str) -> Vec<(String, String)> {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("tests/identifier")
        .join(name);
    let text = fs::read_to_string(&path).expect("the cases file is UTF-8");
    text.lines()
        .enumerate()
        .map(|(i, line)| (format!("{name}:{}", i + 1), line.trim().to_owned()))
        .filter(|(_, line)| !line.is_empty() && !line.starts_with('#'))
        .collect()
}

#[test]
fn messages_name_what_their_page_says() {
    let file = file_id("messages_name_what_their_page_says");
    let mut failures = Vec::new();
    for (at, line) in case_lines("messages.txt") {
        let fields: Vec<&str> = line.split('|').map(str::trim).collect();
        let [input, code, needles] = fields.as_slice() else {
            failures.push(format!("{at}: expected 3 fields"));
            continue;
        };
        let parsed = parse_points(input).and_then(|input| {
            let needles = needles
                .split(';')
                .map(|n| parse_text(n.trim()))
                .collect::<Result<Vec<_>, _>>()?;
            Ok((input, needles))
        });
        let (input, needles) = match parsed {
            Ok(p) => p,
            Err(e) => {
                failures.push(format!("{at}: {e}"));
                continue;
            }
        };
        let mut diagnostics = Diagnostics::new();
        let _ = scan_word(file, &input, 0, &mut diagnostics);
        let messages: Vec<String> = diagnostics
            .iter()
            .filter(|d| d.id().code().to_string() == *code)
            .map(|d| d.message(Numerals::Latin))
            .collect();
        let [message] = messages.as_slice() else {
            failures.push(format!("{at}: want one {code}, got {messages:?}"));
            continue;
        };
        for needle in &needles {
            if !message.contains(needle.as_str()) {
                failures.push(format!("{at}: {message:?} does not contain {needle:?}"));
            }
        }
    }
    sad_check!(
        failures.is_empty(),
        "
{}",
        failures.join(
            "
"
        )
    );
}

/// الأخطاءُ التي يعطيها نصٌّ بعد تطبيق كلّ تعديلٍ جاهزٍ فيه وحده، إن كان فيها ما لم يُذكر قبله (ق‑١١ ب).
fn fixes_that_fail_again(file: FileId, text: &str, wrong: &mut Vec<String>) {
    let scan = |text: &str| {
        let mut diagnostics = Diagnostics::new();
        let word = scan_word(file, text, 0, &mut diagnostics);
        (word, diagnostics)
    };
    let points = |s: &str| {
        s.chars()
            .map(|c| format!("{:04X}", u32::from(c)))
            .collect::<Vec<_>>()
            .join(" ")
    };
    let (_, before) = scan(text);
    let codes: Vec<u32> = before.iter().map(|d| d.id().code()).collect();
    for d in before.iter() {
        let Some(fix) = d.suggestion() else { continue };
        let at = |offset: u32| usize::try_from(offset).expect("offsets fit in usize");
        let mut fixed = text.to_owned();
        fixed.replace_range(
            at(fix.span().start())..at(fix.span().end()),
            fix.replacement(),
        );
        let (word, after) = scan(&fixed);
        let code = d.id().code();
        // خطآ الأرقام على المفردة كلِّها، فتعديلُ كلٍّ منهما يزيله.
        let whole_word = [ErrorId::StartsWithDigit, ErrorId::MixedDigits].contains(&d.id());
        let again: Vec<u32> = after
            .iter()
            .map(|d| d.id().code())
            .filter(|c| !codes.contains(c) || (whole_word && *c == code))
            .collect();
        // وتعديلُ «يبدأ برقم» يبدأ بحرفٍ أو `_`، لا بكسرٍ ولا علامة. ولا تعديلَ معه لرقمٍ وحده.
        let letter = |c: char| {
            let spelled = sad_unicode::nfkc(&c.to_string());
            c == '_' || spelled.chars().chain([c]).any(sad_unicode::is_letter)
        };
        let named = fixed.chars().next().is_some_and(letter);
        let digits_alone = d.id() == ErrorId::LookalikeCharacter
            && codes.contains(&ErrorId::StartsWithDigit.code())
            && fix.replacement().chars().all(char::is_numeric);
        let misplaced = digits_alone || (d.id() == ErrorId::StartsWithDigit && !named);
        if word.is_none() || !again.is_empty() || misplaced {
            wrong.push(format!(
                "[{}] fix of {code} -> [{}]: {again:?}",
                points(text),
                points(&fixed)
            ));
        }
    }
}

/// محارفُ تمثّل أصنافَ ما في المفردة: حرفٌ، وألفٌ تتركّب، وفارسيّ، وأرقامُ المجموعات الثلاث، ورقمٌ بعرضٍ
/// كامل، وفوقيّ، ومحوَّطٌ من رقمين، و`_`، وتطويل، وفتحة، وهمزةٌ فوقيّة، وعلامةٌ لا تُقبل، وحرفٌ لا بديلَ
/// له، وحرفُ عرضٍ بديلُه حرفان، وآخرُ بديلُه تطويلٌ وفتحة. ثمّ ما ليس حرفًا ورتبتُه صفر: محدِّدُ
/// شكل، وكسر، ورقمُ كتابةٍ أخرى. ثمّ رقمٌ رومانيٌّ بديلُه حروف.
const KINDS: [u32; 21] = [
    0x0639, 0x0627, 0x06CC, 0x0661, 0x0032, 0x06F3, 0xFF11, 0x00B2, 0x2469, 0x005F, 0x0640, 0x064E,
    0x0654, 0x06D6, 0x00E9, 0xFEFB, 0xFE77, 0xFE0F, 0x00BD, 0x0967, 0x2167,
];

/// كلُّ مفردةٍ من محرفٍ إلى ثلاثةٍ من الأصناف: لا يعطي تعديلٌ جاهزٌ نصًّا يخطئ من جديد (ق‑١١ ب).
#[test]
fn no_fix_gives_a_text_that_fails_again() {
    let file = file_id("no_fix_gives_a_text_that_fails_again");
    let kinds: Vec<char> = KINDS.iter().filter_map(|&c| char::from_u32(c)).collect();
    sad_check!(kinds.len() == KINDS.len());
    let mut wrong = Vec::new();
    let mut words = vec![String::new()];
    for _ in 0..3 {
        words = words
            .iter()
            .flat_map(|w| kinds.iter().map(move |c| format!("{w}{c}")))
            .collect();
        for w in &words {
            fixes_that_fail_again(file, w, &mut wrong);
        }
    }
    let shown = wrong.iter().take(20).cloned().collect::<Vec<_>>();
    sad_check!(wrong.is_empty(), "{}:\n{}", wrong.len(), shown.join("\n"));
}

/// وكلُّ محرف اسمٍ يغيّره NFKC أو ليس حرفًا، وحده وبجانب حرفٍ ورقم، فلا يفلت ما لا صنفَ له فوق.
#[test]
fn no_unusual_character_has_a_fix_that_fails_again() {
    let file = file_id("no_unusual_character_has_a_fix_that_fails_again");
    let [letter, _, _, indic, latin, ..] = KINDS.map(|c| char::from_u32(c).expect("a character"));
    let mut wrong = Vec::new();
    let mut count = 0;
    for c in ('\0'..=char::MAX).filter(|&c| sad_unicode::is_word(c)) {
        let alone = c.to_string();
        if sad_unicode::is_letter(c) && sad_unicode::nfkc(&alone) == alone {
            continue;
        }
        count += 1;
        for text in [
            alone,
            format!("{c}{letter}"),
            format!("{letter}{c}"),
            format!("{letter}{indic}{c}"),
            format!("{letter}{latin}{c}"),
            format!("{latin}{c}"),
            format!("{latin}{c}{letter}"),
            format!("{c}{latin}"),
        ] {
            fixes_that_fail_again(file, &text, &mut wrong);
        }
    }
    sad_check!(count > 1000, "{count} characters");
    let shown = wrong.iter().take(20).cloned().collect::<Vec<_>>();
    sad_check!(wrong.is_empty(), "{}:\n{}", wrong.len(), shown.join("\n"));
}

/// كلُّ رمزٍ أحال tested_elsewhere.txt حالاتِه إلى هذا الملفّ له حالةٌ في cases.txt.
#[test]
fn every_identifier_error_has_a_case() {
    let path = Path::new(env!("CARGO_MANIFEST_DIR"))
        .join("../../tests/diagnostics/identifiers/tested_elsewhere.txt");
    let listed = fs::read_to_string(&path).expect("tested_elsewhere.txt is UTF-8");
    let codes: Vec<&str> = listed
        .lines()
        .filter(|l| !l.starts_with('#'))
        .filter_map(|l| l.split_whitespace().next())
        .collect();
    sad_check!(!codes.is_empty());
    let errors: Vec<String> = case_lines("cases.txt")
        .into_iter()
        .filter_map(|(_, line)| line.rsplit('|').next().map(str::to_owned))
        .collect();
    let missing: Vec<&&str> = codes
        .iter()
        .filter(|code| {
            !errors.iter().any(|e| {
                e.split(';')
                    .any(|one| one.split_whitespace().next() == Some(**code))
            })
        })
        .collect();
    sad_check!(missing.is_empty(), "no case for {missing:?}");
}

#[test]
#[should_panic(expected = "inside a character")]
fn a_word_starting_inside_a_character_is_a_bug() {
    let file = file_id("a_word_starting_inside_a_character_is_a_bug");
    let mut diagnostics = Diagnostics::new();
    let mut text = String::from("a");
    text.push(char::from_u32(0x00E9).expect("a two-byte character"));
    let _ = scan_word(file, &text, 2, &mut diagnostics);
}

#[test]
fn a_word_starting_past_the_end_is_none() {
    let file = file_id("a_word_starting_past_the_end_is_none");
    let mut diagnostics = Diagnostics::new();
    sad_check!(scan_word(file, "ab", 2, &mut diagnostics).is_none());
    sad_check!(scan_word(file, "ab", 7, &mut diagnostics).is_none());
    sad_check!(diagnostics.iter().count() == 0);
}
