// Bundle the external-dependency entry point: the vendor UMD embeds its own old KaTeX.
import { build } from "esbuild";
import { readFile, mkdir, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { fileURLToPath } from "node:url";
import assert from "node:assert/strict";

const root = fileURLToPath(new URL(".", import.meta.url));
const require = createRequire(import.meta.url);
const config = JSON.parse(await readFile(new URL("package.json", import.meta.url)));
const katexPackage = require.resolve("katex/package.json", {
  paths: [require.resolve("mermaid")],
});
const katex = JSON.parse(await readFile(katexPackage));
assert.equal(katex.version, config.overrides.mermaid.katex, "Run npm ci before rebuilding");

const result = await build({
  absWorkingDir: root,
  stdin: {
    contents: `
      import mermaid from "mermaid";
      // Zensical initializes Mermaid; keep its options and set the site's layout.
      const initialize = mermaid.initialize.bind(mermaid);
      mermaid.initialize = (options) => initialize({ ...options, layout: "dagre" });
      // Only Zensical reads the diagram text without the enclosing code tag.
      mermaid.startOnLoad = false;
      globalThis.mermaid = mermaid;
    `,
    resolveDir: root,
    sourcefile: "mermaid-entry.js",
  },
  bundle: true,
  format: "iife",
  platform: "browser",
  target: "es2022",
  minify: true,
  legalComments: "linked",
  metafile: true,
  write: false,
  outfile: "node_modules/.cache/nci-si/mermaid.min.js",
  plugins: [{
    name: "exclude-elk",
    setup(build) {
      // Keep package imports resolvable without leaving a browser-side require.
      build.onResolve({ filter: /^elkjs($|\/)/ }, () => ({
        path: "elkjs",
        namespace: "exclude-elk",
      }));
      build.onLoad({ filter: /.*/, namespace: "exclude-elk" }, () => ({
        contents: `export default class {
          constructor() { throw new Error("ELK layout is not included in this site"); }
        }`,
      }));
    },
  }],
});
const inputs = Object.keys(result.metafile.inputs);
assert(inputs.some((path) => path.endsWith("katex/dist/katex.mjs")), "KaTeX was not bundled");
assert(!inputs.some((path) => path.endsWith("mermaid.min.js")), "Do not use the vendor UMD");
assert(!inputs.some((path) => path.includes("/elkjs/")), "Do not bundle elkjs");
await mkdir(new URL("node_modules/.cache/nci-si/", import.meta.url), { recursive: true });
for (const output of result.outputFiles) await writeFile(output.path, output.contents);
console.log(`Built Mermaid ${config.dependencies.mermaid} with KaTeX ${katex.version}`);
