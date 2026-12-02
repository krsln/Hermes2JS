# Usage

> CFG – Control Flow Graph  
> IR – Intermediate Representation

## Prep | get index.android.bundle

- get apk & decompile → use https://www.decompiler.com/
- get bundle file → / resources / assets / index.android.bundle & download the file :p

## Step—1 Disassemble

```shell
file apps/testy/96/index.android.bundle
# index.android.bundle: Hermes JavaScript bytecode, version 96
file apps/testy/98/index.android.bundle
# index.android.bundle: Hermes JavaScript bytecode, version 98
file apps/testy/99/index.android.bundle
# index.android.bundle: Hermes JavaScript bytecode, version 99
 
# hermes-dec
# 96 & 98
#python vendor/hermes-dec/src/hermes_dec/parsers/hbc_file_parser.py apps/testy/96/index.android.bundle 
#python vendor/hermes-dec/src/hermes_dec/decompilation/hbc_decompiler.py apps/testy/96/index.android.bundle apps/testy/96/output/output.js
python vendor/hermes-dec/src/hermes_dec/disassembly/hbc_disassembler.py apps/testy/96/index.android.bundle apps/testy/96/output/output.hasm
python vendor/hermes-dec/src/hermes_dec/disassembly/hbc_disassembler.py apps/testy/98/index.android.bundle apps/testy/98/output/output.hasm
python vendor/hermes-dec/src/hermes_dec/disassembly/hbc_disassembler.py apps/testy/99/index.android.bundle apps/testy/99/output/output.hasm

# hermes-disassembler
# 96 & 98 & 99
python scripts/run-hermes-disassembler.py apps/testy/96/index.android.bundle apps/testy/96/output/disassembler-output.hasm
python scripts/run-hermes-disassembler.py apps/testy/98/index.android.bundle apps/testy/98/output/disassembler-output.hasm
python scripts/run-hermes-disassembler.py apps/testy/99/index.android.bundle apps/testy/99/output/disassembler-output.hasm
```

## Step—2 Split

Splits `output.hasm` into one file per function, using the
`===============` separator lines the disassembler emits between functions.

```shell
python scripts/split_output_file.py -i <input.hasm> -o <output_dir> [options]
# With manifest + INFO logging
python scripts/split_output_file.py -i apps/testy/output/output.hasm -o sections --manifest sections/manifest.json -v
# Dry run first, to check section count/naming before writing anything
python scripts/split_output_file.py -i apps/testy/output/output.hasm -o sections --dry-run -v

# Basic split
python scripts/split_output_file.py -i apps/testy/96/output/output.hasm -o apps/testy/96/output/sections
python scripts/split_output_file.py -i apps/testy/96/output/disassembler-output.hasm -o apps/testy/96/output/sections
# Total sections: 15247
python scripts/split_output_file.py -i apps/testy/98/output/output.hasm -o apps/testy/98/output/sections
python scripts/split_output_file.py -i apps/testy/98/output/disassembler-output.hasm -o apps/testy/98/output/sections
# Total sections: 14267
python scripts/split_output_file.py -i apps/testy/99/output/disassembler-output.hasm -o apps/testy/99/output/sections

```

## Step—3 Copy sections to fixtures

```shell
# 96 section_15042-15216
cp apps/testy/96/output/sections/function_{15042..15216}_*.hasm apps/demo/fixtures/96/sections/

# 98 section_9446-9542
cp apps/testy/98/output/sections/function_{9446..9542}_*.hasm apps/demo/fixtures/98/sections/
cp apps/testy/98/output/sections/function_{12469..12489}_*.hasm apps/demo/fixtures/98/sections/
cp apps/testy/98/output/sections/function_{13737..13746}_*.hasm apps/demo/fixtures/98/sections/

# 99 section_10366..10462
cp apps/testy/99/output/sections/function_{10366..10462}_*.hasm apps/demo/fixtures/99/sections/

```

## Step—4 Decompile

Converts each discovered `section_<n>.hasm` into a corresponding `section_<n>.js`.

```shell
python scripts/decompile_sections.py -i <sections_dir> -o <results_dir> [options]

python scripts/decompile_sections.py -i ./apps/testy/96/output/sections/ -o ./apps/testy/96/output/results/
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/

## options
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --log-level WARNING
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --no-verbose
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --no-raw
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --strict
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --start 100 --end 1000
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --log-level DEBUG
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --log-level WARNING --no-verbose
python scripts/decompile_sections.py -i ./apps/testy/output/sections/ -o ./apps/testy/output/results/ --start 1 --end 9 --report ./apps/testy/output/run_report.json -v
```

# Testy

```shell
tree -I '__pycache__|__init__.py' hermes_decompiler

# diff | working branch
git diff main...feature/from-2026-12-01 > ~/Downloads/hermes2js.diff

# ———— fixtures 96—————————————————————————————————————————————————————————
python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/focused -o ./apps/demo/fixtures/96/results
python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/focused -o ./apps/demo/fixtures/96/results --log-level DEBUG

python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/sections -o ./apps/demo/fixtures/96/results

python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/sections -o ./apps/demo/fixtures/96/results --log-level DEBUG
python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/sections -o ./apps/demo/fixtures/96/results --log-level WARNING

python scripts/decompile_sections.py -i ./apps/demo/fixtures/96/sections -o ./apps/demo/fixtures/96/results --no-verbose

# ———— fixtures 98—————————————————————————————————————————————————————————
python scripts/decompile_sections.py -i ./apps/demo/fixtures/98/focused -o ./apps/demo/fixtures/98/results
python scripts/decompile_sections.py -i ./apps/demo/fixtures/98/focused -o ./apps/demo/fixtures/98/results --log-level DEBUG

python scripts/decompile_sections.py -i ./apps/demo/fixtures/98/sections -o ./apps/demo/fixtures/98/results
# WARNING 6
python scripts/decompile_sections.py -i ./apps/demo/fixtures/98/sections -o ./apps/demo/fixtures/98/results --no-verbose

# ———— whole sections ———————————————————————————————————————————————————
## 96
python scripts/decompile_sections.py -i ./apps/testy/96/output/sections/ -o ./apps/testy/96/output/results/
python scripts/decompile_sections.py -i ./apps/testy/96/output/sections/ -o ./apps/testy/96/output/results/ --log-level WARNING
# WARNING  | 63
## 98
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/
python scripts/decompile_sections.py -i ./apps/testy/98/output/sections/ -o ./apps/testy/98/output/results/ --log-level WARNING
# WARNING  | 63
## 99
python scripts/decompile_sections.py -i ./apps/testy/99/output/sections/ -o ./apps/testy/99/output/results/
python scripts/decompile_sections.py -i ./apps/testy/99/output/sections/ -o ./apps/testy/99/output/results/ --log-level WARNING
# WARNING  | 78 - then :: Failed to convert /Users/mehmet/Documents/GitHub/Hermes2JS/apps/testy/99/output/sections/function_14839__anon_2__openAuthSessionPolyfillAsync.hasm
```
 

 