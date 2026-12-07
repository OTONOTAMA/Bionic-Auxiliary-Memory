# Bionic Auxiliary Memory

[English](#english) · [日本語](#日本語)

## English

Bionic Auxiliary Memory keeps selected project knowledge available across chats, handoffs, and context compaction. Save a decision together with its rationale, an important preference, or a verified finding. A later chat in the same project can find the record and read the details it needs.

The project shares its memory. The chat's scratchpad holds temporary operation files. Use [DEV-STATE](https://github.com/OTONOTAMA/DEV-STATE) for the progress and next action of a particular chat.

### Download and set up

Download **bionic-auxiliary-memory-v1.1.0.zip** and **SHA256SUMS.txt** from the [v1.1.0 release](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases/tag/v1.1.0). Use the release ZIP for installation. Check its SHA-256, extract it to a new directory, and verify the extracted files:

```text
python -B -X utf8 build_release.py --verify
```

Use a working Python 3.11+ interpreter. The runtime uses the standard library.

1. Keep `driver/`, `common/`, and `config/` together. Set the memory location in `config/driver.json` using the supplied example.
2. Register the supplied `auxmem` Skill in Bionic and configure the absolute path to the driver.
3. In the target chat, use Bionic's official project reference and the current scratchpad. Check the binding and store status. For a new store, initialize it with authorization, then check that Bionic can read the required policies. [Bionic installation guide](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/README.md#bionic-integration)

> Read the README in the release ZIP. Verify the package and set up the auxmem Skill in this project. Keep any existing memory. Use this chat's official project and scratchpad, and report the store status and the result of reading memory from the actual Bionic chat.

### Operating policy example

Keep these rules in the project instructions Bionic already reads or in the operating document referenced by its start and handoff procedures. Record short shared rules as active, required policies in `auxmem` when you want them included in the project policy read.

```markdown
- At session start, after receiving a handoff, and after compaction, confirm the current project and reload its required policies. Finish retrieving any required text that was omitted from the first response. Report when the project or policy read could not be confirmed.
- Review at confirmed decisions, reusable findings, milestones, and before handoff. Between milestones, review roughly every ten user messages as an agent practice. Save when something new or a correction is worth keeping.
- Look up the topic before saving and update an existing record where it fits. For a tested finding, include the conditions, what was actually verified, and a reference to the report. Keep the report where later chats can open it.
- After a confirmed save, report the title, whether it was created or updated, and why it was worth retaining. Use the current chat's DEV-STATE for task progress and the next action.
```

### Everyday use

Use `@auxmem` to select the Skill explicitly, or describe what you want to do.

- **“Read this project's auxiliary memory.”** Reload required policies at session start, after a handoff, or after context compaction.
- **“Look up our decision about sharing the workspace.”** Search by exact text or substring. Retrieve the full record when you need more than the preview.
- **“Save this finding and its source in auxiliary memory.”** Add a record or update the existing entry for that topic.
- **“Check the status of auxiliary memory.”** Confirm the target store before maintenance or migration.

The Skill guides the agent through the operation and its result. If a save returns an uncertain result, the Skill can retry the same saved request. Check operation in a real Bionic chat separately from isolated regression tests.

### Example: keep a verified finding after a handoff

1. **Record the result before handing off.** An import test confirms that a UTF-8 CSV with Japanese column names loads successfully. Keep the test report in a project folder that will still be available later. Ask, “@auxmem Save the CSV import result and where to find the test report.”
2. **Save the conditions and check the record.** Bionic uses the current project's official reference and this chat's scratchpad. It saves the tested encoding, the result, and the report reference, then reads the record back. The scratchpad holds the files used for the operation. The project store holds the record other chats can retrieve.
3. **Read it when the next chat needs it.** After a handoff, read the required project policies. In a chat in the same project, ask, “@auxmem Find the result for CSVs with Japanese column names.” Open the saved report if the next decision depends on the test conditions.

At milestones and roughly every ten user messages, the Bionic agent can review what is worth keeping. Add an entry or revise one when the review finds something new.

### Storage, upgrades, and license

Choose an accessible memory folder. Individual jobs use the current chat's scratchpad. Concurrent writes to the same cloud-synced store from several PCs are outside the validated workflow.

v1.1.0 ships the shared v1.1 r2 runtime, Bionic driver and Skill, configuration examples, and isolated tests. If you already use v0.7, keep the existing data and plan a separate migration for records you want to retain. [v0.7 release](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases/tag/v0.7)

[Installation and checks](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/README.md) · [Skill reference](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/skill/SKILL.md) · [MIT license](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/LICENSE)

## 日本語

Bionicの補助記憶は、チャットをまたいでも、引き継ぎやコンテキスト圧縮を挟んでも、必要な情報を読み返せるようにする機能です。プロジェクトで決めたこととその理由、作業上の好み、確認できた知見を残し、後から同じプロジェクトのチャットで探せます。

記憶は**プロジェクト単位で共有**します。操作に使う一時ファイルは、各チャットの作業領域（scratchpad）に置きます。そのチャットの進捗と再開位置は[DEV-STATE](https://github.com/OTONOTAMA/DEV-STATE)で管理します。

### ダウンロードと導入

[v1.1.0のリリース](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases/tag/v1.1.0)から **bionic-auxiliary-memory-v1.1.0.zip** と **SHA256SUMS.txt** を取得します。導入にはリリース添付のZIPを使います。SHA-256を照合して新しいフォルダーへ展開し、そのフォルダーで配布ファイルの整合性を確認します。

```text
python -B -X utf8 build_release.py --verify
```

Python 3.11以上が必要です。pipで追加のライブラリを入れる必要はありません。

1. `driver/`、`common/`、`config/`を一緒に配置します。同梱の設定例を使い、`config/driver.json`に記憶の保存先を指定します。
2. Bionicに同梱の`auxmem`スキルを登録し、ドライバーの絶対パスを設定します。
3. 対象チャットの正式なプロジェクト情報と、現在の作業領域を使って記憶の状態を確認します。新規導入では許可された範囲で初期化し、必須の方針を読み込めることを確かめます。 [Bionic向け導入ガイド](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/README.md#bionic-integration)

> 配布ZIP内のREADMEを読んで、このプロジェクトに補助記憶を導入して。配布物を検証し、このチャットの正式なプロジェクト情報と作業領域を使って。既存の記憶があれば保持し、記憶の状態と、実際にBionicのチャットから読み込めたかを報告して。

### 運用ポリシーの設定例

Bionicが普段読むプロジェクト指示、または開始・引き継ぎ手順から参照する運用文書に置きます。プロジェクトのチャットで読み返す短い共通方針は、`auxmem` に有効な必須方針として登録できます。

```markdown
- セッション開始時、引き継ぎを受けた直後、コンテキスト圧縮後に、現在のプロジェクトを確認し、必須方針を再読する。省略された必須本文は続きも取得する。所属や読込結果を確認できなかったときはその旨を報告する。
- 決定が確定したとき、再利用できる知見が得られたとき、工程の区切り、引き継ぎの前に記録漏れを点検する。普段はユーザー発言およそ10回を目安にAIが点検する。新情報や訂正があるときに保存する。
- 保存前に同じ話題を検索し、既存の記録で扱えるなら更新する。検証結果には、条件、実際に確認した範囲、報告書への参照先を付ける。報告書は後のチャットでも開ける場所に置く。
- 保存を確認したら、記録の題名、新規作成か更新か、残した理由を報告する。そのチャットの進捗と次にやることはDEV-STATEで管理する。
```

### 普段の使い方

スキルを明示して呼ぶときは `@auxmem` を使えます。普段は、次のようにやりたいことを伝えます。

- **「このプロジェクトの補助記憶を読み込んで」**。作業開始時、引き継ぎ後、コンテキスト圧縮後に、必須の方針を読み返します。
- **「作業フォルダーの共有方法を決めたときの記憶を探して」**。語句の完全一致・部分一致で探し、必要なら本文を読み出します。
- **「この調査結果と出典を補助記憶に残して」**。既存の記録を更新するか、新しい記録を作ります。
- **「補助記憶の状態を確認して」**。保守や移行の前に、対象の記憶とその状態を確認します。

保存結果が不明なときは、保存済みの同じ要求を使って再試行できます。隔離テストの結果と、実際にBionicのチャットで読み書きできた結果は分けて確認します。

### 運用例　検証結果を引き継ぎ後に読み返す

1. **引き継ぎ前に、後でも使う結果を残す。** UTF-8のCSVで日本語の列名を読み込めることを確認したとします。試験報告は後から開けるプロジェクト内の場所に置き、「@auxmem 日本語の列名を確認できた条件と、試験報告の参照先を補助記憶に残して」と依頼します。
2. **保存した記録を読み戻す。** Bionicは正式なプロジェクト情報と、このチャットの作業領域を使います。確認した文字コード、試験結果、報告書の参照先を保存し、読み戻して確かめます。操作に使う一時ファイルはチャットの作業領域に置き、別チャットでも読む記録はプロジェクトの記憶に残します。
3. **必要になったチャットで探す。** 引き継ぎ後は、まず必須の方針を読み返します。同じプロジェクトのチャットで「@auxmem CSVの日本語の列名を確認したときの記録を探して」と依頼します。条件が次の判断に関わる場合は、記憶にある参照先から試験報告を開きます。

工程の区切りや、ユーザー発言がおよそ10回進んだときにも、AIが記録漏れを点検します。新しい情報や訂正が見つかった場合に記録します。

### 保存先・旧版からの移行・ライセンス

記憶は選んだフォルダーに保存します。同期フォルダーも読み書きできれば使えます。複数PCが同じ記憶を同時に更新する運用は未検証です。

v1.1.0には共通ランタイムv1.1 r2、Bionic用のドライバーとスキル、設定例、隔離テストが入っています。v0.7から引き継ぎたい記録がある場合は、旧データを保持し、移行と確認を別の工程で行います。 [v0.7のリリース](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/releases/tag/v0.7)

[導入と検証の手順](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/README.md) · [スキルの操作リファレンス](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/portable-v1.1/skill/SKILL.md) · [MITライセンス](https://github.com/OTONOTAMA/Bionic-Auxiliary-Memory/blob/v1.1.0/LICENSE)
