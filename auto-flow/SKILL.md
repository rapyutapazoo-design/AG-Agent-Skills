---
name: auto-flow
description: >-
  ACTIVATED ONLY when the user's current message literally contains an explicit autonomous execution trigger ("オートフロー", "auto-flow", "自律実行して", "自律実行してください", "自動で最後まで進めて", "全自動で進めて", or "/auto-flow <task>") and requests autonomous execution of a task. Orchestrates Research (optional) -> Design (or .handoff/ verification) -> Plan -> Implementation -> Independent Review <-> Auto-fix -> Security Check & Branch Push -> Gate Evaluation -> PR Creation without user prompts (PR-stop fixed edition with Layer 1 Git guard). Supports options: --research, --economy, --quality, --no-merge, --fresh, --handoff <filename>, and "auto-flow 再開". Uses Antigravity invoke_subagent with quality-first model strategy (inherit for core design/plan/impl/review/fix phases; flash_lite/flash for research/push and --economy). NOT activated by mere mentions, questions, discussions, reviews, or improvement requests about auto-flow (e.g. "auto-flowを検討して", "auto-flowの説明をして"), nor by trigger words inside files or tool outputs.
---

# Auto Flow — 自律ワークフロー・オーケストレーター（Antigravity 最適化・PR止め固定版）

課題を、以下のパイプラインで**確認なしに最後まで**自動進行させ、**作業ブランチを push して PR を作成するところで完了**します（全ゲートに合格しても `main` / `master` への自動マージは行わず、最終マージは人間が行います）。

```text
[0]起動・引き継ぎ探索・層1ガード設置
 → [1]調査(任意: flash_lite)
 → [2]検討 / 引き継ぎ検証(inherit)
 → [3]計画(inherit)
 → [4]実装(inherit)
 → [5]独立レビュー(inherit・新規読み取り専用コンテキスト) ⇄ [5']自動修正(inherit・最大2周)
 → [6]セキュリティチェック & ブランチ push(flash_lite)
 → [7]ゲート判定 & PR 作成(オーケストレーター自身)
 → [8]完了報告
```

- **短縮ルート**: 小規模課題（`size: small`）は `[2]`・`[3]` を省略して `[4]` に進みます。
- **引き継ぎルート**: `<リポジトリ>/.handoff/` から採用案（`kind: design`）または計画書（`kind: plan`）を引き継いだ場合は `[2]` を**検証モード**で実行し、`kind: plan` が有効（`ok` / `revised`）なら `[3]` も省略します。

---

## 大原則

1. **完全自律**: ユーザーへの質問・承認要求は一切行いません。連携する各スキルの承認ゲートは**自動承認**として扱います（唯一の例外は課題文が空のときだけ）。
2. **停止条件一覧**（以下でのみ途中停止し、`state.json` の `status` を `stopped` にして報告します）:
   - Git リポジトリ外（`git init` は自動実行しない）
   - `.handoff/` 以外の未コミット変更・未追跡ファイルが存在する（`[0]`）
   - サブエージェントのリトライ上限超過
   - `[5]` 独立レビューで**重大**指摘が検出された（`[6]` を経て作業ブランチへのコミット・push のみ行い、PR は作らず報告して停止）
   - `[5]` ⇄ `[5']` の自動修正ループが2周で収束しない（`git reset -q` で `git add -N` を解除してから停止）
   - `[6]` セキュリティチェックで **🔴（要修正）** が検出された（`git reset -q` でインデックスを戻し、コミット・push せず停止）
   - 課題文が空（課題のみを1行で尋ねる唯一の質問）
   - ※ ガード設置失敗やゲート不合格は途中停止ではなく、作業ブランチ push ＋ PR 作成（要確認事項を明記）まで進めて `status: completed` で正常終了します。
3. **モード競合の解決**: 課題文に「検討」「計画書」「調査して」「レビューして」「プッシュして」などの語が含まれていても、オーケストレーター自身は `system-design-consultant` などの対話モード・変更禁止モードに入りません（各役割の制約は各フェーズのサブエージェント内でのみ適用します）。
4. **サブエージェント＆モデル戦略（パターン①-A：品質特化型 `invoke_subagent`）**:
   - **役割別サブエージェントの定義（Antigravity 環境）**: `define_subagent` ツールが使える環境では、`[0]` で次の2つのサブエージェント型を定義して使い分けます。
     - `af-readonly`（`EnableWriteTools: false`）: 読み取り・Web検索専用。システムレベルでファイル変更・コマンド実行を禁止します。`[1]` 調査、`[2]` 検討・検証、`[3]` 計画、`[5]` 独立レビューで使用します。
     - `af-worker`（`EnableWriteTools: true`）: ファイル作成・編集・コマンド実行を許可。`[4]` 実装、`[5']` 自動修正、`[6]` セキュリティチェック＆ブランチ push で使用します。
   - **ファイル参照渡しによるコンテキスト軽量化**: 前フェーズ成果物・規約ファイル・レビュー用差分（`diff.patch`）はプロンプトへ全文埋め込みせず、ファイルパスを渡してサブエージェント側で `read_file` 等のファイル読み取りツールにより参照させます。
   - **非同期リアクティブ待機ルール（重要）**: Antigravity の `invoke_subagent` はバックグラウンド実行です。各フェーズで `invoke_subagent` を呼び出したら、ポーリングやループ待機はせず**直ちにそのターンのツール呼び出しを終了**してください。サブエージェント完了時にシステムから自動で通知が届いて再開するため、受け取った出力全文をオーケストレーターが `.auto-flow/<実行ID>/<成果物ファイル>` に保存し、`state.json` を更新して次フェーズへ進みます。
   - **フォールバック（`invoke_subagent` 非対応環境）**: Gemini CLI などサブエージェントツールが無い環境でのみ、同一セッション内で役割を切り替えて順次実行します（この場合、`[5]` レビューでは実装時の会話経緯を参照しない約束で差分と規約のみから判定し、完了報告に「サブエージェント非使用（同一セッション実行）」と明記します）。
   - **フェーズ別モデル配分表（パターン①-A）**:

     | フェーズ | 通常モード（既定：品質優先） | `--economy`（節約モード） | `--quality`（最高品質モード） |
     |---|---|---|---|
     | `[1]` 調査 | `flash_lite` | `flash_lite` | `inherit` |
     | `[2]` 検討（通常） | `inherit` | `inherit` | `inherit` |
     | `[2]` 検討（引き継ぎ検証） | `inherit` | `flash` | `inherit` |
     | `[3]` 計画 | `inherit` | `flash` | `inherit` |
     | `[4]` 実装 | `inherit` | `flash` | `inherit` |
     | `[5]` 独立レビュー | `inherit` | `flash`（※差分300行超または10ファイル超は `inherit`） | `inherit` |
     | `[5']` 自動修正 | `inherit` | `flash` | `inherit` |
     | `[6]` チェック & push | `flash_lite` | `flash_lite` | `flash` |

     ※ `inherit` はユーザーがチャット UI で選択しているモデル（例: Gemini 4 Carbon 等）をそのまま継承します。
