use std::{env, path::PathBuf, process::Command};

const TARGET_OS: &str = "CARGO_CFG_TARGET_OS";
const MAC: &str = "macos";
const TARGET: &str = "TARGET";
const OUTPUT: &str = "OUT_DIR";
const SOURCE: &str = "src/menubar.m";
const OBJECT: &str = "menubar.o";
const COMPILER: &str = "clang";
const FLAGS: [&str; 4] = ["-fobjc-arc", "-Wall", "-c", "-target"];
const WRITE_OBJECT: &str = "-o";

fn main() {
    println!("cargo:rerun-if-changed={SOURCE}");
    if env::var(TARGET_OS).as_deref() != Ok(MAC) {
        return;
    }
    let object = PathBuf::from(env::var_os(OUTPUT).unwrap()).join(OBJECT);
    let status = Command::new(COMPILER)
        .args(FLAGS)
        .arg(env::var(TARGET).unwrap())
        .args([SOURCE, WRITE_OBJECT])
        .arg(&object)
        .status()
        .expect("Cannot start Apple Clang");
    assert!(status.success(), "Cannot build the Firstmate status menu");
    println!("cargo:rustc-link-arg={}", object.display());
    println!("cargo:rustc-link-lib=framework=AppKit");
    println!("cargo:rustc-link-lib=objc");
}
