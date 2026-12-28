# Security

If you find a security vulnerability in yourOS, please report it privately using GitHub's security advisories ("Report a vulnerability" under the repository's Security tab) instead of opening a public issue. Include steps to reproduce if you can. You will get a response within 48 hours.

We take all reports seriously, even if the issue turns out to be low severity.

## Webhook sender migration

Before updating, configure generic senders to include `X-YourOS-Timestamp` as integer Unix seconds. Set `X-YourOS-Signature-256` to `sha256=` followed by the hex HMAC-SHA256 using the rule secret over the ASCII timestamp, a literal dot, then the exact request body bytes. Keep clocks within five minutes. Missing timestamps and body-only signatures now return HTTP 401.

GitHub keeps its standard signature format. A matching body or delivery ID suppresses repeated dispatch for 24 hours on GitHub and ten minutes on generic rules. Reservations persist before dispatch, even if processing fails. Check for an existing task before retrying failed work manually. Identical legitimate payloads are also suppressed during that window. GitHub deliveries can be accepted again after the window closes.