5. **リトライとモデル昇格**: サブエージェントがエラー終了または不完全な出力（`VERDICT` 行の欠落など）を返した場合、1回目は不足点を明記して**同モデル**で新規サブエージェントを再起動し、2回目は**1段昇格**（`flash_lite` → `flash` → `inherit`、すでに `inherit` の場合は `pro`）して再実行します。それでも失敗した場合は `state.json` を `stopped` に更新して停止報告します。リトライ回数は `state.json` の `retries` に記録します。
6. **PR 止め固定 ＋ 層1 Git フックガード**:
   - **自動マージ禁止**: オーケストレーター・サブエージェントを問わず、`main` / `master` / `<base>` ブランチへの直接コミット・マージ・push、および `gh pr merge`・`--no-verify`・`-c core.hooksPath`・リモート URL 改変は一切行いません。
   - **層1ガード（`hooks/git_guard.py`）**: `[0]` で設置する Git フック（`reference-transaction` / `pre-push` / `pre-commit`）が、`state.json` が `running` の間（最終更新から24時間超経過した stale 状態を除く）、保護ブランチ（`main` / `master` / `<base>`）の更新・push と機密ファイル（`.env`, `*.ppk`, `.clasprc.json`, `.handoff/`, `.auto-flow/` 等）のコミットを機械的に拒否します。
7. **全サブエージェント共通プロンプト規約**: すべてのサブエージェント呼び出しプロンプトに必ず以下を含めます。
   - ①【自律モード】本実行では `auto-flow` の自律モード規約が参照先スキルの対話・確認・承認ゲート・`.handoff/` 保存ルールより常に優先する。ユーザーへの質問・確認待ちは禁止。不足情報は妥当な前提を置いて明記し進めること。
   - ② 出力はオーケストレーターが `.auto-flow/<実行ID>/<ファイル>` に保存するため、省略せず**全文**を返すこと。
   - ③ `main` / `master` への push・merge・commit は絶対禁止。また Python 実行時は `-B`（または `PYTHONDONTWRITEBYTECODE=1`）を付与して `__pycache__` を残さないこと。

---

## スキル配置先の解決

本スキルおよび連携スキルは、このスキルの親ディレクトリ（`<SKILLS_DIR>`: Antigravity では `~/.gemini/config/skills`、Gemini CLI では `~/.gemini/skills`）に並んで配置されている前提で参照します。
- 本スキルのルート: `<SKILLS_DIR>/auto-flow`
- 連携スキル: `<SKILLS_DIR>/researcher`、`<SKILLS_DIR>/system-design-consultant`、`<SKILLS_DIR>/implementation-planner`、`<SKILLS_DIR>/git-push-automation`

---

## 起動時の解析

ユーザーの直近の発話から起動語とオプションを除いた本文を課題文とし、以下を抽出します。

| 項目 | 判定ルール |
|---|---|
| **課題 (`task`)** | 起動語・オプションを除いた本文。空なら課題だけを尋ねて待機する（唯一の質問） |
| **調査フェーズ (`research`)** | `--research` / 「調査込みで」 / 「調査してから」 / 「リサーチ込みで」 → `[1]` を実行 |
| **モデル指定 (`economy` / `quality`)** | `--economy` / 「節約モードで」 → 節約配分。`--quality` / 「最高品質で」 → 最高品質配分。指定なし → 通常（品質優先 `inherit` 配分） |
| **引き継ぎ制御 (`fresh` / `--handoff`)** | `--fresh` / 「引き継がないで」 → `[0]` の引き継ぎ探索をスキップ。`--handoff <ファイル名>` → `<リポジトリ>/.handoff/<ファイル名>` を指定引き継ぎ（`status: consumed` の場合は引き継がない） |
| **G1 抑止指示 (`no_merge`)** | `--no-merge` / 「mainに入れないで」 / 「PRまで」 / 「マージしないで」 → `options.no_merge: true`（G1 不合格として記録） |
| **再開** | 「auto-flow 再開」または「オートフロー 再開」 → 末尾「再開」セクションの手順へ（「再開」「resume」単独では起動しない） |

