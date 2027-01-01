# Security

If you find a security vulnerability in yourOS, please report it privately using GitHub's security advisories ("Report a vulnerability" under the repository's Security tab) instead of opening a public issue. Include steps to reproduce if you can. You will get a response within 48 hours.

We take all reports seriously, even if the issue turns out to be low severity.

## Webhook sender migration

Before updating, configure generic senders to include `X-YourOS-Timestamp` as integer Unix seconds. Set `X-YourOS-Signature-256` to `sha256=` followed by the hex HMAC-SHA256 using the rule secret over the ASCII timestamp, a literal dot, then the exact request body bytes. Keep clocks within five minutes. Missing timestamps and body-only signatures now return HTTP 401.

GitHub keeps its standard signature format. A matching body or delivery ID suppresses repeated dispatch for 24 hours on GitHub and ten minutes on generic rules. Reservations persist before dispatch, even if processing fails. Check for an existing task before retrying failed work manually. Identical legitimate payloads are also suppressed during that window. GitHub deliveries can be accepted again after the window closes.

## Owner approvals

In Settings → Preferences → Owner approvals (shown as **Mac approvals** on macOS), choose an action and select **Allow once** to approve it in advance. Any local caller, including an agent, can use that permission on any matching target. It ends after one attempt, five minutes, revocation, or a backend restart. The backend also discards it if it observes a locked session. Locking and unlocking between checks may go unnoticed.

Sensitive operations require an active, unlocked local desktop session with native owner verification: Touch ID or Mac password on macOS (`LocalAuthentication`), Windows Hello or a verified local Windows password in the Windows desktop app, or your current-user password via Polkit in the Linux `.deb` desktop app. Headless sessions, terminal-only Windows or Linux installs without the desktop approval helper, and Linux `.AppImage` installs without the host Polkit policy fail closed and cannot perform those operations through the API. This safeguard does not isolate agents with direct access to local files, command-line tools, or the backend process. Trust signing checks the file again after authentication. The signing command reopens the file, leaving a short interval in which it could change.

New phone pairings default to Interact. Review existing Full control devices separately. They keep their explicit permission, but the API denies even Full control devices access to the protected secret, approval, and review decision routes.
