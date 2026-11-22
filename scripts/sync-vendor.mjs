// Copy the third-party browser scripts and fonts Postulo serves itself from node_modules
// into the static directory. The result is committed, like the compiled stylesheet and the icons:
// Node is needed to change the set, never to run the application, and the content
// security policy allows scripts and fonts from Postulo's own origin only, so nothing is
// ever loaded from a CDN.

import { copyFileSync, existsSync, mkdirSync, readdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join } from "node:path";

const DESTINATION = "src/postulo/static/js/vendor";

// The licence travels with the code, as `sync-flags.mjs` does for the artwork: MIT asks that
// the notice go wherever the files go, and a notice that stays in node_modules never leaves
// this machine (#279). [source in node_modules, destination from the repository root]. The
// three zxcvbn packages carry one identical text, so one copy stands beside the three files.
// Basecoat is compiled into the stylesheet rather than served as a file, so its notice sits
// beside the stylesheet and the banner in `assets/css/app.css` points at it. htmx is 0BSD,
// which asks for nothing, and the notice is copied all the same, so that no file in the
// tree is somebody else's work with nothing beside it saying so.
const NOTICES = [
  ["@zxcvbn-ts/core/LICENSE.txt", "src/postulo/static/js/vendor/zxcvbn/LICENSE.txt"],
  ["htmx.org/LICENSE", "src/postulo/static/js/vendor/htmx.LICENSE.txt"],
  ["basecoat-css/LICENSE.md", "src/postulo/static/css/basecoat.LICENSE.txt"],
  // Leaflet (BSD-2-Clause) and its clustering plugin (MIT) draw the companies' map (#898).
  ["leaflet/LICENSE", "src/postulo/static/js/vendor/leaflet/LICENSE.txt"],
  ["leaflet.markercluster/MIT-LICENCE.txt", "src/postulo/static/js/vendor/leaflet.markercluster/LICENSE.txt"],
  // pdf.js (Apache-2.0) draws a PDF in the document viewer (#942). Its fonts, character maps
  // and decoders carry notices of their own, copied beside them by DIRECTORIES below.
  ["pdfjs-dist/LICENSE", "src/postulo/static/js/vendor/pdfjs/LICENSE.txt"],
  // Geist and Geist Mono (SIL OFL 1.1), the interface's typefaces since the redesign (#1194).
  // The OFL asks that the licence travel with the fonts, so it sits beside them.
  ["@fontsource-variable/geist/LICENSE", "src/postulo/static/fonts/geist/LICENSE.txt"],
];

// [source in node_modules, name under DESTINATION]
//
// Basecoat's component scripts (`basecoat-css/dist/js/*`) are not in this list on purpose
// (#262). Its dropdown menu wants a <button> trigger and hides the panel until the script
// runs, so a menu it drives has no path with scripts off; Postulo puts Basecoat's markup and
// stylesheet on a <details> the browser opens itself, and app.js adds the arrow keys. Its
// accordion is a <details> already and needs no script; its tabs would need the no-script
// shape settled first. Vendor one here the day a component genuinely needs it.
const FILES = [
  // htmx drives the partial updates. It arrived in the first commit with no record of
  // where from, and only the version string inside the bundle said which it was (#279);
  // pinned in package.json now, so a bump is a diff worth reading.
  ["htmx.org/dist/htmx.min.js", "htmx.min.js"],
  // zxcvbn estimates password strength in the browser, so a password never leaves it
  // before the person submits the form. Core plus the dictionaries it scores against.
  ["@zxcvbn-ts/core/dist/zxcvbn-ts.js", "zxcvbn/core.js"],
  ["@zxcvbn-ts/language-common/dist/zxcvbn-ts.js", "zxcvbn/language-common.js"],
  ["@zxcvbn-ts/language-en/dist/zxcvbn-ts.js", "zxcvbn/language-en.js"],
  // Leaflet draws the companies' map, and its clustering plugin groups the companies at one
  // place into one marker until the map is close enough to tell them apart (#898, #703).
  // Loaded by the map page alone. The stylesheets come too: they are what positions the
  // tiles, and the policy allows stylesheets from Postulo's own origin only.
  ["leaflet/dist/leaflet.js", "leaflet/leaflet.js"],
  ["leaflet/dist/leaflet.css", "leaflet/leaflet.css"],
  ["leaflet.markercluster/dist/leaflet.markercluster.js", "leaflet.markercluster/leaflet.markercluster.js"],
  ["leaflet.markercluster/dist/MarkerCluster.css", "leaflet.markercluster/MarkerCluster.css"],
  ["leaflet.markercluster/dist/MarkerCluster.Default.css", "leaflet.markercluster/MarkerCluster.Default.css"],
  // pdf.js draws a PDF in the document viewer (#942): the library and its worker, both loaded
  // as modules from Postulo's own origin by a page that shows a document, and by no other.
  // Not `pdf_viewer.mjs`: the viewer's controls are Postulo's own, drawn by the page script,
  // and what the library is asked for is the document, a canvas and a text layer.
  ["pdfjs-dist/build/pdf.min.mjs", "pdfjs/pdf.min.mjs"],
  ["pdfjs-dist/build/pdf.worker.min.mjs", "pdfjs/pdf.worker.min.mjs"],
];