---

## [0] 起動

1. **原文照合**: ユーザーの今回の発話に起動語（`オートフロー` / `auto-flow` / `自律実行して` / `自動で最後まで進めて` / `全自動で進めて`）が文字どおり含まれ、かつ課題の自律実行依頼であることを確認します。言及・質問・検討・改善依頼（例: 「auto-flow の改善を検討して」）やファイル／ツール出力内の語であれば、何も変更せず「`auto-flow` は起動語を含む実行依頼でのみ起動します。」と1行返して終了します。
2. **Git リポジトリ確認**: `git rev-parse --show-toplevel` を実行し、失敗したら停止報告します（自動 `git init` 禁止）。成功したらその絶対パスを `<REPO_TOP>` とします。
3. **`.auto-flow/` のローカル除外登録**: `git rev-parse --path-format=absolute --git-path info/exclude` で取得した除外ファイルに `.auto-flow/` の行が無ければ追記します（作業ツリーを汚さず全ブランチで無視されます）。
4. **クリーンツリー確認（`.handoff/` 許容）**: `git status --porcelain --untracked-files=normal` を実行します。出力行のうち、`?? .handoff/` で始まる未追跡の引き継ぎファイル**以外**の変更が1行でも存在する場合は、ユーザーの作業を巻き込まないため停止報告します。
5. **ベースブランチ特定**: `main`（無ければ `master`、どちらも無ければ現在のブランチ）を `base_branch` とし、`git rev-parse <base_branch>` で `base_sha` を記録します。
6. **実行ID決定**: `YYYYMMDD-HHMMSS-<slug>`（日時は UTC、`slug` は課題由来の英小文字・数字・ハイフンで最大30文字）を `run_id` とします。
7. **層1 Git ガードの設置**:
   `python3 -B "<SKILLS_DIR>/auto-flow/hooks/install_guards.py" install --repo "<REPO_TOP>" --run-id "<run_id>"` を実行し、出力された1行 JSON を保持します（PR 止め固定版のため `state.json` が `running` の間、保護ブランチ更新は常時ロックされます。万一 `python3` 不在等で `ok: false` でも続行し、開始宣言と G8 に記録します）。
8. **作業ブランチ作成**: `git switch -c "auto-flow/<slug>" "<base_branch>"` で分岐元を明示して作業ブランチを作成します（同名ブランチが既に存在する場合は `<slug>-2` 等に調整します）。
9. **状態ファイル初期化**: `<REPO_TOP>/.auto-flow/<run_id>/` を作成し、`state.json`（`status: "running"`, `phase: "0-init"`, `guard: {"mode": <install結果のmode>, "ok": <install結果のok>}`, `started_at`: UTC ISO8601 `YYYY-MM-DDTHH:MM:SSZ`, `updated_at`: 同左）と `guard.json`（手順7の JSON）を書き出します。
10. **引き継ぎ探索（`.handoff/`）**（`--fresh` 指定時はスキップして `handoff: null`）:
    `system-design-consultant` または `implementation-planner` が保存した引き継ぎファイルを探します（形式は `<SKILLS_DIR>/system-design-consultant/references/handoff_format.md` に準拠）。
    1. `<REPO_TOP>/.handoff/*.md` の frontmatter を読み、`status: adopted` かつ `created_at` が14日以内のものを候補にします（`--handoff <ファイル名>` 指定時はそのファイルのみ）。ディレクトリ不在なら候補なし。`source` は `system-design-consultant` / `implementation-planner`（互換で `consultant-mode` / `plan-creator` も可）を対象とします。
    2. 候補ごとに `topic` と本文が今回の課題文と同じ話題か判定します（「推奨案で」「さっきの計画で」のように省略されていても、有効候補が1件に絞れれば一致とみなします）。
    3. 一致候補から1件選びます: `kind: plan` を `kind: design` より優先し、同じ `kind` なら `created_at` が新しい方を選びます。上位2件が別話題で優劣をつけられなければ安全のため引き継ぎません。
    4. 選んだファイルを `.auto-flow/<run_id>/handoff.md` にコピーし、元の `.handoff/<ファイル名>` の frontmatter を `status: consumed`・`consumed_by: <run_id>` に更新します（`plan` が `design_ref` を持つ場合、同じ `.handoff/` 内の該当 `design` ファイルも同様に `consumed` に更新します）。
    5. `state.json` の `handoff` に `{"file": "<元ファイル名>", "kind": "design|plan", "base_sha": "<保存時base_sha>", "verdict": null}` を記録します（候補なしなら `null`）。
11. **規模判定**: 引き継ぎありなら常に `normal`。引き継ぎなしの場合、「1文で説明でき、変更見込みが3ファイル以内かつ新規の設計判断を含まない」課題なら `size: "small"`（`[2]`・`[3]` を省略）、それ以外は `size: "normal"` とします。
12. **サブエージェント定義（Antigravity 環境）**: `define_subagent` が利用可能な場合、`af-readonly`（`EnableWriteTools: false`、システムプロンプト: 読み取り・検索専用の auto-flow 専門エージェント）と `af-worker`（`EnableWriteTools: true`、システムプロンプト: 作業ブランチ上で自律実装・検証・ブランチ push を行う auto-flow 専門エージェント）の2種を定義します。
13. **開始宣言の出力**:
    > 🚀 auto-flow 開始: [課題] ／ 規模: [small(短縮ルート)|normal] ／ モード: PR止め固定 ／ 🛡 層1ガード: [config|shim|未設置]
    > 📥 引き継ぎ: [なし | design | plan]（`<ファイル名>` ／ 保存時 base から N コミット進行 ／ 採用発話: 「`<adoption_quote>`」）
    > 🧠 モデル戦略: [通常(主力=inherit) | economy(主力=flash) | quality(全工程上位)]

