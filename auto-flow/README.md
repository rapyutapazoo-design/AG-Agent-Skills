# オートフロー (Auto Flow)

## 概要
`auto-flow` は、課題を **調査（任意） → 検討（または `.handoff/` 引き継ぎ案の検証） → 計画 → 実装 → 独立レビュー ⇄ 自動修正 → セキュリティチェック＆ブランチ push → ゲート判定 → PR 作成** まで確認なしで自律進行させるワークフロー・オーケストレータースキルです。

[rapyutapazoo-design/claude-skills](https://github.com/rapyutapazoo-design/claude-skills) の `auto-flow` をベースに、**Antigravity** のネイティブサブエージェント機能（`define_subagent` / `invoke_subagent`）と `AG-Agent-Skills` の既存5スキル・`.handoff/` 仕様・Kintone/GAS 規約へ最適化しています。

### 主な特徴
- **PR 止め固定 ＋ 層1 Git フックガード**: 全ゲート合格時でも `main` / `master` への自動マージは行わず、作業ブランチ（`auto-flow/<slug>`）の push と PR 作成で安全に完了します。さらに実行中（`state.json` が `running` の間）は Git フック（`hooks/git_guard.py`）が保護ブランチの更新と機密ファイル（`.env`, `*.ppk`, `.clasprc.json`, `.handoff/`, `.auto-flow/` 等）のコミットを機械的に拒否します（異常終了時も24時間経過による stale 自動失効と `install_guards.py abort` による手動ロック解除を備えています）。
- **品質特化型サブエージェント＆モデル戦略（パターン①-A）**:
  - 読み取り専用の `af-readonly`（`EnableWriteTools: false`）と実装用の `af-worker` を分離し、成果物・差分パッチ（`diff.patch`）のファイル参照渡しでコンテキスト肥大化を防ぎつつ、実装会話を見ないクリーンな新規コンテキストで独立コードレビューを実施します。
  - 既定では検討・計画・実装・レビュー・自動修正の主力フェーズすべてに `inherit`（UI で選択中の Gemini 4 Carbon 等をそのまま継承）を使用し、調査と定型 push のみ `flash_lite` を使用します（`--economy` 指定時は計画・実装・通常レビューを `flash` に切り替え可能）。
- **`.handoff/` 自動引き継ぎ**: `system-design-consultant` や `implementation-planner` が `<リポジトリ>/.handoff/` に保存した採用案・計画書を別セッションからでも自動検出し、最新リポジトリとの整合性を検証してから実装に進みます。

---

## 構成

```text
auto-flow/
├── SKILL.md                      # スキル定義・オーケストレーション手順
├── README.md                     # 本ドキュメント
├── LICENSE                       # Apache License 2.0
├── NOTICE                        # 帰属表示
├── scripts/
│   └── check_secrets.py          # シークレット・除外ファイル・デバッグ文の自動検査スクリプト（--base 対応）
└── hooks/
    ├── af_common.py              # 共通モジュール（除外パターン・ゲート/状態検証・stale 自動失効）
    ├── af_gate.sh                # Git フック高速入口（非実行時は Python 起動をスキップ）
    ├── git_guard.py              # 層1 Git フック本体（reference-transaction / pre-push / pre-commit）
    ├── install_guards.py         # リポジトリごとの層1ガード設置・確認・強制解除(abort)・撤去 CLI
    └── tests/                    # 単体テスト一式（unittest）
```

---

## 適用方法

前提として、連携する5スキル（`system-design-consultant`、`implementation-planner`、`researcher`、`code-review`、`git-push-automation`）が同じスキルディレクトリに配置されている必要があります。詳細はリポジトリルートの [README.md](../README.md) を参照してください。

- **Antigravity**: `~/.gemini/config/skills/auto-flow`
- **Gemini CLI**: `~/.gemini/skills/auto-flow`（サブエージェント非対応環境では同一セッション順次実行フォールバックで動作）

---

## 使い方

### 起動トリガー
対象の Git リポジトリがクリーンな状態（未追跡の `.handoff/` は存在して構いません）で、以下の起動語を含めて依頼します。

- `オートフロー：<課題>` / `auto-flow: <課題>`
- `<課題> を自律実行してください` / `自動で最後まで進めて` / `全自動で進めて`
- `/auto-flow <課題>`

### オプション
| オプション | 自然言語での指定例 | 効果 |
|---|---|---|
| `--research` | 「調査込みで」「リサーチ込みで」 | `[1]` 調査フェーズを実行してから検討に入る |
| `--economy` | 「節約モードで」 | 引き継ぎ検証・計画・実装・通常レビュー・修正を `flash` で実行しクォータを節約する |
| `--quality` | 「最高品質で」 | 調査を含め全思考フェーズを `inherit`（上位モデル）、push チェックを `flash` で実行する |
| `--fresh` | 「引き継がないで」 | `.handoff/` の採用案・計画書を引き継がずゼロから検討する |
| `--handoff <ファイル名>` | — | `.handoff/<ファイル名>` を明示指定して引き継ぐ |
| `--no-merge` | 「PRまで」「マージしないで」 | G1 に抑止指示ありとして記録する（本版は既定でも常に PR 止め） |
| `auto-flow 再開` | 「オートフロー 再開」 | 中断した最新の実行（`.auto-flow/<ID>/`）を途中フェーズから再開する |

---

## 単体テストの実行とガード撤去

### テスト実行
ユーザー環境やグローバル Git 設定から隔離された一時リポジトリ上で、層1 Git ガードとシークレット検査スクリプトのテストを実行できます。

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -B -I -m unittest discover -s auto-flow/hooks/tests -v
```

### 異常終了時のロック解除（`abort`）と自動失効
セッション強制終了などで `.auto-flow/<run_id>/state.json` が `"status": "running"` のまま残った場合でも、最終更新から **24時間**（環境変数 `AUTO_FLOW_STALE_SECONDS` で秒数変更可）が経過すると自動的に stale（失効）と判定され、保護ブランチ操作やガード撤去のデッドロックは防止されます。

24時間待たずに即座にロックを解除したい場合は、`abort` サブコマンドを実行してください（`--run-id` 省略時は対象リポジトリ内のすべての `running` 状態を `"aborted"` に更新します）。

```bash
python3 -B ~/.gemini/config/skills/auto-flow/hooks/install_guards.py abort --repo <対象リポジトリパス> [--run-id <run_id>]
```

### ガードの撤去
層1ガードは非実行時には素通りしますが、スキルを削除・移動する前に対象リポジトリからフック設定を撤去する場合は以下を実行してください。

```bash
python3 -B ~/.gemini/config/skills/auto-flow/hooks/install_guards.py uninstall --repo <対象リポジトリパス>
```
