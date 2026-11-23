// Drives the 3D ribbon's renderer in headless Chrome (WebGL through SwiftShader) against a running app.
//   node render.mjs http://127.0.0.1:PORT OUT_DIR [--facings s,se] [--sheets slug1,slug2 --look "Name"]
// Writes OUT_DIR/<facing>/<n>-<look>.png, OUT_DIR/<facing>/contact.png, and renders sheets server-side.
import fs from "node:fs";
import path from "node:path";
import puppeteer from "puppeteer";

const [base, out, ...rest] = process.argv.slice(2);
const opt = (name, fallback) => { const i = rest.indexOf(name); return i >= 0 ? rest[i + 1] : fallback; };
const facings = opt("--facings", "s").split(",");
const sheetSlugs = (opt("--sheets", "") || "").split(",").filter(Boolean);
const lookName = opt("--look", "");

const browser = await puppeteer.launch({
  headless: true,
  args: ["--no-sandbox", "--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"],
});
const page = await browser.newPage();
page.on("console", (m) => { if (m.type() === "error") console.log("page:", m.text()); });
page.on("pageerror", (e) => console.log("page error:", e.message));
await page.setViewport({ width: 1400, height: 1000 });
await page.goto(base + "/", { waitUntil: "networkidle0" });
await page.waitForFunction(() => window.__s3, { timeout: 30000 });

const save = (file, dataUrl) => {
  fs.mkdirSync(path.dirname(file), { recursive: true });
  fs.writeFileSync(file, Buffer.from(dataUrl.split(",")[1], "base64"));
};
for (const facing of facings) {
  const shots = await page.evaluate((f) => window.__s3.compare(f, 0.2), facing);
  let n = 0;
  for (const [name, url] of Object.entries(shots)) {
    if (name === "__contact") save(path.join(out, facing, "contact.png"), url);
    else save(path.join(out, facing, `${++n}-${name.replace(/\W+/g, "-")}.png`), url);
  }
  console.log(`rendered ${n} looks facing ${facing}`);
}
for (const slug of sheetSlugs) {
  const names = await page.evaluate((s, l) => window.__s3.sheets(s, l), slug, lookName);
  console.log(`sheets ${slug}: ${names.length}`);
}
await browser.close();