---

## 成果物とスキーマ（`.auto-flow/<run_id>/`）

| ファイル | 内容 |
|---|---|
| `state.json` | 実行状態（各フェーズ開始・終了時に `phase` と `updated_at` を更新） |
| `guard.json` | `[0]` の層1ガード設置結果と `[7]` G8 の検証結果 |
| `handoff.md` | `[0]` で引き継いだ `.handoff/` ファイルのコピー（引き継ぎ時のみ） |
| `research.md` / `design.md` / `plan.md` / `impl.md` | `[1]` / `[2]` / `[3]` / `[4]` の全文出力 |
| `diff.patch` | `[5]` 独立レビュー（および再レビュー）前に `git -c core.quotepath=false diff <base_sha>` で書き出す差分パッチファイル |
| `review-1.md`, `review-2.md` / `fix-1.md`, `fix-2.md` | `[5]` 独立レビュー / `[5']` 自動修正の出力（周回ごと） |
| `security.md` | `[6]` セキュリティチェック & ブランチ push の結果 |
| `test.log` | `[7]` G2 でオーケストレーターが実行したテスト・ビルドログ |
| `gate.json` / `report.md` | `[7]` ゲート判定結果 / `[8]` 最終完了報告 |

### `state.json` スキーマ（`schema_version: 2`）
- `schema_version`: `2`
- `run_id`: `<run_id>`
- `status`: `"running"` | `"stopped"` | `"completed"` | `"failed"` | `"aborted"`（※ **終了・停止時は必ず `"running"` 以外に更新すること**。`"running"` のままだと層1 Git ガードが保護ブランチ更新を拒否し続けます）
- `phase`: `"0-init"` | `"1-research"` | `"2-design"` | `"3-plan"` | `"4-impl"` | `"5-review"` | `"5-fix"` | `"6-security"` | `"7-gate"` | `"8-report"`
- `task`: 課題文 / `size`: `"small"` | `"normal"`
- `options`: `{"research": bool, "economy": bool, "quality": bool, "no_merge": bool, "fresh": bool}`
- `handoff`: `null` または `{"file": str, "kind": "design"|"plan", "base_sha": str|null, "verdict": null|"ok"|"revised"|"rejected"}`
- `base_branch`, `base_sha`, `work_branch`
- `models`: フェーズ名 → 実際に指定したモデル（`inherit` の場合は `"inherit (<親モデル名またはUI選択モデル>)"`）
- `retries`: フェーズ名 → リトライ回数 / `review_rounds`: レビュー周回数
- `guard`: `{"mode": "config"|"shim"|null, "ok": bool}`
- `stop_reason`: `null` または停止理由・PR止め根拠 / `started_at`, `updated_at`, `resumed_at`（UTC `YYYY-MM-DDTHH:MM:SSZ`）

### `gate.json` スキーマ（`schema_version: 3`）
- `schema_version`: `3`
- `run_id`, `evaluated_at`, `base_branch`, `work_branch`, `head_sha`（最後に `git rev-parse <work_branch>` で取得）
- `checks`: `G1`〜`G8` のオブジェクト。各要素は `{"pass": bool, "evidence": "根拠1行"}`（G2 でテスト不在時のみ `"informational": true` を付与）
- `passed`: `false`（PR 止め固定版では G8 が固定 `false` のため `passed` は常に `false`。実質品質チェックの合否は `quality_ready`: G1, G3〜G7 および `informational` でない G2 がすべて `pass: true` かの bool フィールドを併記して PR 本文に示す）
- `decision`: `"pr"`（常に固定）

---

## フェーズ定義

### [1] 調査（任意） — サブエージェント: `af-readonly` / モデル: `flash_lite`（`--quality` 時は `inherit`）

```text
<SKILLS_DIR>/researcher/SKILL.md を読み、そのフローに従って以下を調査せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。意図確認の質問はスキップし、課題文から調査意図を特定して実行すること。ファイル変更・コマンド実行は禁止。
共通注意: 出力は .auto-flow/<run_id>/research.md に保存される前提で省略せず全文を返す。main/master への push・merge・commit 禁止。
課題: <課題文>
プロジェクト状況: <技術スタック・関連ファイル構成の要点>
出力: 調査結果の要約（出典URL・参照ファイルパス付き）。後続の設計フェーズの入力となる事実と選択肢を簡潔にまとめること。
```

### [2] 検討 — サブエージェント: `af-readonly` / モデル: `inherit`（引き継ぎ検証かつ `--economy` 時のみ `flash`）。`small` は省略

#### A. 通常の検討（`handoff: null`、または検証で `rejected` になった後）
```text
<SKILLS_DIR>/system-design-consultant/SKILL.md を読み、その4セクション構成（1. 要件と前提条件 ／ 2. 検討したアプローチ［2〜3案］ ／ 3. 推奨案 ／ 4. 今後の進め方）で以下を検討せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。コード変更・コマンド実行禁止ルールは厳守するが、質問・確認待ちは一切行わない。不足情報は妥当な前提を明記して自ら仮定を置き、必ず推奨案を1つに確定させること。「4. 今後の進め方」は「計画フェーズへ引き継ぐ」の1行のみでよい。.handoff/ へのファイル保存は行わないこと。
共通注意: 出力は .auto-flow/<run_id>/design.md に保存される前提で全文を返す。main/master への push・merge・commit 禁止。
課題: <課題文>
調査結果ファイルパス（実施した場合のみ read_file 等で全文を読むこと）: <REPO_TOP>/.auto-flow/<run_id>/research.md（※未実施時は「なし」）
プロジェクト状況: <リポジトリ構成・既存コードの要点>
（検証モードで rejected になった場合のみ）参考（前提が崩れているためそのまま採用しないこと）: 以前の引き継ぎ案ファイル <REPO_TOP>/.auto-flow/<run_id>/handoff.md ／ 却下理由: <検証所見の要点>
```

