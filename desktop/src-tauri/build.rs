fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&[
                "probe_local_engine",
                "launch_bundled_engine",
                "open_verified_engine",
                "your_os_bridge_invoke",
            ]),
        ),
    )
    .expect("failed to run tauri-build");
}
