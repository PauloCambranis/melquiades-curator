# Melquiades

A small desktop panel for building NER and relation-extraction training data for BERT from a CSV, TSV, text or JSONL file.
It uses only the Python standard library (Tkinter), so there is nothing else to install.

## Install
You need [uv](https://docs.astral.sh/uv/getting-started/installation/) (or pipx) and access to the repository.

```bash
uv tool install git+<repo-url>         # e.g. git+https://github.com/<user>/melquiades
melquiades                             # start empty
melquiades data.csv                    # open a data file (.csv .tsv .txt .jsonl)
melquiades data.curation.json          # resume a saved session

uv tool upgrade melquiades             # get the latest version
uv tool uninstall melquiades
```

With pipx instead: `pipx install git+<repo-url>`, and `pipx upgrade melquiades` to update.

**Linux:** use the system Python, which uses your distro's Tk with smooth, scalable fonts:
`uv tool install --python /usr/bin/python3 git+<repo-url>`.
uv's own Python only has one fixed-size bitmap font, so text looks rough and zoom does nothing.
If the system Python lacks Tkinter, install it: `sudo apt install python3-tk` (Debian/Ubuntu),
`sudo dnf install python3-tkinter` (Fedora), `sudo pacman -S tk` (Arch).
On Windows and macOS any Python 3.12+ works. With Homebrew's Python on macOS, run `brew install python-tk` first.

## Development
```bash
uv run python -m melquiades              # run from the source folder
uv run pytest                            # tests
```

## Input files
**Open data** reads:
- **CSV / TSV**: needs a header row. The delimiter (`,` `;` tab or `|`) is detected from the header, so Excel's semicolon "CSV" from Spanish-language locales works. You pick the text column and, optionally, an ID column.
- **Plain text (`.txt`)**: one document per non-empty line.
- **JSON Lines (`.jsonl`, `.ndjson`)**: one JSON object per line. Its keys are the columns; non-text values are shown as JSON.
- **Encodings**: UTF-8 (with or without a BOM) first, then Windows-1252 / Latin-1 for older Excel files.

**Importing annotations.** If a JSONL file is in Melquiades' export format, the column dialog offers **Import annotations**. That format is entities with `start`/`end` character offsets and `type`, and relations by `head`/`tail` id. Use it to pick up an earlier export or to correct a model's predictions.
- **Steps**: imported documents open in step 2 (step 3 if they have relations) and are not marked done, unless you tick **Keep their 'done' status**.
- **Variants**: records with `variant_of` become variants of their original.
- **Bidirectional types**: a relation type that appears in both directions for every pair is recreated as bidirectional, and each pair becomes one relation.
- **Mismatches**: entities whose offsets don't match their `text` are skipped and counted in the status bar.
- **Safety**: the export never overwrites the file the documents came from. Its default name is `<name>.curated.jsonl`.

The table can't be `.xlsx`: save it as "CSV UTF-8" first.

## Workflow (per document)
1. **Inspect**: edit the text, then press **Lock text**. Unlocking later deletes that document's annotations.
2. **Entities**: **+ Entity type**, then **Extract** on a type (or press keys 1-9). Select a span and press **Add** or Enter. Overlapping spans are allowed.
3. **Relations**: **+ Relation type**, tick **bidirectional** if needed, then **Extract**. Click a head entity, then a tail entity in the list. Hovering over a row highlights the entity in the text. Esc cancels a pick. Selecting a relation in **Relations in this document** highlights its head and tail and draws an arrow from head to tail (arrowheads at both ends if bidirectional). The arrow runs through the space between lines, and through the left margin when the two entities are on different lines, so it never covers text. Step 3 has wider line spacing to make room for it.
   **Repeated mentions**: an entity that appears more than once is numbered in the lists (`IciA protein #2`). **Link all mentions of the selected relation** copies a relation to every pair of mentions with the same text and type. For example, three `IciA protein` and one `dnaA` give 3 relations. Tick **New relations: link all mentions** to do this automatically each time you record a relation; the setting is remembered.
4. **Finish document** marks it done and moves to the next one. If the document has no entities but mentions text you have marked elsewhere, it asks first (the default answer is No, so pressing Enter or Ctrl+Enter repeatedly can't skip it). Answering No sends you back to step 2.

Entity and relation types are shared across the whole session. **Rename** changes a type everywhere it is used, in every document. Press **Save session** once (`<csv>.curation.json`). After that it autosaves whenever you change documents or steps. Saving also keeps rotating backups next to the session file, at most one every 10 minutes: `<session>.1` is the newest and `<session>.5` the oldest. To restore one, copy it over the session file while the app is closed. Ctrl+S saves, and Alt+Left / Alt+Right navigate between documents. Ctrl+plus / Ctrl+minus / Ctrl+0 (or Ctrl+mouse wheel) zoom, and the zoom level is remembered.

## Variants

A variant is an edited copy of a document, saved as its own training example. A typical use is negating a relation: same entities, no relation.

- **+ Variant** (above the text, at any step) asks for a name, which becomes part of the id (`12345` -> `12345-neg`). It copies the current text and entities. Relations are copied only if you tick **Keep relations**.
- The variant opens in step 1. Edit the text and lock it. Entities move with your edits; an entity whose own text you changed is dropped, and the status bar says which.
- Then steps 2 and 3 as usual. Finishing a variant takes you back to the original, so Ctrl+Enter keeps working through it.
- The tabs above the text switch between the original and its variants. **Delete variant** removes one; the original is never affected.
- Variants are not part of Prev / Next or the random order, and entity hints ignore them.

**For training, keep a variant in the same split as its original** (group by `variant_of`). Otherwise the test set contains near-copies of training sentences.

## Options and info bar (under the text)
- **Random order**: Next / Prev walk a fixed shuffle that is saved in the session, so it survives restarts. The shuffle wraps around, so Next reaches every unfinished document wherever you started, skipping finished ones; Prev does not skip. Turning it off returns to row order.
- **Entity hints** (step 2): text that has been marked as an entity anywhere in the session is underlined in that type's colour wherever it appears again as whole words, and the info line says how it was marked (e.g. `hint: marked as regulated_gene 3x, transcription_regulator 1x`). It is only a visual hint: nothing is added, because the same words often play a different role. Spans already marked in this document are not underlined. The setting is remembered.
- **Vim keys**: normal, insert and visual modes (the setting is remembered).
- The info line shows the character count, the cursor offset, the selection span, and the entity or entities under the cursor.

## Keyboard
| Key | Action |
|---|---|
| Ctrl+Enter | Lock text (step 1), go to Relations (step 2), Finish document (step 3) |
| 1-9 | Pick the entity type (step 2) or relation type (step 3) |
| Enter | Add the selection as an entity (step 2); pick the highlighted entity (step 3 list) |
| Esc | Stop extracting or cancel a half-made relation |
| Alt+Left / Alt+Right | Previous / next document |
| Ctrl+S | Save session |
| Ctrl+plus / minus / 0 | Zoom |

**Vim keys** (when ticked): `h j k l w b e W B E 0 ^ $ gg G f F t T` with counts. `v` starts a visual selection (`o` swaps ends). `d c y` work with any motion, plus `dd cc yy x X D C s S r p P u Ctrl+R i a I A o O`, and `Ctrl+D / Ctrl+U` move half a page. When the text is locked (steps 2-3), editing commands do nothing, digits 1-9 pick types instead of counts, and `v` + motions + Enter adds an entity. Esc leaves insert or visual mode; once nothing is pending, Esc stops extracting.

## Export
- `<name>.jsonl`: one locked document per line, with `text`, char-offset `entities` (`end` exclusive) and directed `relations`. Entity ids (`T1`, `T2`…) are numbered in reading order, per document. Bidirectional relations are written in both directions. Each record also has `tokens` (the same tokens as the BIO file), and each entity has `token_start` / `token_end` into that list (end exclusive; a token the entity only partly covers counts whole). These are word-level tokens, not BERT subwords; for subwords use the character offsets with the tokenizer's `offset_mapping`.
- `<name>.bio.txt` (optional): CoNLL `token<TAB>tag` lines. Where spans overlap, the longer span wins.
- `<name>.annotated.csv` (optional): the original CSV plus `curated_text`, `entities_json`, `relations_json` and `variant_of`. Each variant is an extra row right after its original: a copy of the original row with the variant's id.
- `<name>.gliner.json` (optional): training data for [GLiNER](https://github.com/urchade/GLiNER), including relation models (GLiNER-relex), as one JSON list in the format of GLiNER's training docs.
  - **Records**: each has `tokenized_text`, `ner` as `[first_token, last_token, label]` (**inclusive** end), and `relations` as `[head, tail, label]`, where `head` and `tail` are indices into `ner`.
  - **Label lists**: `ner_labels` and `rel_labels` list every type in the session, so the types absent from a record count as negatives for it.
  - **IDs**: records also carry `id`, and variants carry `variant_of`, so you can keep an abstract and its variants in the same train/test split.
  - **Labels**: underscores become spaces (`transcription regulator`), because GLiNER reads labels as text.
  - **Tokens**: they come from GLiNER's own word splitter, which keeps hyphenated words whole (`PhoP-dependent`), so training matches prediction. Where an entity covers only part of such a word (`CRP` in `CRP-mediated`), the word is split at the entity's edge so the annotation is kept. The export reports how many. GLiNER's default splitter can't find those entities at prediction time, so either pre-split such words or accept the loss.
  - **Span length**: GLiNER ignores entities longer than its `max_width` (often 12 tokens).
- Variants appear in the JSONL right after their original, with `"variant_of": "<original id>"` and `"variant": "<name>"`, and in the BIO file as separate sentences.

The source CSV is never modified.

## Python / Tk (this machine)
The source folder is pinned (`.python-version`) to the system Python, `/usr/bin/python3.14`. That Python uses Arch's `tk` package, which renders fonts with Xft, so they are smooth and scalable. uv's bundled Python also includes Tk, but it can only use one fixed-size bitmap font, which means zoom would have no effect. If `tk` is ever uninstalled, reinstall it with `sudo pacman -S tk`.