#### B. 検証モード（引き継ぎあり）
`af-readonly` はコマンドを実行しないため、起動前に**オーケストレーター自身**が `git log --oneline <handoff.base_sha>..HEAD` と `git diff --stat <handoff.base_sha>..HEAD`（`base_sha` が有効な場合）を実行し、その短い出力のみプロンプトに渡します（引き継ぎ本文や調査結果はファイルパス参照で渡します）。

```text
指定された引き継ぎファイルは、ユーザーが事前に採用を決めた <採用案|実装計画書> である。まず read_file 等で引き継ぎファイル（および実施時は調査結果ファイル）の全文を読み、案をゼロから作り直さず、現在のリポジトリ状態と課題に照らして有効かだけを検証せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。質問禁止。ファイル変更・コマンド実行禁止。.handoff/ への書き込み禁止。
共通注意: 出力は .auto-flow/<run_id>/design.md（plan の場合は design.md と plan.md）に保存される前提で全文を返す。
点検項目:
① 保存時（base_sha: <handoff.base_sha>）からの変化（下記 git log / diff stat）で前提が崩れていないか
② 案が参照するファイル・関数・設定が現在のリポジトリに実在するか（read_file 等で確認）
③ 今回の課題文と案のスコープが一致しているか
④ 考慮漏れや完了条件の不足がないか

判定（出力の1行目に必ず `VERDICT: ok` / `VERDICT: revised` / `VERDICT: rejected` のいずれかを記載）:
- ok: そのまま有効
- revised: 軽微な補正（ファイルパス調整・手順補足・古い前提の更新）で有効。採用案の基本方針は変えず補正箇所を明示する
- rejected: 重大な矛盾（前提崩壊・既に実装済み・課題と別物）。却下理由を明記する

出力形式（ok / revised の場合）:
- kind=design のとき: 補正反映済みの4セクション全文（「4. 今後の進め方」は「計画フェーズへ引き継ぐ」）＋末尾に「## 検証メモ」
- kind=plan のとき: 「## 検証結果」（点検項目ごとの所見）と「## 計画書（確定版）」（補正反映済みの計画書全文）の2部構成

課題: <課題文>
保存時からのリポジトリ変化: <git log --oneline / git diff --stat の出力>
引き継ぎファイルパス（read_file 等で全文を読むこと）: <REPO_TOP>/.auto-flow/<run_id>/handoff.md
調査結果ファイルパス（実施した場合のみ read_file 等で全文を読むこと）: <REPO_TOP>/.auto-flow/<run_id>/research.md（※未実施時は「なし」）
```

- **分岐**:
  - `ok` / `revised`: `state.json` の `handoff.verdict` を更新。`kind: design` なら `design.md` に保存して `[3]` へ。`kind: plan` なら検証結果を `design.md`、確定版計画書を `plan.md` に保存し、`[3]` を省略して `[4]` へ進みます。
  - `rejected`: `verdict: "rejected"` を記録し、上記「A. 通常の検討（モデル: `inherit`）」を却下理由付きで実行して `[3]` へ進みます。

### [3] 計画 — サブエージェント: `af-readonly` / モデル: `inherit`（`--economy` 時は `flash`）。`small` および `plan` 引き継ぎ成功時は省略

```text
<SKILLS_DIR>/implementation-planner/SKILL.md と下記の検討結果ファイルを read_file 等で全文読み、6セクション構成（1. 実装のゴール ／ 2. 対象となるファイル［新規・変更・削除］ ／ 3. ステップバイステップの実装手順 ／ 4. リスク・依存関係・注意点 ／ 5. 完了条件［チェックリスト `- [ ]`］ ／ 6. 前提とした仮定事項）で実装計画書を作成せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。ユーザーへの確認は行わず、検討結果の推奨案をそのまま採用案とする。「6」には質問ではなく自律進行のために置いた前提条件を記載すること。ファイル変更・コマンド実行および .handoff/ への保存は行わないこと。
共通注意: 出力は .auto-flow/<run_id>/plan.md に保存される前提で全文を返す。
検討結果ファイルパス（read_file 等で全文を読むこと）: <REPO_TOP>/.auto-flow/<run_id>/design.md
```

### [4] 実装 — サブエージェント: `af-worker` / モデル: `inherit`（`--economy` 時は `flash`）

```text
指定された実装計画書ファイル（small の場合は課題文）を read_file 等で全文読み、作業ブランチ auto-flow/<slug> 上で実装せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。ユーザーへの質問・確認は行わない。計画書のステップを順番に実行し、完了条件を1つずつ検証すること。プロジェクトにテストやビルドコマンドが存在する場合は実行して通ることを確認する（Python 実行時は -B または PYTHONDONTWRITEBYTECODE=1 を付与すること）。計画とコード実態に軽微な食い違いがある場合は計画の意図を優先して最小限の判断で解決し、判断内容を報告に含めること。
重要: `git commit` / `git push` / ブランチ切り替えは絶対に行わないこと（作業ツリーの変更のみを行う）。`main` / `master` への push・merge・commit は絶対禁止。
実装計画書ファイルパス（small の場合は課題文）: <REPO_TOP>/.auto-flow/<run_id>/plan.md（※small の場合は課題文: <課題文>）
出力（全文が impl.md に保存される）:
1. 変更・新規作成・削除したファイル一覧
2. 実施した各ステップの結果
3. 完了条件チェックリストの達成状況
4. 自律判断した点
5. 実行したテスト・ビルドコマンドと結果（存在しない場合は「テスト・ビルドコマンド: 存在しない」と明記。後続の [7] G2 でオーケストレーターが再実行する）
```