// Whole folders of pdf.js's data, copied byte for byte: [source folder, destination folder,
// which names to leave out]. The character maps and the standard fonts are what a PDF that
// carries none of its own needs. The WebAssembly files are left out: the viewer runs with
// `useWasm: false`, so the policy needs no `'wasm-unsafe-eval'`, and only the JavaScript
// stand-ins for the decoders are copied, with the notice of each.
const DIRECTORIES = [
  ["pdfjs-dist/cmaps", "pdfjs/cmaps", () => false],
  ["pdfjs-dist/standard_fonts", "pdfjs/standard_fonts", () => false],
  ["pdfjs-dist/wasm", "pdfjs/wasm", (name) => name.endsWith(".wasm") || name.startsWith("quickjs") || name.includes("QCMS")],
];

// Images a vendored stylesheet points at, copied byte for byte. The manifest storage refuses a
// stylesheet whose url() names a file that is not there, so Leaflet's images travel with it.
const BINARIES = [
  "layers.png",
  "layers-2x.png",
  "marker-icon.png",
  "marker-icon-2x.png",
  "marker-shadow.png",
].map((name) => [`leaflet/dist/images/${name}`, `leaflet/images/${name}`]);

// The interface's typefaces (#1194): Geist for the text and Geist Mono for figures, dates and
// times, self-hosted so the policy's `font-src 'self'` is all they need and no page asks
// another server for a font. Fontsource's packaging of Vercel's variable files, cut by script
// with a `unicode-range` each (declared in app.css), upright only. [source in node_modules,
// destination].
const FONTS = [
  ["@fontsource-variable/geist/files/geist-cyrillic-ext-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-cyrillic-ext-wght-normal.woff2"],
  ["@fontsource-variable/geist/files/geist-cyrillic-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-cyrillic-wght-normal.woff2"],
  ["@fontsource-variable/geist/files/geist-vietnamese-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-vietnamese-wght-normal.woff2"],
  ["@fontsource-variable/geist/files/geist-latin-ext-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-latin-ext-wght-normal.woff2"],
  ["@fontsource-variable/geist/files/geist-latin-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-latin-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-cyrillic-ext-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-cyrillic-ext-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-cyrillic-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-cyrillic-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-symbols2-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-symbols2-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-vietnamese-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-vietnamese-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-latin-ext-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-latin-ext-wght-normal.woff2"],
  ["@fontsource-variable/geist-mono/files/geist-mono-latin-wght-normal.woff2", "src/postulo/static/fonts/geist/geist-mono-latin-wght-normal.woff2"],
];

let failed = false;
for (const [source, name] of FILES) {
  const from = join("node_modules", source);
  if (!existsSync(from)) {
    console.error(`${from} is missing; run "npm ci" first.`);
    failed = true;
    continue;
  }
  const to = join(DESTINATION, name);
  mkdirSync(dirname(to), { recursive: true });
  // The bundles end with a pointer to a source map that is not shipped. Django's
  // manifest storage follows such references at collectstatic time and refuses a
  // file that points at nothing, so the pointer goes; the code is unchanged.
  const text = readFileSync(from, "utf8").replace(/^\/\/# sourceMappingURL=.*\n?$/m, "");
  writeFileSync(to, text);
  console.log(`${name} <- ${source}`);
}
for (const [source, name] of BINARIES) {
  const from = join("node_modules", source);
  if (!existsSync(from)) {
    console.error(`${from} is missing; run "npm ci" first.`);
    failed = true;
    continue;
  }
  const to = join(DESTINATION, name);
  mkdirSync(dirname(to), { recursive: true });
  copyFileSync(from, to);
  console.log(`${name} <- ${source}`);
}
for (const [source, to] of FONTS) {
  const from = join("node_modules", source);
  if (!existsSync(from)) {
    console.error(`${from} is missing; run "npm ci" first.`);
    failed = true;
    continue;
  }
  mkdirSync(dirname(to), { recursive: true });
  copyFileSync(from, to);
  console.log(`${to} <- ${source}`);
}
for (const [source, name, leaveOut] of DIRECTORIES) {
  const from = join("node_modules", source);
  if (!existsSync(from)) {
    console.error(`${from} is missing; run "npm ci" first.`);
    failed = true;
    continue;
  }
  const to = join(DESTINATION, name);
  mkdirSync(to, { recursive: true });
  for (const file of readdirSync(from).sort()) {
    if (!leaveOut(file)) copyFileSync(join(from, file), join(to, file));
  }
  console.log(`${name}/ <- ${source}/`);
}
for (const [source, to] of NOTICES) {
  const from = join("node_modules", source);
  if (!existsSync(from)) {
    console.error(`${from} is missing; run "npm ci" first.`);
    failed = true;
    continue;
  }
  mkdirSync(dirname(to), { recursive: true });
  // Verbatim but for the end of the file: a notice that does not end in a newline would be
  // rewritten by the end-of-file hook on every commit, and then differ from what this copies.
  writeFileSync(to, readFileSync(from, "utf8").replace(/\s*$/, "\n"));
  console.log(`${to} <- ${source}`);
}
process.exit(failed ? 1 : 0);
