# Findings

Open decompiler findings and the measurements that track them. Resolved findings are in
[`FINDINGS-archive.md`](FINDINGS-archive.md).

Examples are written `<bundle>/<function id>`; 96 and 98 are the two test bundles. Every finding has
an id (`F-n`), a status, an example function, a one-sentence symptom and, once fixed, the test that
guards it. Commit messages and tests refer to findings by id.

How to update:

1. Measure first (see [Measurements](#measurements)); add a row.
2. A finding that is still open stays here; a fixed one moves to `FINDINGS-archive.md` as a full
   entry (symptom, cause, fix, test, numbers) and is deleted from this file.
3. New findings take the next free id: the highest id in either file plus one (an open entry can be higher than the archive's last id).

## Measurements

Tools are in `scripts/audit/` (see its `readme.md`). Both bundles are decompiled in full for every
row; a row is only added when all of its columns were measured on the same tree.

| Date | Change | goto 96 | goto 98 | pathdefs 96 | pathdefs 98 | Tests |
|------|--------|---------|---------|-------------|-------------|-------|
| 2026-10-16 | start of the round (`29c4aff`) | 417 | 413 | 461 | 699 | 954 passed |
| 2026-11-10 | after F-239 (generator/async `catch` that re-enters the dispatch with a constant state) | 102 | 85 | n/a | n/a | 1175 passed |
| 2026-11-10 | after F-240 (generator `yield` with the resume constant after the value; branch fall-through bridge) | 102 | 82 | n/a | n/a | 1176 passed |
| 2026-11-10 | after F-241 (`yield [k, v]`: element stores stay in front of the suspend) | 102 | 81 | n/a | n/a | 1177 passed |
| 2026-11-10 | after F-242 (suspend block without a leading constant load) | 102 | 81 | n/a | n/a | 1178 passed |
| 2026-11-11 | after F-243 (generator/async function with no suspend site) | 102 | 81 | n/a | n/a | 1179 passed |
| 2026-11-11 | after F-244 (a reloaded register is not a `case` subject) | 96 | 79 | n/a | n/a | 1180 passed |
| 2026-11-11 | after F-245 (sibling loop exits onto one block, last retry rung) | 96 | 77 | n/a | n/a | 1181 passed |
| 2026-11-11 | after F-246 (terminal tail behind the closing return, rung 10) | 94 | 72 | n/a | n/a | 1182 passed |
| 2026-11-12 | after F-247 (copy of a tail no longer reads the other path's register) | 94 | 72 | n/a | n/a | 1183 passed |
| 2026-11-12 | after F-219 (StringSwitchImm table read from the bundle; switch merge fixes) | 91 | 64 | n/a | n/a | 1186 passed |
| 2026-11-12 | after F-248 (destructuring with a default on a later element) | 91 | 63 | n/a | n/a | 1187 passed |
| 2026-11-12 | after F-249 (switch arm ending in its own `jmp` to the same place) | 89 | 60 | n/a | n/a | 1188 passed |
| 2026-11-13 | after F-250 (try's jump into a following `switch`) | 89 | 59 | n/a | n/a | 1189 passed |
| 2026-11-13 | after F-251 (for-of whose handler covers only the body, or none) | 89 | 59 | n/a | n/a | 1191 passed |
| 2026-11-14 | after F-207 (`try` built inside the guard `if` whose setup precedes the range) | 89 | 59 | n/a | n/a | 1193 passed |
| 2026-11-14 | after F-252 (value diamond with one call folded into an `&&` chain) | 89 | 58 | n/a | n/a | 1195 passed |
| 2026-11-14 | after F-253 (`if (A) { if (B) goto NEXT; X }` folded on a last ladder rung) | 89 | 58 | n/a | n/a | 1196 passed |
| 2026-11-14 | after F-254 (crossed fold with a constant for the join, in a function with handlers) | 87 | 57 | n/a | n/a | 1197 passed |
| 2026-11-14 | after F-255 (setup fold in functions whose handlers guard only a later range; repair default from the sibling arm) | 81 | 56 | n/a | n/a | 1198 passed |
| 2026-11-15 | after F-256 (END's constant written after the test's other writes of its register) | 80 | 56 | n/a | n/a | 1199 passed |
| 2026-11-15 | after F-257 (copied tail region keeps its readers wired) | 80 | 56 | n/a | n/a | 1201 passed |
| 2026-11-15 | after F-258 (a register test the way in decided is skipped) | 79 | 54 | n/a | n/a | 1203 passed |
| 2026-11-15 | after F-259 (a receiver copy no longer stops the fold) | 77 | 52 | n/a | n/a | 1204 passed |
| 2026-11-15 | after F-260 (a copy only the second test reads folds) | 76 | 52 | n/a | n/a | 1205 passed |
| 2026-11-16 | after F-261 (a copy the next test overwrites folds) | 70 | 51 | n/a | n/a | 1206 passed |
| 2026-11-16 | after F-262 (an `await` whose return arm holds cleanup folds) | 69 | 51 | n/a | n/a | 1207 passed |
| 2026-11-16 | after F-264 (a dead copy cycle folds; an arm with a stripped guard keeps its tail) | 67 | 51 | n/a | n/a | 1209 passed |
| 2026-11-16 | after F-265 (a parameter copy a loop rewrites reads as the register) | 67 | 51 | n/a | n/a | 1210 passed |
| 2026-11-16 | after F-266 (a several-block exit body of a loop moves into it) | 62 | 50 | n/a | n/a | 1211 passed |
| 2026-11-16 | after F-267 (a later `for-of`'s handler no longer blocks the constant edge copy) | 61 | 50 | n/a | n/a | 1212 passed |
| 2026-11-17 | after F-268 (a suspend's `Ret` is not a handler) | 60 | 50 | n/a | n/a | 1213 passed |
| 2026-11-17 | after F-269 (an `if` condition reads at its source block) | 60 | 50 | n/a | n/a | 1214 passed |
| 2026-11-17 | after F-270 (loop update reads the induction register) | 60 | 50 | n/a | n/a | 1215 passed |
| 2026-11-17 | after F-272 (object element with `...rest` in an array pattern) | 60 | 49 | n/a | n/a | 1216 passed |
| 2026-11-17 | after F-273 (a crossed test keeps its call as `(rN = f(x))`) | 58 | 48 | n/a | n/a | 1217 passed |
| 2026-11-18 | after F-274 (a `finally` whose handler copy branches, and its copy after the `try`) | 57 | 48 | n/a | n/a | 1219 passed |
| 2026-11-18 | after F-275 (a crossed `\|\|` whose setup is overwritten by a dead copy) | 56 | 48 | n/a | n/a | 1220 passed |
| 2026-11-18 | after F-277 (an early-return tail behind the closing return, in a function with a `try`) | 55 | 48 | n/a | n/a | 1221 passed |
| 2026-11-18 | after F-278 (array-pattern defaults whose cleanup handler jumps by `JmpLong`) | 55 | 47 | n/a | n/a | 1222 passed |
| 2026-11-18 | after F-279 (an object-pattern element whose leaves are also kept in registers) | 55 | 46 | n/a | n/a | 1223 passed |
| 2026-11-18 | after F-280 (a loop whose latch test sits inside an `if` is no `do { } while`) | 55 | 46 | n/a | n/a | 1224 passed |
| 2026-11-19 | after F-281 (an `\|\|` over copies dead in a try function; a copy-only loop test's break) | 54 | 46 | n/a | n/a | 1226 passed |
| 2026-11-19 | after F-282 (the retry with the fewest `goto`s replaces the first attempt) | 54 | 46 | n/a | n/a | 1227 passed |
| 2026-11-19 | after F-283 (a crossed `\|\|` of tag tests inside a loop) | 54 | 44 | n/a | n/a | 1228 passed |
| 2026-11-19 | after F-284 (a crossed `&&` whose setup copy is already substituted) | 52 | 44 | n/a | n/a | 1230 passed |
| 2026-11-19 | after F-285 (an `if` arm's jump to the following `if` holding a synthetic block) | 50 | 44 | n/a | n/a | 1231 passed |
| 2026-11-19 | after F-286 (a crossed test that repeats the copies the path already made) | 49 | 43 | n/a | n/a | 1232 passed |
| 2026-11-20 | after F-288 (a shared throw exit keeps the original for the earlier jumper) | 49 | 42 | n/a | n/a | 1233 passed |
| 2026-11-20 | after F-289 (constant edge threaded past a lone register test, rung 12) | 48 | 42 | n/a | n/a | 1234 passed |
| 2026-11-20 | after F-291 (a shared tail that only returns, throws or continues is copied for its jumpers, rung 13) | 47 | 41 | n/a | n/a | 1236 passed |
| 2026-11-21 | after F-293 (arms that `break` still form an `if`; no `continue` into a latch that prints statements) | 47 | 40 | n/a | n/a | 1237 passed |
| 2026-11-21 | after F-294 (tail copy on rung 1's layout, rung 14) | 47 | 39 | n/a | n/a | 1238 passed |
| 2026-11-21 | after F-296 (edge threading through a constant register and a lone `return`) | 47 | 38 | n/a | n/a | 1239 passed |
| 2026-11-21 | after F-297 (a copy both exits overwrite folds into a crossed test) | 45 | 37 | n/a | n/a | 1240 passed |
| 2026-11-21 | after F-298 (the join behind a jump-table `switch` whose `default:` throws) | 43 | 36 | n/a | n/a | 1242 passed |
| 2026-11-21 | after F-299 (an inner `for` keeps the register the enclosing loop tests) | 43 | 36 | n/a | n/a | 1243 passed |
| 2026-11-21 | after F-300 (`continue` stubs behind a shared tail: rung 15) | 42 | 35 | n/a | n/a | 1245 passed |
| 2026-11-22 | after F-301 (labeled blocks for the jumps no rung structures) | 15 | 11 | n/a | n/a | 1248 passed |
| 2026-11-22 | after F-302 (a labeled block may close in front of an `if` whose test block is not printed) | 11 | 7 | n/a | n/a | 1249 passed |
| 2026-11-22 | after F-303 (a branch to a second copy of the back edge is a `continue`) | 10 | 6 | n/a | n/a | 1251 passed |
| 2026-11-22 | after F-305 (a property name that is not an identifier prints in brackets) | 10 | 6 | n/a | n/a | 1260 passed |
| 2026-11-22 | after F-306 (a function named like a reserved word gets an underscore) | 10 | 6 | n/a | n/a | 1276 passed |
| 2026-11-22 | after F-308 (a folded chain no longer rewrites an assignment's store target) | 10 | 6 | n/a | n/a | 1278 passed |
| 2026-11-22 | after F-309 (Hermes' `empty` value prints as `undefined /* empty */`) | 10 | 6 | n/a | n/a | 1280 passed |
| 2026-11-22 | after F-310 (the class table forgets a register that is overwritten) | 10 | 6 | n/a | n/a | 1282 passed |
| 2026-11-22 | after F-311 (a resumed value read by an inlined consumer keeps its binding) | 10 | 6 | n/a | n/a | 1284 passed |
| 2026-11-22 | after F-313 (a `yield` in a `for (... of ...)` folds although its return arm closes the iterators) | 10 | 6 | n/a | n/a | 1286 passed |
| 2026-11-23 | after F-315 (a resumed value copied into an object literal keeps its binding; the placeholder carries its resume address) | 10 | 6 | n/a | n/a | 1288 passed |
| 2026-11-23 | after F-317 (the loop and dominator analyses are redone after a value-condition fold removes blocks) | 6 | 6 | n/a | n/a | 1290 passed |
| 2026-11-23 | after F-319 (render time: the repair pass asks an index instead of scanning the function; output identical) | 6 | 6 | n/a | n/a | 1291 passed; render time 96 / 98: 202 s / 703 s before (default options, 2 cores), 116 s / 259 s after (`--no-verbose`, so not like for like) |
| 2026-11-23 | after F-318 (the body of a `while (true) { try {} catch {} }` stays in the loop and leaves it by `break`) | 4 | 6 | n/a | n/a | 1293 passed |
| 2026-11-23 | after F-314 (a jump from one arm of an `if` onto the first block of the other prints as a labeled block, last rung) | 3 | 4 | n/a | n/a | 1295 passed |
| 2026-11-24 | after F-314 remainder (a jump onto one arm of a later sibling `if` prints as a labeled block, last rung) | 1 | 4 | n/a | n/a | 1297 passed |
| 2026-11-24 | after F-321 (a jump table whose default is the code behind the switch: the switch is followed by that code) | 1 | 2 | n/a | n/a | 1299 passed |
| 2026-11-24 | after F-322 (a jump into the middle of an arm of an `if`, last rung) | 1 | 1 | n/a | n/a | 1301 passed |
| 2026-11-24 | after F-320 (first part: caches in `ConditionalExpressionRegionPass`; output identical to the row above) | 1 | 1 | n/a | n/a | 1303 passed |
| 2026-11-24 | after F-323 (`return await` inside a `try` loses its second suspend) | 1 | 1 | n/a | n/a | 1305 passed |
| 2026-11-24 | after F-324 (`finally` copies after an await: the swapped entry guard and the two identical arms fold) | 1 | 1 | n/a | n/a | 1307 passed |
| 2026-11-24 | after F-325 (`yield` in a `try` whose `finally` is copied onto the return and throw paths: the guard stays, the yield folds; no `await yield` left in 96/98) | 1 | 1 | n/a | n/a | 1310 passed |
| 2026-11-25 | after F-326 (a `for-of` inside another loop's body: the `try` goes to the deepest loop, the done test that continues the outer loop is dropped; `GetIterator` files 96: 11 -> 9, 98: 58 -> 56) | 1 | 1 | n/a | n/a | 1313 passed |
| 2026-11-25 | after F-327 (a `for-of` with no handler whose done test stays in the body as `continue outer`; `GetIterator` files 96: 9 -> 7, 98: 56 -> 56) | 1 | 1 | n/a | n/a | 1315 passed |
| 2026-11-25 | after F-328 (two `for-of` in `if` arms inside a loop with a latch: the `try` starts at the jump-back block; `GetIterator` files 96: 7 -> 3, 98: 56 -> 52) | 1 | 1 | n/a | n/a | 1318 passed |
| 2026-11-25 | after F-329 (a `for-of` closed through a scratch copy before a `return`: copy and `GetIterator` setup go; `GetIterator` files 96: 3, 98: 52 -> 35) | 1 | 1 | n/a | n/a | 1320 passed |
| 2026-11-25 | after F-330 (one-element array destructuring with a shared `undefined` load; reads of the element follow the target; `GetIterator` files 98: 35 -> 31, 96: 3) | 1 | 1 | n/a | n/a | 1323 passed |
| 2026-11-25 | after F-331 (destructuring whose moved environment creation overwrites the source register; `GetIterator` files 98: 31 -> 24, 96: 3) | 1 | 1 | n/a | n/a | 1325 passed |
| 2026-11-26 | after F-332 (destructuring whose slot element's scratch register is a later element's target; `GetIterator` files 98: 24 -> 21, 96: 3) | 1 | 1 | n/a | n/a | 1327 passed |
| 2026-11-26 | after F-333 (a `break` out of a `for-of` leaves no iterator copy; `GetIterator` files 98: 21 -> 19, 96: 3) | 1 | 1 | n/a | n/a | 1329 passed |
| 2026-11-26 | after F-334 (a `return` out of a `for-of` through a copy whose register is reused for the value; `GetIterator` files 98: 19 -> 18, 96: 3) | 1 | 1 | n/a | n/a | 1331 passed |
| 2026-11-26 | after F-335 (array destructuring with leading holes and the source copied first; `GetIterator` files 98: 18 -> 17, 96: 3) | 1 | 1 | n/a | n/a | 1333 passed |
| 2026-11-26 | after F-336 (destructuring into the slots of a `createEnvironment()` environment; a later slot element's register is no longer restored from the first slot; `GetIterator` files 98: 17 -> 16, 96: 3) | 1 | 1 | n/a | n/a | 1335 passed |
| 2026-11-26 | after F-337 (array destructuring whose targets are copied once at the end; `GetIterator` files 98: 16 -> 14, 96: 3) | 1 | 1 | n/a | n/a | 1337 passed |
| 2026-11-26 | after F-338 (loop-exit arm of several blocks that rejoins the merge becomes the `if` body with a `break`; the loop-counter renaming sees `if` tests; `GetIterator` files 98: 14 -> 12, 96: 3 -> 1; files with labels 96: 36 -> 33, 98: 30 -> 28) | 1 | 1 | n/a | n/a | 1341 passed |
| 2026-11-26 | after F-339 (a jump-only `continue` block no longer stops the descent to an inner loop's range; `GetIterator` files 98: 12 -> 11, 96: 1) | 1 | 1 | n/a | n/a | 1343 passed |
| 2026-11-26 | after F-340 (leading hole whose check result is copied into the shared flag register; `GetIterator` files 98: 11 -> 10, 96: 1) | 1 | 1 | n/a | n/a | 1345 passed |
| 2026-11-27 | after F-341 (copy of a join value read after the join register was reused; `GetIterator` files 96: 1 -> 0, 98: 10) | 1 | 1 | n/a | n/a | 1347 passed |
| 2026-11-27 | after F-342 (member base that holds `null` on some paths into a join; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1349 passed |
| 2026-11-27 | after F-343 (`console.log` read that is passed on keeps its register; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1351 passed |
| 2026-11-27 | after F-344 (dead destructuring cleanup `Catch` printed after the `return`; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1353 passed |
| 2026-11-27 | after F-345 (`CreateThisForNew` placeholder and its copy before a `throw`; 96 and 98 `GetIterator` files unchanged) | 1 | 1 | n/a | n/a | 1355 passed |
| 2026-11-27 | after F-346 (`null` written in an `if` arm and read by the next condition; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1357 passed |
| 2026-11-27 | after F-347 (copy of a parameter that the loop rewrites; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1359 passed |
| 2026-11-27 | after F-348 (loop-top reads pin the later write; 96: 7 files, 98: 6 files changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1361 passed |
| 2026-11-28 | after F-349 (`null` met by two jumps; only 98/2044 changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1364 passed |
| 2026-11-28 | after F-350 (`null` on one arm of a three-path join; 96: 6 files, 98: 8 files changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1366 passed |
| 2026-11-28 | after F-351 (a parameter's `null` default read after the join; 96/998, 98/3523 fixed, 98/5072 noisier; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1368 passed |
| 2026-11-28 | after F-352 (branch tests read the merged `null` register; 96: 2 files, 98: 3 files changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1370 passed |
| 2026-11-28 | after F-353 (member-read default `null` read after the join; 96: 4 files, 98: 10 files changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1372 passed |
| 2026-11-28 | after F-354 (default `null` of the tested register; 96: 4 files, 98: 7 files changed; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1374 passed |
| 2026-11-28 | after F-355 (`null` written by a catch handler; 96: 2 files changed (6826, 6880), 98: 0; `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1377 passed |
| 2026-11-28 | after F-356 (member base is a node of its own; 96: 13 files, 98: 30 files changed; `goto` 1/1, `GetIterator` files 96: 0, 98: 10; `node --check` over all 29464 non-raw files: 165 fail, 163 of them `#private` fields outside their class, 2 the F-304 `goto`s) | 1 | 1 | n/a | n/a | 1379 passed |
| 2026-11-28 | after F-357 (guard before a `for` reads the moved initializer; 96: 15 files, 98: 6 files changed, unassigned-register scan 41 -> 35 files; `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1380 passed |
| 2026-11-28 | after F-359 (`switch` discriminant and for-of iterable follow the induction rename; 96: 4 files, 98: 2 files changed (2111, 2112, 2615, 2616 / 2642, 2643); `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1381 passed |
| 2026-11-29 | after F-360 (`return rN` in a handler reads the literal written once; 96: 4 files changed (2146, 2650, 7599, 8499), 98: 0; `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1382 passed |
| 2026-11-29 | after F-361 (`Mov r4, r3` before an if/else that writes `r3` is no reader of the join; 96: 5 files, 98: 2 files changed, the rest are dead writes gone/added; `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1383 passed |
| 2026-11-29 | after F-362 (`LoadConstZero` inlined as a call argument unless a loop counts from it; 96: 428 files, 98: 367 files changed (`r1 = 0; f(r1)` -> `f(0)`), unassigned-register scan 26 -> 25 files; `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1384 passed |
| 2026-11-29 | after F-363 (multi-block iterator cleanup with no handler entry dropped with the pattern; 96: 0, 98: 1 file changed (8587); `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1385 passed |
| 2026-11-29 | after F-364 (two dead cleanup `Catch` blocks that meet are dropped together; 96: 0, 98: 1 file changed (13555); `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1386 passed |
| 2026-11-29 | after F-365 (dead `CreateThisForNew` placeholder whose name was only read before it; 96: 1 file (7621), 98: 1 file (5649); `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1387 passed |
| 2026-11-29 | after F-366 (copy of a loop temporary read after the loop; 96: 0, 98: 1 file (5415); `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1388 passed |
| 2026-11-29 | after F-367 (for-in completion copy read by the body stays; 96: 1 file (5001), 98: 0; `goto` 1/1, `GetIterator` files 96: 0, 98: 10) | 1 | 1 | n/a | n/a | 1389 passed |
| 2026-11-29 | after F-367, unassigned-register scan (`undef_scan.py`, non-raw): 96: 0 files; 98: 20 hits, all destructuring targets (`[r5, __environment__[0]] = ...`, `[r39, ...] = r16`) or a string (`"r16"`); `goto` 1/1, `GetIterator` files 96: 0, 98: 10 | 1 | 1 | n/a | n/a | 1389 passed |
| 2026-11-30 | after F-369 (nested `if` without `else` merged into one condition; 96: 20 files, 98: 32; `node --check` only the old `#private` failure; `goto` 1/1) | 1 | 1 | n/a | n/a | 1390 passed |
| 2026-11-30 | after F-370 (chain copy keeps its register after an operand is rewritten; Mov copies meeting at a join keep the register; 96: 74 files, 98: 111; `node --check` no new failure; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1391 passed |
| 2026-11-30 | after F-371 (`"" + r` chain tail read by an `Add` keeps the register; 96: 1 file (841), 98: 2 (2008, 2477); `node --check` no new failure; unassigned-register scan 21 -> 21; `goto` 1/1; F-138 closed: 96/1801, 96/2294, 98/2477 have 0 `goto`) | 1 | 1 | n/a | n/a | 1392 passed |
| 2026-11-30 | after F-372 (a register written in a `try` and holding another value before it is read by name after it; 96: 14 files, 98: 7; `node --check` no new failure; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1392 passed |
| 2026-11-30 | after F-373 (a `true`/`false` written on one path is read by name; `x ?? false` comparison jumps excluded; 96: 21 files, 98: 14; `if (true/false)` 17 -> 11; `node --check` no new failure; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1394 passed |
| 2026-11-30 | after F-374 (a boolean default of a parameter is read by name; 96: 0 files, 98: 16 (8 fixes, 8 verbose); `if (true/false)` 11 -> 8; `node --check` no new failure; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1395 passed |
| 2026-11-30 | after F-375 (a branch test of a `x ?? false` default reads the register; 96: 1 file, 98: 7; `if (true/false)` 8 -> 3; `node --check` only the old `#private` failure; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1395 passed |
| 2026-12-01 | after F-376 (`rA = call; rB = rA;` folded; 96: 65 files, 98: 124; `node --check` only the old `#private` failures; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1396 passed |
| 2026-12-01 | after F-377 (raw-CFG liveness for `FreshValueCopyFoldPass`; 96: 820 files, 98: 555; `rA = {..}; rB = rA` pairs 3950 -> 2374; every changed hunk is a 2-line fold except 8 files that also lose a dead `CreateThisForNew`; `node --check` only the old `#private` failures; unassigned-register scan 21 -> 21; `goto` 1/1) | 1 | 1 | n/a | n/a | 1399 passed |

- Rows from 2026-10-17 to 2026-11-09 and the notes that explain them (the 98/2619 comparability, F-31/F-32 and the first two `pathdefs` rows) are in the archive appendix "measurement rows".
- `goto`: number of functions whose output still contains `goto label_N`.
- `pathdefs`: number of functions with at least one register read that is not assigned on every path
  (`scripts/audit/definite_assignment.py`, piped through `cut -d: -f1 | sort -u | wc -l`). It is a
  rough check (for-of/for-in heads and switch arms give false positives), so compare rows, not
  absolute values.
- Where the remaining `goto` files sit (2026-11-24, after F-322, counted on the printed code): 96 has 1 `goto` file, a generator/async one (775, 3 gotos); 98 has 1, also generator/async (12100, 6 gotos). Every other function is `goto`-free.
- Older notes recorded `pathdefs` of 160 (96) and 193 (98) from a survey tool that is not in the
  repository; those numbers are not comparable with this column and were dropped. The per-change
  history of the `goto` count up to F-123 is in the archive appendix.

## Open: `goto` remains

The output is valid but still contains `goto label_N` (or a raw-jump warning); these are the open entries behind the `goto` columns above, in id order.

  `return` block (examples: 96/2019 `mountDeferredValueImpl`, part of 98/11891). Partly resolved
  (F-113, F-114, F-115, F-117, F-119, and (a) below). Left: (b) jumps whose target is not a `return`
  (sibling region, `none` terminator); the shared-`throw` size part is F-174 (archive). (a) 96/11046 `areDependenciesEqual` is done: see the archive. (b) F-206 (archive) did the part where the target is the function's closing `return` and a `try` body or a `catch` falls or jumps to it (98/14166, 98/13178, 96/2100). Still open: a `try` body whose jump leaves the `try` for a join that is not a `return` (98/2629 `safelyDetachRef` is done by F-208).
- **F-12 `await`/`yield` dispatch and 98 generator opcodes (partly fixed).** 96/12207 `_anon_0`. Without a batch
  table the dispatch cannot be resolved; some generator opcodes are missing in 98. F-204 and F-205 (archive)
  fold the resume pair when `Mov`s follow it and when the guard has the rest of a loop body behind it: 96 prints
  `__resumeIsReturn` in 7 functions now (31 before F-204), 98 in none. Left in 96, not triaged: 3625
  `generateValues`, 3628 `generateEntries`, 12653 (no `goto`); 14482, 14867, 8059 (one `goto` each), 14945 (two).
  Also left, not about the guard: a resumed value read through an inlined expression prints as `await yield`
  (96/12207: `if (await yield)`, `{ "src": await yield }`), because only a read of the register by name makes the
  fold bind it.
  Why 98's generators still keep their raw form (DEBUG log, one record per ladder rung, so divide by 8): about 21 functions
  "recognized only partially: resume point 1 has no dispatch target" on a second state slot, and about 5 "the entry dispatch
  chain is still reachable after simulating the rewrite" (a `catch` that re-enters the dispatch: every async function with
  a `try`, e.g. 98/12918 `readAsBuffer`, 12930, 12942, 13261, 13743, 13744); 3 "unrecognized instruction between the yielded
  value and the suspend" and 1 "could not find the yielded value" (F-231 fixed the latter's 14158 case). The `try` ones need
  the dispatch to know the protected range (cf. F-190).
  RESOLVED by F-239 (archive) for the single-constant re-entry shape: 20 of the 23 files fold (98 goto files 103 -> 85). Left: 12484-family ones that still decline for other reasons. F-242: 6 more async files fold; F-243: the other 17 raw async files (no suspend site) fold too, none is left raw in 98. The triage below is kept as the description of the shape.
  Triage of 98/12918 `readAsBuffer` (2026-11-10), the `try` shape in detail: the entry chain on `env[4]` (state) is
  `0 -> 0x1d2`, `1 -> 0x1b3`, `2 -> 0x63` (mode checks on the resume mode `r3`: 1 -> 0x1aa, 2 -> 0x181), and its DEFAULT
  arm (0x4f: `r6 = env[5]; env[6] = 0; env[1].return(); throw r12`) is the "rethrow the saved exception, close the
  iterator" path. All six exception ranges target ONE catch block (0x2ab: `env[5] = e; if (env[6] === 0) goto 0x2d2 (store
  env[7] = 3; throw e); if (env[6] === 1) { env[4] = 1 } else { env[4] = 3 }; jmp 0x32`), i.e. the catch re-enters the entry
  chain with a CONSTANT state (1 = resume at the `catch` clause 0x1b3, 3 = run the default arm), which is why
  `_dispatch_survives` fires. A fix is "jump threading": retarget a re-entry that stores a known state constant right
  before `jmp <dispatch head>` to the table's block for that constant, and make the chain's default arm (not a resume
  point, but live code once threaded) part of the output; the protected range then has to stay as a real `try` around
  the `catch` clause body. Not started: it changes `GeneratorStateDispatchCfgPass` (state table, default arm, strip of
  the protocol writes) and the structurer's try/catch recovery at once, and the `r6`/`env[5]` saved-exception protocol
  has no counterpart in the folded form yet. All six functions share this single catch re-entry, so one fix would
  take all of them.
  Count (2026-11-10, after F-238): 23 of the 103 goto files in 98 are generator state machines kept in their raw form
  (they print `Generator functions may not be called on executing generators`): 12484, 12720, 12721, 12743, 12744, 12745,
  12749, 12918, 12930, 12932, 12942, 13261, 13726, 13727, 13743, 13744, 13832, 14155, 14167, 14230, 9672, 9673, 9674 - the
  largest single cluster of the remaining gotos. The rest are 33 files with one `if (C) goto L`, 26 with two, and a tail.
  Diagnosis 2026-11-27 (98/12743 `entries`, same shape in 12744 `keys`, 12745 `values`): the iterator, the iterable and the completion
  flag live in closure-environment slots (`r1[1]` iterator, `r1[2]` iterable, `r1[6]` flag, `r1[5]` exception), because `yield` forces
  registers into the environment. The loop header reloads `r11 = env[2]; r10 = env[1]; IteratorNext r11, r10, r11; env[1] = r10`, the
  handler dispatches on the flag (`0` rethrow, else `env[1].return()` then rethrow), and the generator's resume index (slot 7) feeds a
  dispatch ladder. A for-of recognizer would need to (1) treat the env-slot reload/store pair as the iterator register, (2) treat the
  flag stores as the close scaffold, and (3) run after the state-machine fold. Not started; one fix could take 9 files.
- **`goto` entries F-17, F-18, F-190, F-217, F-271, F-276, F-287, F-290, F-292, F-295 no longer reproduce** (checked 2026-12-01 on the 2026-11-30 output: every example function listed in them prints no `goto`; only 96/775 and 98/12100 keep one, F-304). Their text is in the archive under "Entries that no longer reproduce".
- **F-184 `IfTailMergeRegionPass` hoists the `return` of a block a raw guard still jumps to (latent; 98/6630 and 96/13834 `getInitialURL` once a guard made the arms share a join).** The two arms of an `if` end in `r1 = X; return r1`; the pass moves the common `return r1` behind the `if`. When the else arm's last block is also the target of a raw `if (c) goto RET` (one predecessor), `GuardExitRegionPass` later moves that block into the guard's `if` WITHOUT its `return`, so the guard falls on into the code after it (`if (r3) { r1 = window.location.href }` followed by the native path; the bytecode returns there). Seen only after widening F-183's rule to every constant comparison (not merged). Skipping the hoist for such a block (`predecessors == [one raw jumper]`) is right but restyled 48 files in 96 / 58 in 98 (half of them without any `goto`: shared tails became repeated `r3 = ...; return r3`, 96/437 and 98/12590 `read` count one more unassigned read); running `GuardExitRegionPass` before the pass broke `test_arm_runs_into_shared_return`. A fix has to let the moved block keep (or get back) its `return`: `tail_origins` already records the original instruction of the hoisted copy.
- **F-263 Async bodies and loops the structurer still cannot shape (96/14867 and 8059 `_anon_0`, 98/2474 `describeNativeComponentFrame`).** (a) 96/14867 and 8059: a real SYNC generator (the creator table says `function*`), `try { yield env[0] } finally { if (!flag) f([true, resumed]) }`. The `finally` is copied onto the `.return()` path, so the resume guard's `then` arm is cleanup + `Ret` and is not folded; the save stays `goto label_25` and `await yield` is printed. Unlike F-262 the arm is NOT dead here (`.return()` runs the cleanup), so it cannot be dropped: it needs the `try`/`finally` structurer to own the suspend (the `yield` inside the `try`, the guard's arms as the exit paths). Tried making the guard accept the arm when the body is `async` (creator table): no file changes, because this one is not async. (b) 98/2474: React's two nested compare loops (`for (; 1 <= s && 0 <= c && l[s] !== a[c];) c--;` then `for (...) { if (l[s] !== a[c]) { do { ... } while (...); break } }`) printed as a `do { } while (r9 !== r14[r8])` that read a stale `r9` (fixed in F-280: the two loops are now `while (true)` with `continue`/`break`); what remains of 98/2474 are the `goto label_573`, `label_648` and `label_899` (the `if (r4[7]) goto` right after the guard) shapes. Looked at 2026-11-18 (no code change): `label_573` (fixed in F-281) was `if (r5 === r7.length || r12 === r11.length) { ... }` lowered as `r9 = r5; r8 = r7.length; if (r9 === r8) goto BODY; r9 = r12; r8 = r11.length; if (r9 !== r8) goto END; BODY:`, an `||` whose second test sets up with a plain copy (`Mov r9 <- r12`) of a register the first test also used. `ShortCircuitConditionCfgPass._fold_pure_setup` refuses a plain `Mov` unless it is a dead copy, and its dead-copy test `_copy_only_feeds_dead_copies` returns False in any function with exception handlers (this one has a try/finally), so the fold never happens; a handler-aware version (the register dead on entry to every handler the setup can reach, as `_handlers_reached` already computes) is the place to start. `label_899` (fixed in F-282) was the shared `return ""` (reached by the `!param1` jump and the `r4[7]` jump, both outside the try): `SharedReturnDuplicationCfgPass` leaves the last jumper on the original, which here sits after the handler and is not printed where the `goto` expects it. `label_648` and `label_719` (exits of the third loop pair, `for (; 0 <= c; c--) { if (a[s] !== l[c]) goto ...` ) were not analysed. Needs multi-exit nested loop recognition in `StructuralAnalyzer`.
## Open: wrong or misleading output

The output contains no `goto` (so it does not show in the `goto` count), but it is wrong, misleading or needlessly unreadable. In id order.

- **F-312 The resume placeholder `await yield` after F-311, F-313, F-315 and F-325: none left in 96 or 98 (checked 2026-11-24, `grep 'await yield'` over the printed files, `.raw.js` aside).** What is not done: in an async function or async generator a lone save is an `await`'s suspend as often as a `yield` (F-313 leaves those alone: 96/8157, 96/14940), so those shapes still need the function's kind in the pass; no output shows it now.

- **F-307 Output without a `goto` that still fails `node --check` (rescanned 2026-11-23, after F-319: 165 of the non-`goto`, non-`.raw.js` files in 96 and 98).** Counted by running `node --check` over every printed file that has no `goto` warning (`chk5.py`, about 15 min for both folders). 163 of the 165 fail with `Private field '#x' must be declared in an enclosing class` (a method printed outside its class, `this.#workletsModuleProxy`; expected for a single-function file, not a printing bug). The other two (`Unexpected identifier 'yield'` in 96/14867 and 96/8059 `_anon_0`) were the resume placeholder of F-312 and parse since F-325. Printing a left-over placeholder as a plain marker (`__resumeValue`, like `__resumeIsReturn`) would make them valid, but the raw goldens (96/15045, 15165..15193 `.raw.js`) and `tests/test_generator_resume_copies.py` show the placeholder on purpose, so it needs a printer switch for raw vs normal output; not done.

- **F-320 (remainder) 98 still renders slower than 96 because of a few functions that run the whole retry ladder (98/3523 `parseURL` 59 s, 98/9777 `reconcileChildFibersImpl` 18 s, 98/2619 `beginWork` 19 s, 98/2671 `completeUnitOfWork` 10 s, 98/6770 `SceneView` 10 s).** Each of the 15 rungs is a full structural analysis (1 to 3.5 s). Every one of these functions ends up in the labeled last resort, so the ladder never wins for them; stopping it early is a guess about which later rung would have fixed something (rungs 11 to 15 were each added for one function whose earlier rungs left the same `goto`s), so it is not done. A profile of one `parseURL` attempt is flat (`ShortCircuitConditionCfgPass` 4 s of 11.8 s profiled, `UnfoldedMergeRepairPass` 2.8 s, `ValueConditionFoldCfgPass` 2 s, no single hot spot). Candidates left: speed up the flat passes one by one; or let the labeled print decide earlier when a function has the same `goto` set on rung 1 and rung 10.
- **F-304 Babel's `for (... of ...)` helper compiles to overlapping handler ranges that `TryStructurer` prints as wrong code (96/775 `_iterableToArrayLimit`; 2 `goto`s: `label_298`, `label_388`).** The function has six exception handlers whose ranges overlap and chain (`[0x6c,0x128)->0x180` and `->0x1dc`, `[0x12a,0x157)->0x171`, `[0x180,0x184)->0x1dc`, `[0x184,0x1b3)->0x1cd`, `[0x1de,0x20a)->0x224`): the compiler copies the `finally` code (`if (!r5 && null != r4.return) { r4.return() ... }`) onto the normal, the `throw` and the `return` paths, and each copy has its own handler. The printed `try` tree is not equivalent: one `catch` is empty, another throws `r0` (a register that holds the iterator result), a `catch` body is followed by an unreachable second `try`, and the two exits of the first `try` stay `goto`s. This is a restructuring of the handler nest (what one `try`/`catch`/`finally` owns), not a missing label; it needs its own design before a fix. Found while looking for the next `goto` candidate on 2026-11-22; nothing is changed for it yet. **Same family (checked 2026-11-24):** 98/12100 (6 `goto`s; array-destructuring `GetIterator` + `return()` close: the `try` after `if (r1 === undefined) {...} else {...}` jumps to `label_93`/`label_224`/`label_230`, a `catch` starts with a bare `goto label_224` and a second `try` hangs behind it, a `while (true)` holds only the loop test) and 96/14867 and 96/8059 (`function*` with a `yield` in a `try`: the iterator-close `finally` is copied onto the normal, the `throw` and the `return` paths; the placeholder part is solved by F-325, the copies each with its own handler are not). All three functions (96/775, 98/12100, 96/14867) are one problem: the copied `finally` code with a handler per copy; the labeled rung cannot place their targets (the targets are inside a `catch` or behind it) and no per-function patch is worth it. **Looked at again 2026-11-29 (no code change):** the two `goto`s of 96/775 are `return`s inside the `try` of a `try { } catch { _d = true; _e = err } finally { try { if (!_n && it.return != null ...) return } finally { if (_d) throw _e } }`: Hermes compiles such a `return` as a JUMP out of the try range (`0x122 JStrictNotEqual -> 0x12a`, where `H2` ends at `0x12a`) into an inline copy of the `finally` (`0x12a..0x16f`, with its own handler `H3 -> 0x171`), so the target is a try region of its own OUTSIDE the range of the jumper. `TerminalTailRegionCopyCfgPass` (which would copy a closed `return`/`throw` tail for the jumpers) stops at `if self.cfg.exception_handlers: return 0`, and copying the tail INTO the try body would run it under the wrong handlers (`H1`/`H2` would catch what `H3` catches). The honest fixes are (a) copy the tail together with its own handler entry and print it as a nested `try`/`catch` OUTSIDE the jumper's `try` (needs the structurer to accept a jump that leaves the try as `return <tail>`), or (b) the design below. Experiment 2026-11-29 (hasm edited by hand, nothing committed): pointing the `return` jump `0x122` at an existing `Ret r3` (`0x15d`) removes that `goto label_298`, but the rest stays wrong: the `catch` for `H1` is printed with the finally copy's body and `if (true) throw caughtException` (the flags `r2`/`r0` = `_d`/`_e` are folded to constants inside the copies), `goto label_388` (the normal exit to the shared copy at `0x184`) stays, and the unclaimed handler bodies (`0x171`, `0x1cd`, `0x224`) come out as a dead `else { return ...; do { } while (!false); while (true) { ... } }` ladder. So the `goto`s are the visible part of a wider mismatch between the six overlapping handlers and `_HandlerBuilder`'s block claiming; a jump-to-`return` rewrite alone does not fix it. Estimated size: new CFG pass plus `_HandlerBuilder`/`_FinallyAttacher` changes (several rounds, each checked against the finally goldens); not started. Design idea, not tried: before structuring, merge the handler ranges that cover copies of the same code into one `finally` range (a CFG pass keyed on identical copied blocks, `if (!done && iterator.return != null) iterator.return()`), then let `TryStructurer` see one `try`/`finally`.

- **F-13 Loops with two latches.** The "expected exactly one latch" warning: 13 functions in 96, 22 in 98.
- **F-14 `for-of` generator unrolling.** The loop stays as an unrolled generator.
- **F-15 Shared tail returns.** 96/10216.
- **F-16 A constant set-up read by `Ret`.** 96/150 `ve`: `r0 = undefined` in the set-up is read by
  `Ret r0`, so the first `typeof` test cannot join the `||` chain (the output is correct but nested).
- **F-139 Messy `for-in` (partly fixed).** 96/1339 `parseDropShadow`. The null-guard scaffold is gone
  (F-144); what is left are loop-carried `Mov`s in the for-in header that need copy propagation. About
  18 functions in 96 and 20 in 98 still print an unrecognized `HermesPropertyIterator`.
- **F-140 `deepDiffer` (partly fixed).** 96/1595. The loop shape (F-149), the stale
  `typeof (r5 === undefined ? ...)` and the unassigned `r17` (both in the archive) are done. Left:
  the pair `r5 = arguments[2]; r1 = r5 === undefined ? -1 : arguments[2]` (correct but noisy).
- **F-215 Iterator destructuring that still stays open-coded (partly fixed; F-272 adds an object element with `...rest` (98/10811); 98/12100 still needs object-pattern defaults (see the 2026-11-18 note below); 96: 11 files, 98: 30, by a `GetIterator`/`.return()` scan).** Fixed (archive; F-251 builds the `try` whose range starts at an `if`'s consumed test block and recognizes a for-of with no handler (`GetIterator` files in 96: 15 -> 12, 98: 64 -> 62); F-248 accepts a hoisted `LoadConstUndefined` ahead of the first block when a LATER element has a default (`const [uri, scale = "1x"] = x`, 98/10271; `GetIterator` files in 98 now 64); F-237 accepts the first block `IteratorNext; Mov; LoadConstUndefined; StrictEq; ...` (F-234's shape with the `undefined` loaded mid-check; `GetIterator` files in 98: 72 -> 65); F-236 moves the `CreateFunctionEnvironment`/`CreateTopLevelEnvironment` that sits between the fetch and the first slot store in front of the pattern (parameter destructuring; `GetIterator` files in 98: 82 -> 72); F-235 drops the dead `GetIterator` setup before a for-of whose header copies the iterator (`GetIterator` files in 98: 103 -> 82); F-234 accepts the first fetch that reads the source register itself (no `Mov t <- src`; `const [key] = args`; `GetIterator` files 110 -> 103); F-233 restores a register that is read after the pattern from the environment slot (`r8 = __environment__[3];` right after the pattern; 21 files in 98, `GetIterator` files 126 -> 110); F-232 adds the member-store form with a constant key register and the first element stored straight from the fetch register, each store in its own cleanup `try`): element targets that are an object pattern of plain property loads (`[{ SpacerView: r0 }, ...]`) and a store into a constant-key slot (`__environment__[2]`, a member of a register); the pattern keeps the order JavaScript runs things in (fetch, bind, fetch) and nothing is moved across a `next()`, per the owner's decision. F-326 to F-377 (archive) handle a `for-of` nested in another loop's body (96/10393 `dfs`, 96/1303 `processColorStops`, 98/7555). Left: targets that evaluate code (computed or call keys, a default that reads other registers, a store into a member whose object is computed), an object pattern on the LAST element (its reads sit after the close check), defaults on an element with an object target, nested object patterns, rest after an object target, and a `try` that cuts through the chain. Not triaged one by one. Where the binding code is not recognised the pass declines and the iterator state machine stays (faithful, unreadable). 98/12100 `[keyframes, { animationTimingFunction, ...rest } = {}] = param1` looked at 2026-11-18 (tried and reverted, four separate gaps): (1) the element is in the PEELED form with a default (`Mov r5 <- r9` ... `JStrictNotEqual r0, undefined -> J; NewObject r5` ... `J: Mov r11 <- r5`), and the object branch of `_parse` takes only a non-peeled element with no default (`peeled is None`, `default is None`); generalizing both (properties read from the peeled copy, the default kept on the object element and printed as `{ ... } = {}`) gets `_parse` past the element, (2) the property itself has a default (`r9 = r11.animationTimingFunction; if (r9 === undefined) r9 = undefined`: a `JStrictNotEqual` block, a default block, a join), a multi-block step inside the property loop that nothing handles, (3) the store of that leaf reads a ternary the IR inlined from the diamond (`env[0] = r11.x !== undefined ? r11.x : undefined`), not the leaf register, so `_plain_store` does not see a store of the leaf, and (4) a `CreateTopLevelEnvironment` sits between the property reads and the store, then the object rest (`copyDataProperties`) follows. Each is small on its own; together they are one pattern with a default, a property default, an environment slot and a rest, in one file. 98/3508 `toQueryPair` looked at 2026-11-18 (no change): it is not a nested pattern but a `const [name, value] = pair` behind `Array.isArray(pair) ? pair : <iterable>`: the iterable arm open-codes `GetIterator` with the `Symbol.iterator` function check, the `TypeError("... not an object")` guards, TWO `next()` calls with `done` tests, and a `.return()` cleanup, nested in the `else` of the `isArray` test and in a guard on `null != pair`; the `goto label_113`/`label_309` come from that cleanup's exits (the iterator is closed on the early `typeof` exits). The array-destructuring pass has no shape for the `Symbol.iterator`-method fetch, so nothing of it is recognised; it would first need the fetch (`r5 = Symbol.iterator; r5 = pair[r5]; typeof r5 !== "function"` -> throw) as an iterator-open step of the pass.

## Open: readability

- **F-30** Loop condition `i < r8; r8 = r8.length`.
- **F-31 Redundant copies (partly fixed).** `r2 = r3`, `r1 = {...}; r0 = r1`. Copies of a register or a
  parameter that nothing reads are now removed on every path (see the archive). The loop-carried parameter copies that were really wrong output are F-175 (archive). Left: about 620 (96) / 376
  (98) lines `rN = <reg/param>` that no read names, almost all of them the `LoadParam` line itself
  (`r2 = param2;`, about 4000 such lines in 96): reads print as `paramN`, so the liveness cannot tell the
  line is dead and a write to the same register (`r10 = r14` in 96/4846) must stay. Also left: copies that
  are read once (`r1 = {...}; r0 = r1`), which need copy propagation (with F-139). F-376 and F-377 (archive) fold the
  neighbour pair `rA = E; rB = rA;` when `rA` is dead afterwards (raw-CFG liveness); 2374 pairs remain on 2026-12-01
  (3950 before), where `rA` is read later or a region expression or `catch` names it.