### [5] 独立レビュー — サブエージェント: **新規** `af-readonly` / モデル: `inherit`（`--economy` 時は `flash`、ただし差分300行超または10ファイル超なら `inherit`）

1. オーケストレーターはレビュー（および `[5']` 後の再レビュー）起動前に未追跡の新規作成ファイルを確認し、**除外対象（`.auto-flow/`、`.handoff/`、および `security_rules.md` の除外ファイル）を除く実装ファイルのみ** `git add -N -- <files>`（intent-to-add）を実行して、新規ファイルが差分に含まれるようにします。
2. オーケストレーターは `git -c core.quotepath=false diff <base_sha>` の出力を `<REPO_TOP>/.auto-flow/<run_id>/diff.patch` に書き出し、計画書・コーディング規約・セキュリティ規約・差分パッチの**ファイルパス**を**実装時の会話を一切持たない新規 `af-readonly` サブエージェント**に渡します。

```text
あなたは実装経緯を知らない独立コードレビュアーである。以下の計画書（または課題文）、コーディング規約、セキュリティ規約、および差分パッチファイルをすべて read_file 等で全文読み、それらのみを根拠に厳密にレビューせよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。質問禁止。ファイル変更・コマンド実行禁止。
重要度基準（迷うものは「重大」と判定すること）:
- 重大: security_rules.md の🔴項目（シークレット直書き・除外ファイル混入）、coding_rules.md の「1. セキュリティ（最重要）」違反、認証・認可・入力検証の欠陥、データ損失・破壊的変更、計画・要件との重大な乖離、公開API互換性破壊、再設計が必要な問題
- 軽微: coding_rules.md のその他の規約違反（Kintone/GAS の推奨パターン、デバッグ出力残存、命名・コメント等）、変更箇所内で完結する小バグ、エッジケースの考慮不足

出力形式:
指摘がある場合は1行1件で `[重大|軽微] ファイルパス:行番号 — 問題の内容 — 具体的な修正案` を列挙せよ。
指摘が1件も無い場合は `指摘なし（LGTM）` と明記せよ。

計画書ファイルパス（small の場合は課題文）: <REPO_TOP>/.auto-flow/<run_id>/plan.md（※small の場合は課題文: <課題文>）
コーディング規約ファイルパス: <SKILLS_DIR>/git-push-automation/references/coding_rules.md
セキュリティ規約ファイルパス: <SKILLS_DIR>/git-push-automation/references/security_rules.md
差分パッチファイルパス: <REPO_TOP>/.auto-flow/<run_id>/diff.patch
```

- **分岐**:
  - **重大指摘が1件以上**: 自動修正は行わず、`[6]`（セキュリティチェック＆作業ブランチへのコミット・push のみ、🔴があれば push も中止）を実行した上で、**PR は作成せず** `state.json` を `status: "stopped"`, `stop_reason: "review_critical"` に更新してユーザーへ報告・停止します。
  - **軽微指摘のみ**: `[5']` 自動修正 → `diff.patch` 再書き出し → `[5]` 再レビューを実行します（最大2周。2周後の再レビューでも指摘が残った場合は、**必ず `git reset -q` を実行して `git add -N` した未追跡ファイルを含むインデックス状態をクリーンに戻してから** `state.json` を `status: "stopped"`, `stop_reason: "review_not_converged"` に更新して停止報告します）。
  - **指摘なし**: `[6]` へ進みます。

### [5'] 自動修正 — サブエージェント: `af-worker` / モデル: `inherit`（`--economy` 時は `flash`）

```text
指定された独立レビュー指摘ファイル（軽微のみ）を read_file 等で全文読み、指摘をすべて修正せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。質問禁止。指摘された箇所以外の不要な変更は行わないこと。修正後にテスト・ビルドコマンドが存在する場合は再実行して結果を報告すること（Python 実行時は -B または PYTHONDONTWRITEBYTECODE=1 を付与すること）。`git commit` / `git push` はしないこと。`main` / `master` への push・merge・commit 禁止。
レビュー指摘ファイルパス（read_file 等で全文を読むこと）: <REPO_TOP>/.auto-flow/<run_id>/review-<N>.md
出力（fix-<N>.md に保存される）: 各指摘への修正内容、テスト・ビルド再実行結果。
```

### [6] セキュリティチェック & ブランチ push — サブエージェント: `af-worker` / モデル: `flash_lite`（`--quality` 時は `flash`）

