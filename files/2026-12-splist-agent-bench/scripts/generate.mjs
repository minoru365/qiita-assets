// ヘルプデスク問い合わせ台帳の合成データを生成する（シード固定で再現可能）。
// 使い方: node scripts/generate.mjs [件数=50000] [シード=20261209]
// 出力: data/items.jsonl（投入用・正解計算用の正本）, data/items.csv（目視確認用）
import { writeFileSync, mkdirSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

const root = join(dirname(fileURLToPath(import.meta.url)), "..");
const N = Number(process.argv[2] ?? 50000);
const SEED = Number(process.argv[3] ?? 20261209);

// mulberry32: 小さく速い決定的PRNG
function rng(seed) {
  let a = seed >>> 0;
  return () => {
    a = (a + 0x6d2b79f5) >>> 0;
    let t = a;
    t = Math.imul(t ^ (t >>> 15), t | 1);
    t ^= t + Math.imul(t ^ (t >>> 7), t | 61);
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
const r = rng(SEED);
const pick = (arr) => arr[Math.floor(r() * arr.length)];
// 重み付き選択: [[値, 重み], ...]
const wpick = (pairs) => {
  const total = pairs.reduce((s, [, w]) => s + w, 0);
  let x = r() * total;
  for (const [v, w] of pairs) if ((x -= w) < 0) return v;
  return pairs[pairs.length - 1][0];
};

// 似た件名が大量に出るよう、機器×症状の組み合わせで作る（意味検索の紛らわしさを意図的に入れる）
const CATEGORIES = {
  PC: {
    w: 30,
    devices: ["ノートPC", "デスクトップPC", "モニター", "キーボード", "マウス", "ドッキングステーション"],
    symptoms: ["が起動しない", "の起動が遅い", "が突然再起動する", "の画面が映らない", "の画面がちらつく", "が反応しない", "から異音がする", "が熱くなる"],
  },
  ネットワーク: {
    w: 18,
    devices: ["社内Wi-Fi", "有線LAN", "VPN", "ゲストWi-Fi", "共有フォルダ"],
    symptoms: ["に接続できない", "が頻繁に切れる", "の通信が遅い", "にアクセスできない", "の認証に失敗する"],
  },
  アカウント: {
    w: 16,
    devices: ["Microsoft 365", "社内ポータル", "経費精算システム", "勤怠システム", "Teams"],
    symptoms: ["にサインインできない", "のパスワードを再設定したい", "のアカウントがロックされた", "の権限を追加したい", "の多要素認証を再登録したい"],
  },
  印刷: {
    w: 12,
    devices: ["複合機", "プリンター", "ラベルプリンター"],
    symptoms: ["で印刷できない", "で紙詰まりが起きる", "の印刷がかすれる", "がスキャンできない", "のトナーを交換したい"],
  },
  電話: {
    w: 8,
    devices: ["固定電話", "社用携帯", "Teams電話", "内線"],
    symptoms: ["がつながらない", "の音声が途切れる", "を紛失した", "の転送設定を変えたい"],
  },
  ソフトウェア: {
    w: 12,
    devices: ["Excel", "Outlook", "Teams", "Adobe Acrobat", "会計ソフト", "ブラウザ"],
    symptoms: ["が強制終了する", "が起動しない", "の動作が重い", "をインストールしたい", "のライセンスが切れた", "で添付ファイルが開けない"],
  },
  施設: {
    w: 4,
    devices: ["会議室の大型ディスプレイ", "会議室のカメラ", "入館カード", "ロッカー"],
    symptoms: ["が使えない", "の調子が悪い", "を再発行したい", "の予約ができない"],
  },
};
const STATUSES = [["新規", 6], ["対応中", 10], ["保留", 4], ["解決済み", 30], ["クローズ", 50]];
const PRIORITIES = [["高", 12], ["中", 55], ["低", 33]];
const LOCATIONS = [["東京本社", 45], ["大阪支社", 22], ["名古屋営業所", 12], ["福岡営業所", 11], ["札幌営業所", 10]];
const DEPARTMENTS = ["営業部", "経理部", "人事部", "総務部", "情報システム部", "開発部", "企画部", "法務部", "購買部", "品質保証部", "カスタマーサポート部", "製造部"];
const CHANNELS = [["ポータル", 50], ["メール", 25], ["電話", 15], ["Teams", 10]];
const ASSIGNEES = Array.from({ length: 24 }, (_, i) => `HD${String(i + 1).padStart(3, "0")}`);
// 基準期間: 2024-01-01 〜 2026-11-30
const START = Date.UTC(2024, 0, 1);
const END = Date.UTC(2026, 10, 30);
const DAY = 86400000;
const fmt = (t) => new Date(t).toISOString().slice(0, 10);

const items = [];
for (let i = 1; i <= N; i++) {
  const category = wpick(Object.entries(CATEGORIES).map(([k, v]) => [k, v.w]));
  const def = CATEGORIES[category];
  const device = pick(def.devices);
  const symptom = pick(def.symptoms);
  const reported = START + Math.floor(r() * ((END - START) / DAY + 1)) * DAY;
  const status = wpick(STATUSES);
  const priority = wpick(PRIORITIES);
  const done = status === "解決済み" || status === "クローズ";
  // 解決時間（時間）: 優先度が高いほど短い傾向
  const base = priority === "高" ? 6 : priority === "中" ? 24 : 72;
  const resolutionHours = done ? Math.max(1, Math.round(base * (0.2 + r() * 1.8))) : null;
  const resolved = done ? Math.min(END, reported + Math.ceil(resolutionHours / 24) * DAY) : null;
  const assetPrefix = category === "PC" ? "PC" : category === "印刷" ? "PR" : category === "電話" ? "TL" : null;
  items.push({
    TicketNo: `INC-${String(i).padStart(6, "0")}`,
    Title: `${device}${symptom}`,
    Category: category,
    Device: device,
    Status: status,
    Priority: priority,
    Location: wpick(LOCATIONS),
    Department: pick(DEPARTMENTS),
    Channel: wpick(CHANNELS),
    Assignee: pick(ASSIGNEES),
    RequesterId: `E${String(10000 + Math.floor(r() * 9000)).padStart(5, "0")}`,
    AssetTag: assetPrefix ? `${assetPrefix}-${String(Math.floor(r() * 100000)).padStart(5, "0")}` : "",
    ReportedDate: fmt(reported),
    ResolvedDate: resolved ? fmt(resolved) : "",
    ResolutionHours: resolutionHours,
  });
}

// 完全一致検索の題材（干し草の中の針）: 1件だけ存在する値を埋め込む。正解は正解計算スクリプトがデータから求める。
const needle = items[Math.floor(N * 0.731)];
needle.AssetTag = "PC-99001";
needle.Category = "PC";
needle.Device = "ノートPC";
needle.Title = "ノートPCのバッテリーが膨張している";

// 内容（Details、複数行テキスト。インデックスできない列）。件名に無い事実を書く。
// 既存列の値を変えないよう、別の乱数で作る。同じ事実を複数の言い回しで書き、文字列の一致だけでは数えきれないようにする。
// 正解計算用のラベルは "_" で始まるキーに残す（SharePoint には上げない）。
const rd = rng((SEED ^ 0x5eed1234) >>> 0);
const dpick = (arr) => arr[Math.floor(rd() * arr.length)];
const dwpick = (pairs) => {
  const total = pairs.reduce((s, [, w]) => s + w, 0);
  let x = rd() * total;
  for (const [v, w] of pairs) if ((x -= w) < 0) return v;
  return pairs[pairs.length - 1][0];
};
const TRIGGERS = {
  update: ["Windows の更新後から起きている。", "昨日アップデートが入ってから調子がおかしい。", "更新プログラムを当てたあとに発生した。", "パッチ適用後から症状が出ている。"],
  remote: ["在宅勤務中に発生。", "自宅から作業しているときに起きた。", "テレワーク中に気づいた。"],
  move: ["席を移動してから起きるようになった。", "フロアの引っ越し後から発生。", "レイアウト変更で席が変わってから起きている。"],
  meeting: ["会議の直前に発生して困った。", "打ち合わせが始まる前に起きた。", "Web 会議に入ろうとしたときに発生。"],
  none: ["きっかけは特に思い当たらない。", "いつから起きたかは分からない。", ""],
};
const FREQ = ["毎回起きる。", "ときどき起きる。", "今日初めて起きた。", "週に何度か起きる。"];
const MULTI = ["同じ部署の数人も同じ症状。", "隣の席の人も同じ状態らしい。", "チームの全員で起きている。", "ほかのメンバーからも同じ声が出ている。"];
const URGENT = ["急ぎで対応してほしい。", "今日中に直してほしい。", "至急お願いします。", "明日の締めに間に合わせたい。"];
const ERROR_FORMS = [(c) => `画面に「${c}」と表示される。`, (c) => `エラーコード ${c} が出る。`, (c) => `${c} というエラーが表示された。`];
const ERROR_CODES = {
  PC: ["0xC000000F", "0x0000007B", "0x80070005"],
  ネットワーク: ["0x800704CF", "エラー 809", "エラー 691"],
  アカウント: ["AADSTS50126", "AADSTS50076", "AADSTS53003"],
  印刷: ["E-02", "E-13", "SC-391"],
  電話: ["エラー 503", "エラー 486"],
  ソフトウェア: ["0xC0000142", "0x80070005", "APPCRASH"],
  施設: [],
};
const TRIED = ["再起動したが直らない。", "再起動すると一時的に直る。", "ケーブルを差し直したが変わらない。", "別の端末では問題ない。"];
// 仕込んだ出来事: 2026-11-16〜30 の大阪支社のネットワークは、多くが「更新後から」で 0x800704CF が出る
const isIncident = (x) => x.Location === "大阪支社" && x.Category === "ネットワーク" && x.ReportedDate >= "2026-11-16" && x.ReportedDate <= "2026-11-30";
for (const x of items) {
  const incident = isIncident(x) && rd() < 0.85;
  const trigger = incident ? "update" : dwpick([["none", 55], ["update", 10], ["remote", 12], ["move", 5], ["meeting", 8]]);
  const codes = ERROR_CODES[x.Category] ?? [];
  const error = incident ? "0x800704CF" : codes.length && rd() < 0.3 ? dpick(codes) : "";
  const multi = rd() < 0.06;
  const urgent = rd() < 0.15;
  const tried = rd() < 0.3 ? dpick(TRIED) : "";
  const opener = dpick(["お疲れさまです。", `${x.Department}です。`, `${x.Department}の者です。`, ""]);
  const restate = dpick([`${x.Title}件で連絡しました。`, `${x.Device}の件です。${x.Title}。`, `${x.Title}ので見てほしい。`]);
  const closing = dpick(["よろしくお願いします。", "お手数ですが確認をお願いします。", ""]);
  const lines = [
    opener + restate,
    [dpick(TRIGGERS[trigger]), dpick(FREQ)].filter(Boolean).join(""),
    [error ? dpick(ERROR_FORMS)(error) : "", tried].filter(Boolean).join(""),
    [multi ? dpick(MULTI) : "", urgent ? dpick(URGENT) : "", closing].filter(Boolean).join(""),
  ].filter(Boolean);
  x.Details = lines.join("\n");
  Object.assign(x, { _trigger: trigger, _error: error, _multi: multi, _urgent: urgent, _incident: incident });
}

mkdirSync(join(root, "data"), { recursive: true });
writeFileSync(join(root, "data", "items.jsonl"), items.map((x) => JSON.stringify(x)).join("\n") + "\n", "utf8");
const cols = Object.keys(items[0]);
const esc = (v) => (v == null ? "" : /[",\n]/.test(String(v)) ? `"${String(v).replace(/"/g, '""')}"` : String(v));
// CSVはExcelで開けるようBOM付き（投入には使わない）
writeFileSync(join(root, "data", "items.csv"), "﻿" + [cols.join(","), ...items.map((x) => cols.map((c) => esc(x[c])).join(","))].join("\n") + "\n", "utf8");
console.log(`generated ${items.length} items (seed=${SEED})`);
