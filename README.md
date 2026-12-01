# Bionic Auxiliary Memory

[English](#english) | [日本語](#日本語)

## English

Project-shared auxiliary memory for Bionic agents. Keep reusable decisions, preferences and verified findings searchable across chats. DEV_STATE tracks each chat's work progress separately.

**Latest release: v1.1.0.** It ships the shared v1.1 r2 core, a Bionic host integration, templates and isolated regression tests. It supports literal search, paged retrieval and exact retry of saved requests. Use a verified Python interpreter; the runtime uses the standard library.

1. Download the v1.1.0 ZIP and SHA256SUMS.txt from [Releases](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases).
2. Check the ZIP checksum and extract it to a new directory.
3. Follow the [installation and verification guide](portable-v1.1/README.md) to register the current project and verify bootstrap.

The previous v0.7 release remains available. Existing records require a separate migration plan. This package contains no production memory stores or project bindings. MIT licensed.

## 日本語

Bionic向けのプロジェクト共有補助記憶です。決定、好み、検証済みの知見などをチャット間で検索・取得できます。個々のチャットの進捗や再開位置はDEV_STATEで管理します。

**最新版はv1.1.0です。** 共通コアv1.1 r2とBionic向け連携、設定例、隔離試験を同梱します。文字列検索、本文の分割取得、保存要求の同一内容での再試行に対応します。

1. [Releases](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases) からv1.1.0のZIPとSHA256SUMS.txtを取得します。
2. ZIPのSHA-256を照合し、新しいフォルダへ展開します。
3. [導入と検証の手順](portable-v1.1/README.md) に沿って、対象プロジェクトを設定し、補助記憶の初期読込を確認します。

旧版 v0.7 の公開は継続します。既存記憶の移行は別工程です。本番の記憶データやプロジェクト設定は同梱していません。MITライセンスです。
