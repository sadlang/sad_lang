//! يولّد جداولَ التطبيع من ملفّات Unicode المثبَّتة في data/unicode/ بالمولّد في ucd_gen.rs (ق‑٨).

use std::env;
use std::fs;
use std::path::PathBuf;

#[path = "ucd_gen.rs"]
mod ucd_gen;

fn main() -> Result<(), String> {
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR").map_err(|e| e.to_string())?);
    let dir = manifest.join("../../data/unicode");
    let unicode_data = dir.join("UnicodeData.txt");
    let exclusions = dir.join("CompositionExclusions.txt");
    println!("cargo:rerun-if-changed={}", unicode_data.display());
    println!("cargo:rerun-if-changed={}", exclusions.display());
    println!("cargo:rerun-if-changed=ucd_gen.rs");
    let read = |p: &PathBuf| fs::read_to_string(p).map_err(|e| format!("{}: {e}", p.display()));
    let code = ucd_gen::generate(&read(&unicode_data)?, &read(&exclusions)?)
        .map_err(|e| format!("data/unicode/: {e}"))?;
    let out = PathBuf::from(env::var("OUT_DIR").map_err(|e| e.to_string())?);
    fs::write(out.join("normalization.rs"), code).map_err(|e| e.to_string())
}
