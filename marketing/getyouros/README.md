# getyouros.com site

Static marketing site for `getyouros.com`, designed to (a) rank for "youros" on search engines, (b) give visitors a fast install path and clear product and privacy documentation, and (c) provide analytics to measure whether `youros.com` traffic leak to HugeDomains is a real problem.

## Site structure

- `index.html` (`/`): main landing page with the Converging Threads mark, split desktop hero, and KeyCraft 65 multi-AI workflow walkthrough.
- `DESIGN.md`: authoritative visual rules, pink/purple/blue color tokens, self-hosted typography, and anti-drift guardrails. Read before editing any page.
- `install.html` (`/install`): platform-specific installation instructions for macOS, Windows, Linux, and iPhone/iPad.
- `privacy.html` (`/privacy`): local-first architecture and privacy commitments.
- `about.html`, `youros-vs-claude-code.html`, `guides.html` (`/guides`), and three workflow guide pages: answer the questions people type into search engines and AI assistants.
- `keycraft.html` & `keycraft.js` (`/keycraft`): interactive KeyCraft 65 custom 65% mechanical keyboard studio sample web app (`noindex`) used in the KeyCraft 65 workflow demo.
- `release-manifest.json`: canonical source of truth for the shipped Mac `.dmg` version/URL, platform download gates, tour video duration, asset cache versions, and AI capability matrix (checked via `node scripts/sync-marketing-release.mjs --check`).
- `llms.txt`: plain fact sheet for AI assistants. Keep it in step with the pages.
- `<32 characters>.txt`: public key file for IndexNow. After publishing, run `node scripts/indexnow-ping-site.mjs` to tell Bing and others what changed.
- `404.html`: branded Converging Threads not-found page with links back to `/` and `/install`.
- `theme-init.js`: synchronous theme initializer loaded from `<head>` (prevents Light Mode flash while complying with `script-src 'self'` CSP).
- `styles.css`: shared dark and light stylesheet for all pages.
- `site.js`: shared client behavior (theme toggle, mobile navigation, accessible tab switching, lightbox viewer, copy-to-clipboard buttons, and unified 5-tab iPhone Companion simulation).
- `_headers`: Cloudflare Pages security headers (`Strict-Transport-Security`, `X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`, `Content-Security-Policy`) plus long-lived cache headers for `/assets/*` and `/favicon.svg`.
- `_redirects`: Cloudflare Pages redirects, including `/install.sh` and `/install.ps1` to the hosted installer scripts, `/roadmap` to `/features`, and 301 redirects from retired sample-app routes to `/keycraft`.
- `assets/`: social preview image (`share-card-v4.png`), Apple touch icon (`apple-touch-icon.png`), self-hosted display fonts (`fonts/`), real app screenshots (`app/`), and the tour video (`demo/youros-tour-v8.mp4`). These are cached for a year, so give a changed file a new name.
- `favicon.svg`: Converging Threads mark icon.
- `robots.txt`: allows all crawlers and points to `https://getyouros.com/sitemap.xml`.
- `sitemap.xml`: every indexed public page.

## Deploy to Cloudflare Pages

Today the site is published via `scripts/deploy-marketing-site.sh` (which runs `node scripts/sync-marketing-release.mjs --check` and `node scripts/check-marketing-site.mjs`, stages a clean temporary folder excluding `README.md`, `DESIGN.md`, `release-manifest.json`, and `.wrangler`, and deploys to Cloudflare Pages). Saving to GitHub does **not** update the live site automatically unless Git integration is enabled.

Keep every page as a flat file (`install.html`, not `install/index.html`). Cloudflare redirects folder pages to an address ending in a slash, which contradicts the address we give search engines.

### Option 1: Safe staging script deploy (recommended)

Always deploy from the repository root using `./scripts/deploy-marketing-site.sh` (never run raw `wrangler pages deploy .` directly inside `marketing/getyouros`, which would publish internal files like `README.md`, `DESIGN.md`, and `release-manifest.json`):

```bash
# From the repository root:
./scripts/deploy-marketing-site.sh

# Optional: dry-run staging + checks without publishing
./scripts/deploy-marketing-site.sh --dry-run
```

### Option 2: Git integration (if enabled later)

If you enable Cloudflare Pages Git integration later, do **not** point the build output directory directly at raw `marketing/getyouros`. Use `./scripts/deploy-marketing-site.sh` or equivalent build output staging that excludes `README.md`, `DESIGN.md`, and `release-manifest.json`:

1. In the Cloudflare dashboard: **Workers & Pages -> Create -> Pages -> Connect to Git**
2. Repository: `torimeyer/youros`
3. Production branch: `main`
4. Build command: stage clean public assets excluding `README.md`, `DESIGN.md`, and `release-manifest.json` (same exclusion list as `./scripts/deploy-marketing-site.sh`) into a clean build output directory (for example, `dist/getyouros`)
5. Build output directory: `dist/getyouros`
6. Save and deploy
7. **Custom domains -> Set up a custom domain**:
   - Add `getyouros.com` (Cloudflare auto-issues the TLS certificate)
   - Also add `www.getyouros.com` and configure a 301 redirect to `https://getyouros.com`

## Configure 301 redirects for `www.getyouros.com` and the 4 defensive domains

All four defensive domains must 301 redirect to `https://getyouros.com` while preserving path and query string, and `www.getyouros.com` must redirect to the apex `https://getyouros.com`:

- `www.getyouros.com`
- `your-operating-system.com` (and `www.your-operating-system.com`)
- `your-os.net` (and `www.your-os.net`)
- `your-os.org` (and `www.your-os.org`)
- `youros.us` (and `www.youros.us`)

