# getyouros.com site

Static marketing site for `getyouros.com`, designed to (a) rank for "youros" on search engines, (b) give visitors a fast install path and clear product and privacy documentation, and (c) provide analytics to measure whether `youros.com` traffic leak to HugeDomains is a real problem.

## Site structure

- `index.html` (`/`): main landing page with the Converging Threads mark, split desktop hero, interactive mobile iPhone preview, and Pine & Peak workflow walkthrough.
- `DESIGN.md`: authoritative visual rules, pink/purple/blue color tokens, self-hosted typography, and anti-drift guardrails. Read before editing any page.
- `install.html` (`/install`): platform-specific installation instructions for macOS and Linux.
- `privacy.html` (`/privacy`): local-first architecture and privacy commitments.
- `about.html`, `youros-vs-claude-code.html`, and three guide pages: answer the questions people type into search engines and AI assistants.
- `llms.txt`: plain fact sheet for AI assistants. Keep it in step with the pages.
- `<32 characters>.txt`: public key file for IndexNow. After publishing, run `node scripts/indexnow-ping-site.mjs` to tell Bing and others what changed.
- `404.html`: branded dark sunset not-found page with links back to `/` and `/install`.
- `styles.css`: shared dark sunset stylesheet for all pages.
- `site.js`: shared client behavior (mobile navigation toggle, accessible tab switching, copy-to-clipboard buttons).
- `_headers`: Cloudflare Pages security headers (`X-Content-Type-Options`, `Referrer-Policy`, `X-Frame-Options`, `Permissions-Policy`, `Content-Security-Policy`) plus long-lived cache headers for `/assets/*` and `/favicon.svg`.
- `_redirects`: Cloudflare Pages redirects, including `/install.sh` to the hosted installer script.
- `assets/`: social preview image (`share-card.png`), real app screenshots taken from a sample profile (`app/`), and the tour video (`demo/`). These are cached for a year, so give a changed file a new name.
- `favicon.svg`: sunset disc icon.
- `robots.txt`: allows all crawlers and points to `https://getyouros.com/sitemap.xml`.
- `sitemap.xml`: every public page.

## Deploy to Cloudflare Pages

Today the site is published by hand with Option 2. Saving to GitHub does **not** update the live site. Run `node scripts/check-marketing-site.mjs` first. Publish from a copy of this folder without `README.md`, so these notes are not served to visitors.

Keep every page as a flat file (`install.html`, not `install/index.html`). Cloudflare redirects folder pages to an address ending in a slash, which contradicts the address we give search engines.

### Option 1: Git integration (recommended for automatic deploys)

1. In the Cloudflare dashboard: **Workers & Pages -> Create -> Pages -> Connect to Git**
2. Repository: `torimeyer/youros`
3. Production branch: `main`
4. Build command: leave empty (static HTML/CSS/JS)
5. Build output directory: `marketing/getyouros`
6. Save and deploy
7. **Custom domains -> Set up a custom domain**:
   - Add `getyouros.com` (Cloudflare auto-issues the TLS certificate)
   - Also add `www.getyouros.com` and configure a 301 redirect to `https://getyouros.com`

### Option 2: Wrangler CLI deploy

```bash
# Install wrangler if not present
npm install -g wrangler

# From this directory:
cd marketing/getyouros
wrangler pages deploy . --project-name=getyouros
```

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
