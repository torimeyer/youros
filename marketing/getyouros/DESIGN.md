# getyouros.com Design System (Concept 3: Converging Threads)

Read this file before editing any HTML or CSS in `marketing/getyouros/`.

## Brand Mark and Meaning
- **Logo:** Three parallel rounded threads in pink (`#EC4899`), purple (`#8B5CF6`), and blue (`#3B82F6`) curving smoothly together into one unified path. It represents Claude, Gemini, and Codex working together in one local workspace.
- **Wordmark:** Solid high-contrast `yourOS` text. Do not apply multi-stop rainbow text gradients to the wordmark or headlines.

## Color Tokens (Flat, Intentional Pink / Purple / Blue)
- **Dark mode (default):**
  - Canvas (`--bg`): `#131a2a`
  - Elevated canvas (`--bg-elevated`): `#182134`
  - Surface (`--surface`): `#1b2438`
  - Hover / active surface (`--surface-hover`): `#24304a`
  - Code block surface (`--surface-code`): `#151e30`
  - Chrome / bar surface (`--surface-bar`): `#212c44`
  - Hairline border (`--border`): `rgba(148, 163, 184, 0.30)`
  - Primary text: `#F8FAFC`, secondary: `#CBD5E1`, muted: `#94A3B8`
  - Primary button: flat `#DB2777` (hover `#BE185D`), zero neon glow shadow
  - Semantic accents: pink `#EC4899`, purple `#A78BFA` (Claude), blue `#60A5FA` (Codex / active states), emerald `#34D399` (Gemini / passing checks)
- **Light mode:**
  - Canvas: `#F8FAFC`
  - Surface: `#FFFFFF`
  - Elevated / subtle surface: `#F1F5F9`
  - Hairline border: `rgba(15, 23, 42, 0.14)`
  - Primary text: `#0F172A`, secondary: `#334155`, muted: `#475569`
  - Primary button: flat `#DB2777` (hover `#BE185D`), zero neon glow shadow

## Typography (Self-Hosted Only, Zero External Requests)
- **Headings (`h1`, `h2`):** Self-hosted `Bricolage Grotesque` (`assets/fonts/bricolage-grotesque-*-v1.woff2`) with system sans fallback. Never load fonts from Google Fonts or any external CDN.
- **Body and UI:** Native system sans (`-apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif`).
- **Code and commands:** Native monospace stack.

## Layout and Components
- **Homepage hero (`>= 960px`):** Asymmetric two-column split hero (left-aligned copy and download actions on the left; real desktop workspace screenshot immediately visible above the fold on the right). Terminal quick-start commands sit below the split hero.
- **Subpage headers:** Centered `<h1>` with concise subtitle and clean bottom hairline.
- **Buttons:** Crisp `10px` border radius, `>= 44px` minimum height, solid tactile contrast, zero glow shadows.
- **Sections:** Use alternating editorial layouts, hairline borders, and real screenshots instead of uniform card grids.

## Do Not Add (Anti-Drift Guardrails)
- No ambient radial-gradient haze blobs behind the page (`body::before`).
- No multi-color gradient spans inside headlines.
- No pill status badges with glowing dots above `<h1>`.
- No repetitive all-caps `.section-eyebrow` labels above every heading.
- No 3px rainbow gradient top bars on cards.
- No thin-line SVG icons inside glowing dot-matrix boxes.
- No invented user counts, fake testimonials, or generic SaaS buzzwords ("supercharge", "unlock", "seamless", "private by design", "everything stays connected").
- No em-dashes anywhere in copy or comments.