### Step 1 (critical): Add proxied placeholder DNS records BEFORE adding the Redirect Rule

Cloudflare Redirect Rules only run on traffic proxied through Cloudflare. If an apex (`@`) or `www` DNS record is missing or gray-clouded (DNS only), requests never reach Cloudflare's edge and the redirect will fail or time out.

For **each** of the 4 defensive domains (`your-operating-system.com`, `your-os.net`, `your-os.org`, `youros.us`) in Cloudflare DNS:

1. Add an `AAAA` record at `@` with target `100::` and Proxy status **Proxied (orange cloud)**.
2. Add an `AAAA` record at `www` with target `100::` and Proxy status **Proxied (orange cloud)**.

For `getyouros.com`: ensure `www.getyouros.com` is added as a custom domain (or has a proxied DNS record) so Cloudflare can intercept and redirect it to the apex `https://getyouros.com`.

### Step 2: Create the 301 Dynamic Redirect rule

In the Cloudflare dashboard for each defensive zone (`your-operating-system.com`, `your-os.net`, `your-os.org`, `youros.us`):

1. **Rules -> Redirect Rules -> Create rule**
2. Name: `Redirect to getyouros.com`
3. **When incoming requests match:** Custom filter expression (replace `<domain>` with the zone domain):
   ```
   (http.host eq "<domain>") or (http.host eq "www.<domain>")
   ```
4. **Then:** Dynamic redirect, status **301**
5. **Target URL expression:**
   ```
   concat("https://getyouros.com", http.request.uri.path)
   ```
6. Preserve query string: **enabled**
7. **Deploy**

Repeat this exact pattern on `getyouros.com` for `www.getyouros.com` (`http.host eq "www.getyouros.com"` -> Dynamic 301 -> `concat("https://getyouros.com", http.request.uri.path)` with Preserve query string enabled).

## Configure Cloudflare Email Routing for `hi@getyouros.com`

Footer and contact links point to `hi@getyouros.com`. Cloudflare Email Routing forwards that to your real inbox for free.

In the Cloudflare dashboard for `getyouros.com`:

1. **Email -> Email Routing -> Get started**
2. Cloudflare auto-adds MX + TXT records
3. **Custom addresses -> Create address:** `hi` -> forward to your real email (for example, `you@example.com`)
4. Verify the destination via the email Cloudflare sends

## Enable Cloudflare Web Analytics

Free, server-side, no JS required (Pages includes it automatically when deployed via Cloudflare Pages).

1. **Analytics & Logs -> Web Analytics**
2. The `getyouros.com` site appears automatically once Pages is connected
3. Tracks: page views, visitor sources (direct/search/referral), top countries

If you want the granular JS-based analytics instead, paste the snippet from **Web Analytics -> Add a site** into the HTML pages just before `</body>` (remember to allow the Cloudflare analytics script origin in `_headers` if you add an external snippet).

## Verify Google Search Console

The critical signal for measuring `youros` search demand:

1. Go to [search.google.com/search-console](https://search.google.com/search-console)
2. **Add property -> URL prefix:** `https://getyouros.com/`
3. Verification method: **DNS TXT record** (since you control Cloudflare DNS)
4. Copy the TXT value Google gives you
5. In Cloudflare DNS for `getyouros.com`: add a TXT record with that value at `@`
6. Click verify in Search Console
7. **Submit sitemap:** in Search Console -> Sitemaps -> Add `https://getyouros.com/sitemap.xml`

The signal to watch: **Performance -> Queries -> search "youros"**. If monthly impressions grow but click-through stays low, traffic is leaking to the squatter.

## Verification commands

After DNS, Pages, and Redirect Rules are live, verify all 5 domains (`getyouros.com`, `your-operating-system.com`, `your-os.net`, `your-os.org`, `youros.us`):

```bash
# Canonical pages load with valid cert and security headers
for path in / /install /privacy /features; do
  curl -sI "https://getyouros.com${path}"
done
# expect: HTTP/2 200, content-type: text/html, and CSP / X-Frame-Options headers

# Branded 404 page
curl -sI 'https://getyouros.com/does-not-exist'
# expect: HTTP/2 404

# www.getyouros.com redirects to apex preserving path + query
curl -sI 'https://www.getyouros.com/install?source=check'
# expect: HTTP/2 301, location: https://getyouros.com/install?source=check

# All 4 defensive domains (apex and www) 301 redirect preserving path + query
for domain in your-operating-system.com your-os.net your-os.org youros.us; do
  curl -sI "https://${domain}/test?q=1"
  curl -sI "https://www.${domain}/test?q=1"
done
# expect on every response: HTTP/2 301, location: https://getyouros.com/test?q=1

# Canonical page contains "youros" for search indexing
curl -s 'https://getyouros.com/' | grep -i 'youros'

# Sitemap is reachable and lists every page
curl -s 'https://getyouros.com/sitemap.xml'

# Installer redirect works
curl -sI 'https://getyouros.com/install.sh'
```

## After 30 days, check

- Cloudflare Web Analytics: direct / search / referral breakdown
- Search Console -> Performance: impressions and clicks for query "youros"
- Search Console -> Performance: position for query "youros" (should be #1 within 60-90 days once indexed)

## When to revisit buying `youros.com`

From the plan's decision rule:

> If Search Console shows >100 monthly searches for "youros" by month 3 AND `direct` traffic share to `getyouros.com` is <30%, the leak is real and the $2k-$5k purchase becomes worth it.

HugeDomains contact: `1-303-893-0552` or via the make-offer form on their site.
