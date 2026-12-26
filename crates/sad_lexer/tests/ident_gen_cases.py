"""Writes the ident_gen test cases in tests/ident_gen/ from one base file.

Every reject case is the base data with one line changed, so the cases are written here
as that change and its expected message, and the folders are generated (style guide
rule 21: generated lines do not count). The gate runs it with --check, which fails if a
folder differs from what this script writes, or if a folder exists that it does not write.

    python crates/sad_lexer/tests/ident_gen_cases.py          # write the folders
    python crates/sad_lexer/tests/ident_gen_cases.py --check  # compare only
"""

import os
import sys

root = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ident_gen')
BASE = '''schema = 1

[letters]
ranges = [["U+0621", "U+063A"], ["U+0641", "U+064A"], ["U+0041", "U+005A"]]

[marks]
diacritics = [["U+064B", "U+0652"]]
tatweel = "U+0640"
hamza = [["U+0653", "U+0655"]]

[digits]
arabic_indic = "U+0660"
latin = "U+0030"
persian = "U+06F0"

[fold]
hamza = [["U+0623", "U+0627"]]

[lookalike]
letters = [["U+06CC", "U+064A"]]
'''


def sub(old, new):
    assert BASE.count(old) == 1, old
    return BASE.replace(old, new)


cases = {
    'bad_toml': ('schema = 1\nschema = 1\n', "rule 51: line 2: duplicate key 'schema'"),
    'unknown_top_key': ('extra = 1\n' + BASE, "rule 51: unknown key 'extra' in top level"),
    'bad_schema': (sub('schema = 1', 'schema = 2'), 'rule 51: schema must be 1'),
    'missing_table': (BASE[:BASE.index('[lookalike]')], 'rule 51: missing table [lookalike]'),
    'unknown_key_in_table': (sub('tatweel = "U+0640"', 'tatweel = "U+0640"\nshadda = "U+0651"'),
                             "rule 51: unknown key 'shadda' in [marks]"),
    'unknown_key_in_letters': (sub('[letters]\n', '[letters]\nextra = 1\n'), "rule 51: unknown key 'extra' in [letters]"),
    'unknown_key_in_digits': (sub('[digits]\n', '[digits]\nextra = 1\n'), "rule 51: unknown key 'extra' in [digits]"),
    'unknown_key_in_fold': (sub('[fold]\n', '[fold]\nextra = 1\n'), "rule 51: unknown key 'extra' in [fold]"),
    'unknown_key_in_lookalike': (sub('[lookalike]\n', '[lookalike]\nextra = 1\n'),
                                 "rule 51: unknown key 'extra' in [lookalike]"),
    'not_an_array': (sub('ranges = [["U+0621", "U+063A"], ["U+0641", "U+064A"], ["U+0041", "U+005A"]]', 'ranges = "U+0621"'),
                     'rule 51: [letters] ranges must be an array'),
    'not_a_string': (sub('tatweel = "U+0640"', 'tatweel = 1600'), 'rule 51: [marks] tatweel must be a string'),
    'short_code_point': (sub('tatweel = "U+0640"', 'tatweel = "U+640"'), '[marks] tatweel: bad code point "U+640"'),
    'lowercase_code_point': (sub('diacritics = [["U+064B", "U+0652"]]', 'diacritics = [["U+064b", "U+0652"]]'),
                             '[marks] diacritics: bad code point "U+064b"'),
    'no_prefix': (sub('latin = "U+0030"', 'latin = "0030"'), '[digits] latin: bad code point "0030"'),
    'surrogate': (sub('tatweel = "U+0640"', 'tatweel = "U+D800"'), '[marks] tatweel: U+D800 is not a character'),
    'not_a_pair': (sub('diacritics = [["U+064B", "U+0652"]]', 'diacritics = [["U+064B"]]'),
                   'rule 51: [marks] diacritics: each item must be a pair of strings'),
    'pair_of_numbers': (sub('diacritics = [["U+064B", "U+0652"]]', 'diacritics = [[1611, 1618]]'),
                        'rule 51: [marks] diacritics: each item must be a pair of strings'),
    'reversed_range': (sub('diacritics = [["U+064B", "U+0652"]]', 'diacritics = [["U+0652", "U+064B"]]'),
                       '[marks] diacritics: range U+0652..U+064B is reversed'),
    'empty_ranges': (sub('hamza = [["U+0653", "U+0655"]]', 'hamza = []'), '[marks] hamza is empty'),
    'overlapping_ranges': (sub('["U+0041", "U+005A"]]', '["U+0041", "U+005A"], ["U+0630", "U+0635"]]'),
                           '[letters] ranges: ranges overlap at U+0630'),
    'digits_not_ten': (sub('persian = "U+06F0"', 'persian = "U+D7F9"'),
                       '[digits] persian: U+D7F9..U+D802 is not ten characters'),
    'classes_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+0630"'), 'letters and tatweel overlap at U+0630'),
    'lookalike_of_a_letter': (sub('letters = [["U+06CC", "U+064A"]]', 'letters = [["U+0628", "U+064A"]]'),
                              'letters and lookalike letters overlap at U+0628'),
    'fold_to_non_letter': (sub('hamza = [["U+0623", "U+0627"]]', 'hamza = [["U+0623", "U+0640"]]'),
                           '[fold] hamza: U+0623 -> U+0640 must join two different letters'),
    'fold_to_itself': (sub('hamza = [["U+0623", "U+0627"]]', 'hamza = [["U+0627", "U+0627"]]'),
                       '[fold] hamza: U+0627 -> U+0627 must join two different letters'),
    'pair_listed_twice': (sub('letters = [["U+06CC", "U+064A"]]', 'letters = [["U+06CC", "U+064A"], ["U+06CC", "U+0649"]]'),
                          '[lookalike] letters: U+06CC listed twice'),
    'lookalike_to_non_letter': (sub('letters = [["U+06CC", "U+064A"]]', 'letters = [["U+06CC", "U+06A9"]]'),
                                '[lookalike] letters: U+06A9 is not a letter'),
    'fold_from_non_letter': (sub('hamza = [["U+0623", "U+0627"]]', 'hamza = [["U+0660", "U+0627"]]'),
                             '[fold] hamza: U+0660 -> U+0627 must join two different letters'),
    'touching_ranges': (sub('["U+0041", "U+005A"]]', '["U+0041", "U+005A"], ["U+063A", "U+063A"]]'),
                        '[letters] ranges: ranges overlap at U+063A'),
    'class_touching_letters': (sub('tatweel = "U+0640"', 'tatweel = "U+063A"'),
                               'letters and tatweel overlap at U+063A'),
    'diacritics_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+0652"'), 'diacritics and tatweel overlap at U+0652'),
    'hamza_marks_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+0655"'), 'tatweel and hamza marks overlap at U+0655'),
    'arabic_indic_digits_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+0669"'),
                                    'tatweel and arabic_indic digits overlap at U+0669'),
    'latin_digits_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+0039"'),
                             'tatweel and latin digits overlap at U+0039'),
    'persian_digits_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+06F9"'),
                               'tatweel and persian digits overlap at U+06F9'),
    'underscore_overlap': (sub('tatweel = "U+0640"', 'tatweel = "U+005F"'), 'tatweel and underscore overlap at U+005F'),
    'seven_digit_code_point': (sub('tatweel = "U+0640"', 'tatweel = "U+0000640"'),
                               '[marks] tatweel: bad code point "U+0000640"'),
    'ok': (BASE, 'ok'),
}

