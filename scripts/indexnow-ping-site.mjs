#!/usr/bin/env node
// Tells search engines that use IndexNow (Bing, Yandex, and others) that our pages changed.
// Run by hand after a deploy: node scripts/indexnow-ping-site.mjs
// It reads every address in marketing/getyouros/sitemap.xml and sends them in one request.
// The key file marketing/getyouros/<key>.txt must be live at the keyLocation before you run it.
// Add --dry-run to print what would be sent without sending anything.

import { readFileSync } from 'node:fs'

const HOST = 'getyouros.com'
const KEY = 'a1c70d96ba9910e36aa9ddca75e3500c'
const KEY_LOCATION = `https://${HOST}/${KEY}.txt`
const ENDPOINT = 'https://api.indexnow.org/indexnow'

const sitemap = readFileSync(new URL('../marketing/getyouros/sitemap.xml', import.meta.url), 'utf8')
const urlList = [...sitemap.matchAll(/<loc>([^<]+)<\/loc>/g)].map((m) => m[1].trim())
const body = { host: HOST, key: KEY, keyLocation: KEY_LOCATION, urlList }

if (process.argv.includes('--dry-run')) {
  console.log(JSON.stringify(body, null, 2))
  process.exit(0)
}

const res = await fetch(ENDPOINT, {
  method: 'POST',
  headers: { 'Content-Type': 'application/json; charset=utf-8' },
  body: JSON.stringify(body),
})
console.log(`IndexNow answered ${res.status} for ${urlList.length} addresses.`)
// 200 or 202 means accepted. 403 means the key file was not found at keyLocation. 422 means an address did not match the host.
if (res.status !== 200 && res.status !== 202) process.exit(1)
