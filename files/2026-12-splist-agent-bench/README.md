# Copilot Studio VS SharePoint リスト5万件 — 再現用ファイル一式

Qiita 記事「Copilot Studio VS SharePointリスト5万件」の検証を再現するためのスクリプト・指示文・質問セットです。テナント固有の URL・ID・接続情報は含まれていません（実行時に `.env` や `.local/workflow-config.json` から読み込みます）。

## ファイル構成

| パス | 内容 |
|---|---|
| `scripts/generate.mjs` | 5万件の合成データ（基本15列＋複数行テキストの「内容」列 `Details`）をシード固定で生成する Node.js スクリプト |
| `scripts/upload.ps1` | SharePoint リスト作成・インデックス設定・5万件の一括投入用 PnP PowerShell スクリプト |
| `scripts/add-details.ps1` | 既存リストへ複数行テキストの「内容」列（`Details`）と専用ビュー（`AgentViewDetails`）を足して本文を書き込むスクリプト |
| `scripts/build_c_workflow.py` | 構成 C（取得＋集計までワークフロー）のワークフロー定義 JSON を生成する Python スクリプト |
| `scripts/build_cprime_workflow.py` | 構成 C'（抽出のみワークフロー。`--no-cap --details` で上限なし・内容列つき）のワークフロー定義 JSON を生成する Python スクリプト |
| `agents/instructions.md` | A・B・C・C' 全構成で共通に使ったエージェントの指示文 |
| `skills/sp-list-query/SKILL.md` | 構成 B（Get items 直接ツール）に渡した OData 絞り込みスキル |
| `questions.md` | 基本14問（A・B・C）および本文読み取り3問（p1〜p3：A・C'）の質問文と正解 |

## 再現の手順（概要）

1. **データ生成**:
   ```bash
   node scripts/generate.mjs 50000 20261209
   ```
   `data/items.jsonl`（投入・正解計算用）と `data/items.csv`（目視確認用）が生成されます。`Details` 列は別の乱数で生成しているため、前半15列の値と正解は `Details` 列を足す前と一致します（`_` で始まるキーは正解計算用のラベルで、SharePoint には投入しません）。
2. **SharePoint へ投入**:
   対象サイトの地域設定を **UTC** にしたうえで、`.env`（`SITE_URL`, `PNP_CLIENT_ID`, `LIST_NAME`）を用意し `pwsh scripts/upload.ps1 -Execute` を実行します（既定はドライラン）。
3. **ワークフロー定義の生成（C / C'）**:
   `.local/workflow-config.json`（`site`, `listId`, `viewId`, `viewIdDetails`, `connectionName`, `connectionReference`）を用意し、`build_c_workflow.py` / `build_cprime_workflow.py` を実行します。