bs = chr(92)


def lit(cp):
    return "'" + bs + "u{" + cp + "}'"


def ranges(name, pairs):
    s = 'const ' + name + ': &[(char, char)] = &[\n'
    for a, b in pairs:
        s += '    (' + lit(a) + ', ' + lit(b) + '),\n'
    return s + '];\n\n'


expected_rs = ('// Generated by crates/sad_lexer/ident_gen.rs from data/identifiers.toml. Do not edit.\n\n'
               + ranges('LETTERS', [('0041', '005A'), ('0621', '063A'), ('0641', '064A')])
               + ranges('DIACRITICS', [('064B', '0652')])
               + ranges('HAMZA_MARKS', [('0653', '0655')])
               + 'const TATWEEL: char = ' + lit('0640') + ';\n'
               + 'const ARABIC_INDIC_ZERO: char = ' + lit('0660') + ';\n'
               + 'const LATIN_ZERO: char = ' + lit('0030') + ';\n'
               + 'const PERSIAN_ZERO: char = ' + lit('06F0') + ';\n\n'
               + ranges('HAMZA_FOLD', [('0623', '0627')])
               + ranges('LOOKALIKE', [('06CC', '064A')]))

files = {}
for name, (toml, expected) in cases.items():
    files[(name, 'identifiers.toml')] = toml
    files[(name, 'expected')] = expected + '\n'
    if name == 'ok':
        files[(name, 'expected.rs')] = expected_rs

if sys.argv[1:] == ['--check']:
    stale = []
    for (name, file), text in sorted(files.items()):
        path = os.path.join(root, name, file)
        try:
            with open(path, encoding='utf-8', newline='') as f:
                same = f.read() == text
        except FileNotFoundError:
            same = False
        if not same:
            stale.append(path)
    written = {(name, file) for name in os.listdir(root) for file in os.listdir(os.path.join(root, name))}
    stale += sorted(os.path.join(root, *k) for k in written - files.keys())
    if stale:
        print('stale ident_gen cases; run ' + os.path.relpath(__file__) + ':\n  ' + '\n  '.join(stale))
        sys.exit(1)
    sys.exit(0)
if sys.argv[1:]:
    sys.exit('usage: ident_gen_cases.py [--check]')
for (name, file), text in files.items():
    os.makedirs(os.path.join(root, name), exist_ok=True)
    with open(os.path.join(root, name, file), 'w', encoding='utf-8', newline='\n') as f:
        f.write(text)
