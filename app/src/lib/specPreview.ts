/**
 * One-line preview for a collapsed spec card: the first line the author
 * actually wrote. Headings, checklist rows, and the hints that ship with the
 * blank spec template (HTML comments and "*(Reserved for ...)*" notes) are
 * skipped so an unfilled section never shows up as the summary.
 */
export function specPreviewLine(body: string): string {
  const withoutComments = body.replace(/<!--[\s\S]*?(-->|$)/g, "");
  for (const raw of withoutComments.split("\n")) {
    const line = raw.trim();
    if (!line || line.startsWith("#") || line.startsWith("- [")) continue;
    if (/^\*\(.*\)\*$/.test(line)) continue;
    return line;
  }
  return "";
}
