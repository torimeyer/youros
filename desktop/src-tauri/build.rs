fn main() {
    tauri_build::try_build(
        tauri_build::Attributes::new().app_manifest(
            tauri_build::AppManifest::new().commands(&[
                "probe_local_engine",
                "launch_bundled_engine",
                "open_verified_engine",
                "your_os_bridge_invoke",
                "check_cli_readiness",
                "preview_diagnostic_report",
                "export_diagnostic_report",
                "get_migration_status",
                "repair_bundled_runtime",
                "register_background_service",
                "migrate_terminal_engine",
                "revert_to_terminal_engine",
                "check_for_desktop_updates",
            ]),
        ),
    )
    .expect("failed to run tauri-build");
}
