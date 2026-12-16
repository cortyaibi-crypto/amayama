// index.html 内JSの挙動テスト (Node標準のみ・実サイトアクセスなし)
// 実行: node tests/index_js.test.mjs
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";
import assert from "node:assert";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const html = readFileSync(join(root, "index.html"), "utf8");
const scripts = [...html.matchAll(/<script>([\s\S]*?)<\/script>/g)].map(m => m[1]);
assert.equal(scripts.length, 2, "script blocks");

// --- 最小DOMスタブ ---
function makeEl() {
  return {
    value: "", checked: false, textContent: "", innerHTML: "",
    style: {}, dataset: {}, children: [],
    classList: { add() {}, remove() {} },
    addEventListener() {}, appendChild(c) { this.children.push(c); return c; },
    remove() {}, click() {}, select() {}, scrollIntoView() {},
    setAttribute() {}, querySelectorAll() { return []; },
  };
}
const elements = new Map();
const store = new Map([
  ["ayama.theme", "dark"],
  ["ayama.simple.v1", JSON.stringify({
    checks: { shots: true, folder: true, drive: false, keep: true },
    preset: { model: "TOYOTA Mark2 JZX90", grade: "JZX90-ATPQF", url: "", drive: "" },
  })],
  ["ayama.studio.v1", JSON.stringify({
    config: { gradeUrl: "https://www.amayama.com/en/genuine-catalogs/epc/toyota-japan/mark2/jzx90/12345", price: 100 },
    grades: [{ model: "TOYOTA Mark2 JZX90", grade: "JZX90-ATPQF",
               folder: "JZX90-ATPQF", status: "done", shots: 165,
               completedAt: "2026-12-10", driveUrl: "https://drive.google.com/x" }],
    checks: { sheet: true, exact: true },
  })],
]);
globalThis.document = {
  getElementById(id) {
    if (!elements.has(id)) elements.set(id, makeEl());
    return elements.get(id);
  },
  createElement() { return makeEl(); },
  createTextNode(t) { return { textContent: t }; },
  querySelectorAll() { return []; },
  body: makeEl(),
  documentElement: { dataset: {} },
};
globalThis.localStorage = {
  getItem: k => (store.has(k) ? store.get(k) : null),
  setItem: (k, v) => store.set(k, String(v)),
  removeItem: k => store.delete(k),
};
globalThis.location = {
  protocol: "https:", hash: "",
  href: "https://cortyaibi-crypto.github.io/amayama/",
};
globalThis.matchMedia = () => ({ matches: false });
Object.defineProperty(globalThis, "navigator", {
  value: { platform: "Win32", userAgent: "test" }, configurable: true });
globalThis.DOMParser = class {
  parseFromString(text) {
    const anchors = [...text.matchAll(/<a\s+[^>]*href="([^"]*)"[^>]*>([\s\S]*?)<\/a>/g)]
      .map(m => ({
        getAttribute: () => m[1],
        textContent: m[2].replace(/<[^>]+>/g, ""),
      }));
    return { querySelectorAll: () => anchors };
  }
};

// 入力欄の初期値 (launcherConfig が読む)
for (const id of ["inInterval", "inWorkers", "calcUnit", "calcGrades",
                  "calcExpected", "calcShots"]) {
  document.getElementById(id).value = id === "calcUnit" ? "100" : "1";
}
document.getElementById("inInterval").value = "1.5";

const testCode = `
;(function runTests() {
  const assert = globalThis.__assert;

  // 旧localStorage移行
  assert.equal(state.theme, "dark");
  assert.equal(jobs.length, 1, "studio grades migrated");
  assert.equal(jobs[0].status, "撮影完了");
  assert.equal(jobs[0].count, "165");
  assert.equal(state.delivery[0], true, "simple checks migrated");
  assert.equal(state.checklist[0], true, "studio checks migrated");

  // フォルダ名はグレード名のみ (現行互換)
  assert.equal(folderName({model: "AE86", grade: "GT"}), "GT");
  assert.equal(folderName({model: "AE86", grade: "GT",
    folder: "https://drive.google.com/x"}), "GT");

  // URL検証
  assert.equal(validateAmayamaUrl(
    "https://www.amayama.com/en/genuine-catalogs/epc/x").ok, true);
  assert.equal(validateAmayamaUrl("https://example.com/").ok, false);

  // スプレッドシート貼り付け (担当/型式/…/グレード/F列Drive/完了)
  const sheet = parseQueueText(
    "田中\\tTOYOTA Corolla AE86\\tx\\ty\\tAE86-GTAPQ\\t" +
    "https://drive.google.com/drive/folders/xyz\\t");
  assert.equal(sheet.length, 1);
  assert.equal(sheet[0].grade, "AE86-GTAPQ");
  assert.ok(sheet[0].drive_url.includes("drive.google"));

  // EPCセクション抽出 (厳密形式)
  const base = "https://www.amayama.com/en/genuine-catalogs/epc/" +
    "toyota-japan/corolla/ae86/12345";
  const secs = extractSections(
    '<a href="' + base + '/engine/1101">ENGINE</a>' +
    '<a href="' + base + '/engine/1101">dup</a>' +
    '<a href="' + base + '/fuel/1201">FUEL</a>' +
    '<a href="' + base + '/engine">group only</a>', base);
  assert.equal(secs.length, 2);
  assert.equal(secs[0].filename, "001_engine-1101.png");
  assert.equal(secs[1].filename, "002_fuel-1201.png");

  // 穏やかモード: 既定ON (旧保存データでも) で設定JSONに渡る
  assert.equal(document.getElementById("inGentle").checked, true,
    "gentle default ON");
  const gentleCfg = launcherConfig();
  assert.equal(gentleCfg.gentle, true, "config gentle=true");
  assert.equal(gentleCfg.persistent, true, "config persistent=true");
  assert.equal(gentleCfg.captcha_attempts, 2, "config captcha_attempts=2");
  document.getElementById("inGentle").checked = false;
  assert.equal(launcherConfig().gentle, false, "config gentle=false when OFF");
  renderGentleNote();
  assert.ok(document.getElementById("gentleNote").textContent.includes("OFF"),
    "gentle OFF warning shown");
  document.getElementById("inGentle").checked = true;
  renderGentleNote();
  assert.ok(document.getElementById("gentleNote").textContent.includes("最低5秒"),
    "gentle ON note shown");

  // ランチャー: 最新取得 + 埋め込みフォールバック + 設定base64
  const cfg = launcherConfig({grade: '危険" & del'});
  const bat = makeBat(cfg);
  assert.ok(bat.includes("amayama_auto_latest.py"), "bat downloads latest");
  assert.ok(bat.includes("certutil -decode"), "bat embedded fallback");
  assert.ok(!bat.includes("危険"), "bat has no raw config");
  assert.ok(bat.includes("--config-b64"));
  const cmd = makeCommand(cfg);
  assert.ok(cmd.startsWith("#!/bin/bash"));
  assert.ok(cmd.includes("GOT_LATEST"));
  assert.ok(!cmd.includes("危険"));

  console.log("index_js tests: all passed");
})();
`;
globalThis.__assert = assert;
// eslint-disable-next-line no-eval
eval(scripts.join("\n") + testCode);
