# Desktop Shared Contract Fixtures

These JSON files hold the shared test vectors that keep the Python backend (`api/`), the Rust desktop shell (`desktop/src-tauri/`), and the TypeScript web app (`app/src/lib/`) in exact agreement.

## Files

- `engine_auth_vectors.json`: Exact HMAC-SHA256 challenge vectors using the `{nonce}:{instance_id}:{port}` message format, plus tampered and invalid-nonce cases. Verified by `api/tests/test_desktop_contracts.py` and `desktop/src-tauri/src/engine_auth.rs`.
- `bridge_gate_vectors.json`: The four allowlisted desktop bridge commands (`pickWorkspaceFolder`, `openExternalURL`, `getShellCapabilities`, `focusMainWindow`), disallowed commands, and allowed vs blocked external URL schemes. Verified by `app/src/lib/desktopBridge.test.ts` and `api/tests/test_desktop_contracts.py`.
- `runtime_isolation_vectors.json`: Release vs development runtime defaults (port `8000` and `.youros` vs port `18765` and `.youros-dev`) plus the list of production targets that development mode must never touch. Verified by `api/tests/test_desktop_contracts.py`.
- `owner_approval_vectors.json`: Shared cross-platform owner approval challenge/response vectors (valid receipt, tampered action/target_hash/nonce, denied/cancelled outcomes) and platform-to-device metadata (`darwin`/`local_mac`, `win32`/`local_windows`, `linux`/`local_linux`). Verified by `desktop/src-tauri/src/approval_probe.rs` and `api/tests/test_desktop_contracts.py`.
- `notification_dedup_vectors.json`: Shared notification deduplication and click-to-focus safe route vectors (256-ID FIFO ring buffer, 900-second approval TTL, initial snapshot seeding, duplicate/read/high-water/expiry/focus suppression, and safe vs blocked routes). Verified by `desktop/src-tauri/src/notifications.rs` and `api/tests/test_desktop_contracts.py`.

## Updating

If any protocol detail changes (HMAC message format, allowed bridge commands, URL schemes, or runtime ports), update the JSON fixture first and verify all three test suites (Python, Rust, and TypeScript) pass against the same file.
