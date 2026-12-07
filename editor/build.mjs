// Bundles the ThoughtTrace editor into ../thoughttrace-assets/editor.<hash>.js and points
// ../thoughttrace.html at it. The container has no Node, so the bundle is committed.
//   cd editor && npm ci && npm run build && npm test
import {createHash} from "node:crypto"
import {mkdirSync, readFileSync, readdirSync, rmSync, writeFileSync} from "node:fs"
import {dirname, join} from "node:path"
import {fileURLToPath} from "node:url"
import {build} from "esbuild"

const here = dirname(fileURLToPath(import.meta.url))
const root = join(here, "..")
const outDir = join(root, "thoughttrace-assets")
const page = join(root, "thoughttrace.html")
const TAG = /\/thoughttrace-assets\/editor(?:\.[0-9a-f]{12})?\.js/g

const result = await build({
  entryPoints: [join(here, "src", "thoughttrace.js")],
  bundle: true,
  minify: true,
  format: "iife",
  target: ["es2020"],
  legalComments: "eof",
  write: false,
  logLevel: "warning",
})
const code = result.outputFiles[0].contents
const name = `editor.${createHash("sha256").update(code).digest("hex").slice(0, 12)}.js`

const html = readFileSync(page, "utf8")
if ((html.match(TAG) || []).length !== 1) throw new Error("thoughttrace.html must load exactly one editor script")

mkdirSync(outDir, {recursive: true})
writeFileSync(join(outDir, name), code)
for (const old of readdirSync(outDir)) {
  if (/^editor\.[0-9a-f]{12}\.js$/.test(old) && old !== name) rmSync(join(outDir, old))
}
writeFileSync(page, html.replace(TAG, `/thoughttrace-assets/${name}`))
console.log(`thoughttrace-assets/${name}  ${(code.length / 1024).toFixed(1)} KB`)
