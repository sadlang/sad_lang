# بياناتُ Unicode المثبَّتة

ملفّاتُ قاعدة بيانات Unicode بالإصدار **18.0.0** (ق‑٨)، كما نُشرت بايتًا بايتًا، فلا تُعدَّل باليد:

| الملفّ | مصدرُه | ما يُصنع منه |
|---|---|---|
| `UnicodeData.txt` | https://www.unicode.org/Public/18.0.0/ucd/UnicodeData.txt | رتبُ التركيب والتفكيك |
| `CompositionExclusions.txt` | https://www.unicode.org/Public/18.0.0/ucd/CompositionExclusions.txt | المستثنى من التركيب، والإصدارُ من سطره الأوّل |
| `NormalizationTest.txt` | https://www.unicode.org/Public/18.0.0/ucd/NormalizationTest.txt | اختبارُ المطابقة `crates/sad_unicode/tests/normalization.rs` |
| `LICENSE.txt` | https://www.unicode.org/license.txt | رخصةُ Unicode v3، ويذكرها `NOTICE` |
| `SHA256SUMS` | يُكتب هنا | بصماتُ الملفّات الأربعة |

ويولّد منها `crates/sad_unicode/build.rs` جداولَ التطبيع بالمولّد `ucd_gen.rs`.

**وبصماتُها في `SHA256SUMS`،** وهي بصماتُ الملفّات المنشورة في unicode.org، ويُتحقَّق منها بـ`sha256sum -c SHA256SUMS`. **وخطوتُها في البوّابة تأتي في طلب الفحوص التالي** (القاعدة ٢٠). فـ`UnicodeData.txt` بلا رأسِ إصدار، والبصمةُ هي التي تكشف ملفًّا من إصدارٍ آخر أو ملفًّا عُدِّل.

## الترقية

**تُرقّى عمدًا، لا تلقائيًّا** (ق‑٨):

1. تُنزَّل الملفّاتُ الأربعة من إصدارٍ واحد، وتُكتب بصماتُها في `SHA256SUMS`.
2. يُعدَّل الإصدارُ هنا وفي `NOTICE`، وفي مستودع التصميم: صفُّ ق‑٨ ونصُّه في `DECISIONS.md`، وصفحتا `compiler/reference/decisions/license` و`compiler/reference/internals/lexer`.
3. تُحدَّث أعدادُ أسطر الأجزاء في `crates/sad_unicode/tests/normalization.rs` إن زادت.
4. يجب أن ينجح اختبارُ المطابقة وحالاتُ `crates/sad_unicode/tests/forms/`.

**وتوحيدُ الهمزة ليس هنا،** فهو سياسةُ ص لا من Unicode.
