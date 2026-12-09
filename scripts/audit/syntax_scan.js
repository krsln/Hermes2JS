// Parses every printed (non-raw) .js file of a folder with V8 (as `node --check` does) in one process.
const fs = require("fs"), vm = require("vm"), path = require("path");
const dir = process.argv[2];
let total = 0, goto = 0, ok = 0; const fails = {};
for (const f of fs.readdirSync(dir)) {
  if (!f.endsWith(".js") || f.endsWith(".raw.js")) continue;
  total++;
  const src = fs.readFileSync(path.join(dir, f), "utf8");
  if (/\bgoto /.test(src)) { goto++; continue; }
  try { new vm.Script("(function(){\n" + src + "\n})", { filename: f }); ok++; }
  catch (e) { const k = String(e.message).replace(/'[^']*'/g, "'_'").slice(0, 90); (fails[k] = fails[k] || []).push(f); }
}
console.log(JSON.stringify({ dir, total, goto, ok, failed: Object.values(fails).reduce((a, b) => a + b.length, 0) }));
for (const [k, v] of Object.entries(fails).sort((a, b) => b[1].length - a[1].length)) console.log(v.length, k, v.slice(0, 3).join(" "));
