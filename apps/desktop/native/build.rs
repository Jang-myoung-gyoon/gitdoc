fn main() {
    println!("cargo:rerun-if-changed=gitdoc.rc");
    println!("cargo:rerun-if-changed=../icons/gitdoc.ico");
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("windows") {
        embed_resource::compile_for("gitdoc.rc", ["gitdoc-desktop"], embed_resource::NONE)
            .manifest_required()
            .expect("compile the GitDoc application icon");
    }
    if std::env::var("CARGO_CFG_TARGET_OS").as_deref() == Ok("macos")
        && std::env::var_os("CARGO_FEATURE_HANGUL_DISPLAY_QA").is_some()
    {
        println!("cargo:rerun-if-changed=src/hangul_display_qa.m");
        for framework in ["AppKit", "Metal", "QuartzCore"] {
            println!("cargo:rustc-link-lib=framework={framework}");
        }
        cc::Build::new()
            .file("src/hangul_display_qa.m")
            .flag("-fobjc-arc")
            .flag("-fblocks")
            .compile("gitdoc_hangul_display_qa");
    }
}
