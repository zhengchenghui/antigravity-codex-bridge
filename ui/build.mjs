import esbuild from "esbuild";
import fs from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const __dirname = path.dirname(fileURLToPath(import.meta.url));
const outDir = path.resolve(__dirname, "../src/ag_codex_bridge/ui_dist");
fs.mkdirSync(outDir, { recursive: true });

const result = await esbuild.build({
  entryPoints: [path.join(__dirname, "src/app.ts")],
  bundle: true,
  write: false,
  format: "iife",
  platform: "browser",
  target: ["es2022"],
  minify: true,
  charset: "utf8",
});

const jsCode = result.outputFiles[0].text;
const cssCode = fs.readFileSync(path.join(__dirname, "src/styles.css"), "utf-8");
const template = fs.readFileSync(path.join(__dirname, "template.html"), "utf-8");

const finalHtml = template
  .replace("/* __INLINE_CSS__ */", () => cssCode)
  .replace("/* __INLINE_JS__ */", () => jsCode);

if (finalHtml.toLowerCase().includes("<" + "select")) {
  throw new Error("Build invariant violated: output contains forbidden native select tag substring.");
}

const outFile = path.join(outDir, "app.html");
fs.writeFileSync(outFile, finalHtml, "utf-8");
const sizeKb = (Buffer.byteLength(finalHtml, "utf-8") / 1024).toFixed(1);
console.log(`Built ${outFile} (${sizeKb} KiB)`);
