//! يولّد جداولَ المعرّف من data/identifiers.toml بالمولّد في ident_gen.rs (ق‑١١ أ وب).

use std::env;
use std::fs;
use std::path::PathBuf;

#[path = "ident_gen.rs"]
mod ident_gen;

fn main() -> Result<(), String> {
    let manifest = PathBuf::from(env::var("CARGO_MANIFEST_DIR").map_err(|e| e.to_string())?);
    let data = manifest.join("../../data/identifiers.toml");
    println!("cargo:rerun-if-changed={}", data.display());
    println!("cargo:rerun-if-changed=ident_gen.rs");
    let text = fs::read_to_string(&data).map_err(|e| format!("{}: {e}", data.display()))?;
    let code = ident_gen::generate(&text).map_err(|e| format!("data/identifiers.toml: {e}"))?;
    let out = PathBuf::from(env::var("OUT_DIR").map_err(|e| e.to_string())?);
    fs::write(out.join("identifiers.rs"), code).map_err(|e| e.to_string())
}