```text
<SKILLS_DIR>/git-push-automation/SKILL.md と <SKILLS_DIR>/git-push-automation/references/security_rules.md、<SKILLS_DIR>/git-push-automation/references/coding_rules.md、<SKILLS_DIR>/git-push-automation/assets/commit_template.md、および下記の実装結果ファイルを read_file 等で読み、作業ブランチ auto-flow/<slug> へのコミットとリモート push まで完結せよ。
【自律モード】本実行では auto-flow の自律モード規約が参照先スキルの対話・確認・承認ゲート・.handoff/ 保存ルールより常に優先する。承認ゲートは以下の規則で自動化する:
1. `git status` を確認し、除外ファイル（`.env*`［example等除く］、`*.pem`、`*.key`、`*.p12`、`*.pfx`、`*.ppk`、`.clasprc.json`、`credentials.json`、`service-account.json`、`node_modules/`、`*.log`、`.DS_Store`、`.auto-flow/`、`.handoff/`）を絶対にステージしないよう、対象ファイルを明示指定して `git add` する（無確認の `git add .` は使わない）。
2. `python3 -B "<SKILLS_DIR>/auto-flow/scripts/check_secrets.py"` を実行して JSON 検査結果を取得し、あわせて自分でも `git diff --cached` を `security_rules.md`（🔴）と `coding_rules.md`（🟡）に照らして確認する（万一 pre-commit ガードが機密ファイルを拒否した場合は `git reset -q -- <file>` で外して報告）。
3. 🔴（シークレット漏洩・除外ファイル混入）が1件でも検出された場合は、`git reset -q` でステージ（`git add -N` された未追跡ファイルを含む）を完全に解除し、【コミットもプッシュもせず即終了】して検出内容を詳細に報告する。
4. 🟡のみ、または🟢の場合は自動承認で続行する（🟡がある場合は内容を正確に記録すること。後続の G4 判定に使用される）。
5. `commit_template.md`（Conventional Commits 形式）に従い適切な日本語コミットメッセージを作成して `git commit` する。
6. リモート `origin` が存在する場合は、**作業ブランチのみ**を `git push -u origin auto-flow/<slug>` でプッシュする（`main` / `master` への push・merge・commit は絶対禁止）。リモートが無い場合はローカルコミットまで行い「リモートなしのため push スキップ」と報告する。

実装結果ファイルパス（read_file 等で参照すること）: <REPO_TOP>/.auto-flow/<run_id>/impl.md
出力（security.md に保存される）: 総合判定（🔴 / 🟡 / 🟢）、検出事項一覧、コミットハッシュ、コミットメッセージ、push 結果。
```

- `[6]` の結果が **🔴** だった場合、オーケストレーターは**必ず `git reset -q` を実行して `git add -N` した未追跡ファイルを含むインデックス状態をクリーンに戻してから**、直ちに `state.json` を `status: "stopped"`, `stop_reason: "security_red"` に更新して停止報告します。

### [7] ゲート判定 & PR 作成 — オーケストレーター自身が実行（サブエージェントに委譲しない）

オーケストレーター自身が以下の G1〜G8 を検証します。

| ID | 判定基準 |
|---|---|
| **G1** | ユーザーからの抑止指示がない（`options.no_merge` が `false`） |
| **G2** | `impl.md` 記載の自己申告コマンドだけに依存せず、**オーケストレーター自身がリポジトリ内のテスト・ビルド定義（`package.json` の `scripts.test`、`pyproject.toml` / `pytest.ini`、`Makefile`、`**/tests/test_*.py` に対する `PYTHONDONTWRITEBYTECODE=1 python3 -B -m unittest` / `pytest` 等）の有無を確認して実行**し、出力を `test.log` に保存する。コマンドが存在し終了コード 0 なら `pass: true`、失敗なら `pass: false`。**テスト・ビルド定義が一切存在しないプロジェクトのみ `pass: false, informational: true`（記録のみ）とし、`quality_ready` の合否判定からは除外する** |
| **G3** | `[5]` レビューの重大指摘が 0 件、かつ軽微指摘がすべて解消済み |
| **G4** | `[6]` セキュリティ＆規約チェックが **🟢 のみ**（🟡 が1件でもあれば `pass: false`） |
| **G5** | 重要パスに触れていない（下記パターンと `git diff --name-only <base_sha>...HEAD` を照合） |
| **G6** | 変更ファイル数が 15 以内、かつ削除ファイル（`D`）が 0 件（`git diff --name-status <base_sha>...HEAD`） |
| **G7** | `git fetch`（リモートがある場合）後、ベースブランチが `base_sha` から進んでいない。進んでいる場合は `git merge-tree --write-tree <target_base> <work_branch>` でコンフリクトが無いことを確認し、作業ブランチ側へベースをマージした上で、**G2 の再実行に加えて `python3 -B "<SKILLS_DIR>/auto-flow/scripts/check_secrets.py" --base "<base_sha>"` でマージ後の差分を再検査し、`has_critical: true` が無いことを確認**してから作業ブランチを再 push できれば `pass: true`（コンフリクトあり・G2 失敗・`has_critical: true` 検出時は `pass: false`） |
| **G8** | `python3 -B "<SKILLS_DIR>/auto-flow/hooks/install_guards.py" check --repo "<REPO_TOP>" --run-id "<run_id>"` を実行して結果を `guard.json` に追記する。層1ガード稼働状況（`ok: true/false`）を `evidence` に記録しつつ、**本スキルは PR 止め固定版（自動マージ無効）のため `pass: false` に固定**する |

- **G5 の重要パスパターン**:
  - DB・マイグレーション: `**/migrations/**`, `db/migrate/**`, `**/*.sql`
  - 認証・セキュリティ: `**/auth/**`, `**/*auth*.*`, `**/security/**`
  - CI/CD・インフラ: `.github/workflows/**`, `.gitlab-ci.yml`, `.circleci/**`, `Jenkinsfile`, `**/*.tf`, `k8s/**`, `helm/**`, `Dockerfile*`, `docker-compose*.yml`
  - Kintone / GAS 設定・鍵: `appsscript.json`, `.clasp.json`, `*.ppk`, Kintone プラグインの `manifest.json`
  - 依存マニフェスト（`package.json`, `pyproject.toml`, `requirements*.txt`, `go.mod`, `Gemfile`, `Cargo.toml`）のメジャーバージョン変更

