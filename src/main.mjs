import fs from "node:fs";
import path from "node:path";
import { settle } from "./settlement.mjs";
import { renderHtml } from "./renderHtml.mjs";

const feedPath = process.argv[2];
const outDir = process.argv[3];

if (!feedPath || !outDir) {
  console.error("Usage: node src/main.mjs <feed.json> <outdir>");
  process.exit(1);
}

const raw = fs.readFileSync(feedPath, "utf8");
const feed = JSON.parse(raw);

const result = settle(feed);
const html = renderHtml(feed, result);

fs.writeFileSync(
  path.join(outDir, "result.json"),
  JSON.stringify(result, null, 2) + "\n",
  "utf8",
);
fs.writeFileSync(path.join(outDir, "index.html"), html, "utf8");