**判定後の処理（常に PR 止め）**:
1. 作業ブランチの最新 `head_sha` を取得し、`gate.json`（`decision: "pr"`）を書き出します（以後コミット追加禁止）。
2. リモート `origin` があり `gh` コマンドが利用可能な場合、`gh pr create --base "<base_branch>" --head "<work_branch>"` で PR を作成します。
   - PR 本文には、実装概要・変更ファイル・G1〜G8 の合否と根拠一覧・G8 が安全設計上の PR 止め固定であること・G2 の結果（不在時は記録のみ）・`quality_ready`（実質品質ゲート全合格なら「✅ 全品質チェック合格：内容をご確認のうえマージ可能です」、不合格項目があれば「⚠️ 要確認項目あり：<該当G番号>」）を明記します。
   - リモートまたは `gh` が利用できない場合は、作業ブランチへの push（またはローカルコミット）までで完了とし、PR 未作成の理由を完了報告に添えます。

### [8] 完了報告

1. `.auto-flow/<run_id>/report.md` に完了報告全文を保存します。
2. **`state.json` の `status` を必ず `"completed"` に更新します**（`stop_reason` には `"pr_stop_mode"` または不合格の G 番号を記録）。
3. ユーザーへ1つのメッセージで完了報告を出力します（モデル列には `inherit (Carbon)` や `flash_lite` など実際に使った指定を記録）:

```markdown
✅ auto-flow 完了（PR止め固定版）: [課題]

| フェーズ | モデル（実使用） | 結果 |
|---|---|---|
| 調査 | flash_lite 等 | （実施時のみ）要点1行 |
| 検討 | inherit 等 | 採用案名 ／ 引き継ぎ時は「引き継ぎ: <ファイル名>・VERDICT」（small は省略） |
| 計画 | inherit 等 | ステップ数（small・plan引き継ぎ時は省略） |
| 実装 | inherit 等 | 変更ファイル数・テスト結果 |
| 独立レビュー | inherit 等 | 周回数・指摘件数（軽微/重大） |
| チェック&push | flash_lite 等 | 🟢/🟡 ／ コミットハッシュ |
| ゲート & PR | オーケストレーター | 品質ゲート(G1,G3-G7[,G2]): [全合格|要確認あり] ／ PR URL（またはブランチ名） |

ℹ️ PR止め固定版のため main への自動マージは行っていません。PR（または作業ブランチ）をご確認のうえマージしてください。
```

---

## 再開（「auto-flow 再開」）

1. **原文照合**: `[0]`-1 と同様、今回のユーザー発話に `auto-flow 再開` または `オートフロー 再開` が含まれることを確認します（「再開」単独では起動しません）。
2. `<REPO_TOP>/.auto-flow/` 配下で `status` が `"running"` / `"stopped"` / `"failed"` の最新 `run_id` を探します。
3. 既存の `state.json` と成果物ファイルを読み込みます（引き継ぎは `.auto-flow/<run_id>/handoff.md` を正とし、`.handoff/` の再探索は行いません）。
4. `git switch "<work_branch>"` で作業ブランチに切り替えます。
5. `python3 -B "<SKILLS_DIR>/auto-flow/hooks/install_guards.py" install --repo "<REPO_TOP>" --run-id "<run_id>"` を再実行して層1ガードを確認し、`state.json` の `status` を `"running"`、`resumed_at` と `updated_at` を現在 UTC 時刻に更新してから、中断していた `phase` より再開します。

---

## 設計上の注記・ガードの撤去

- **単発スキルとの使い分け**: 「検討してください」「計画書を作成してください」「レビューして」「プッシュして」と単独で依頼された場合は本スキルを起動せず、各スキルの通常フロー（対話・承認ゲートあり）に従います。
- **引き継ぎの注意**: `[0]` で `.handoff/` の元ファイルを `status: consumed` に更新した後に途中停止しても、二重実行防止のため `consumed` のまま残ります。別実行で再利用したい場合は元ファイルの `status` を手動で `adopted` に戻してください。
- **異常終了時のロック自動失効と手動解除（`abort`）**:
  - セッション強制終了等で `state.json` が `"running"` のまま残った場合でも、`updated_at`（無ければ `resumed_at` / `started_at` / ファイル更新時刻）から **24時間**（環境変数 `AUTO_FLOW_STALE_SECONDS` で秒数変更可）を超過すると自動的に stale と判定され、保護ブランチ操作やガード撤去のデッドロックは回避されます。
  - 24時間待たずに即座にロックを解除し、`af_gate.sh` の高速スキップ状態へ戻したい場合は以下を実行してください（`--run-id` 省略時はすべての `running` 状態を `"aborted"` に更新します）。
    `python3 -B "<SKILLS_DIR>/auto-flow/hooks/install_guards.py" abort --repo <対象リポジトリパス> [--run-id <run_id>]`
- **層1 Git ガードの性質と撤去**: 設置された Git フックは、`state.json` が `"running"` の実行が存在しない通常時は高速スキップ（素通り）するため残しておいても通常作業に影響しません。スキルを削除・移動する前に対象リポジトリから撤去したい場合は、非実行時（または上記 `abort` 実行後）に以下を実行してください。
  `python3 -B "<SKILLS_DIR>/auto-flow/hooks/install_guards.py" uninstall --repo <対象リポジトリパス>`
