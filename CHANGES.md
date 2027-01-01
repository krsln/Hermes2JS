# Changes

## [Unreleased]

## - 2027-01-01

### Added

* Added region-tree liveness analysis to determine whether register values remain live after an instruction, accounting
  for branches, loops, switches, `break`, `continue`, and exception handlers.
* Added dead pure-store elimination for unused assignments, including dead call-result assignments and removable
  environment reads.
* Added handlers for 12 previously unsupported or unhandled opcodes, including long variants and slot-based property
  access.
* Added a `Debugger` opcode handler that emits a JavaScript `debugger` statement.
* Added explicit tracking of opcodes that intentionally remain without handlers, with reasons documented in the handler
  registry.
* Added regression coverage for loop counter updates, loop exits, branch joins, register reads, switch fall-through,
  destructuring, and opcode handling.

### Changed

* Improved register liveness and value propagation across control-flow joins, copied registers, and loop boundaries.
* Improved copy folding by using region-tree liveness in addition to CFG-level liveness.
* Improved dead-store elimination to remove assignments whose values are never read, while preserving calls and other
  potentially side-effecting expressions.
* Improved loop reconstruction, including loop counter updates, induction-variable handling, `break` and `continue`
  paths, and loop-condition evaluation.
* Improved handling of `for-in` loops, nested loops, and exits that cross loop or switch boundaries.
* Improved conditional and boolean expression reconstruction, including nested branches and short-circuit conditions.
* Improved generator and async reconstruction, including resumed values and control-flow paths around suspension.
* Improved destructuring and default-value handling across branches and exception-handling regions.
* Improved switch reconstruction, including mixed case types, fall-through paths, and loop exits inside switch
  statements.
* Improved opcode handler registration by detecting duplicate handler names.
* Improved invalid call handling so calls with no previously written registers produce an invalid-call diagnostic
  instead of crashing.
* Updated Hermes 96, 98, and 99 demo outputs and regression fixtures.
* Updated findings documentation and metrics with the latest analysis and regression results.

### Fixed

* Fixed missing register assignments when a branch reads a value that was written on another control-flow path.
* Fixed unsafe register-copy folding that could remove a value still needed by a later reader.
* Fixed dead-store elimination around inlined instructions, preventing removal of assignments still referenced by
  generated expressions.
* Fixed loop counters and update expressions that could be lost during conditional folding.
* Fixed loop conditions that read stale values from previous iterations.
* Fixed `break` and `continue` reconstruction when exits cross nested loops, switches, or shared control-flow paths.
* Fixed loop reconstruction cases where statements after an exit were lost, duplicated, or executed on the wrong path.
* Fixed `for-in` and `for-of` reconstruction involving carried values, iterator cleanup, and nested exits.
* Fixed switch reconstruction where mixed case types or fall-through paths caused case branches to be lost.
* Fixed conditional expressions and boolean chains that could resolve to the wrong operand or lose a branch's value.
* Fixed generator and async resumed-value handling in complex control-flow paths.
* Fixed destructuring and default-value reconstruction involving holes, rest elements, and nested conditions.
* Fixed opcode handler gaps for several previously unsupported opcodes and long variants.
* Fixed a potential handler crash when a call is encountered before any register has been written.

### Testing

* Updated or added 51 regression test modules.
* Added or updated 98 Hermes assembly fixtures.
* Updated 180 demo files across the Hermes 96, 98, and 99 fixture sets.
* Added regression tests for region-tree liveness, dead pure stores, register-copy folding, and opcode handler coverage.
* Added tests for loop updates, nested loop exits, `break` and `continue`, switch fall-through, and register reads after
  control-flow joins.
* Documented full-section warning counts:
    * Hermes 96: 63 → 58.
    * Hermes 98: 60 → 52.
    * Hermes 99: 68 → 56.
* Latest documented test run: 1,840 passed.

## - 2026-12-15

### Added

* Added initial Hermes bytecode version 99 support to the disassembler, including opcode and built-in metadata tables.
* Added Hermes 99 opcode and built-in table generation instructions.
* Added Hermes 99 preparation, decompilation, and section-decompilation targets to the Makefile.
* Added `prepare-all`, `decompile-all`, and `decompile-sections-all` targets for working across Hermes 96, 98, and 99.
* Added a React Native 0.88 / Expo SDK 58 test project targeting Hermes bytecode version 99.
* Added automated GitHub Actions CI for Python 3.11 and 3.13, running lint, type checks, and tests.
* Added `make setup` and `make types` development targets.
* Added new regression fixtures for Hermes 99, register propagation, loop handling, destructuring, generators, and
  exception-handling paths.

### Changed

* Extended disassembler metadata and formatting support for Hermes bytecode version 99.
* Updated the decompiler and disassembler to handle additional opcode, operand, and metadata cases.
* Improved register analysis and value propagation across copied registers, branch joins, and control-flow boundaries.
* Improved loop reconstruction, including `for-in` iteration, loop-carried values, induction-variable aliases, and
  conditional exits.
* Improved nested `if` merging and boolean-chain reconstruction.
* Improved conditional-expression and short-circuit folding while preserving register values and branch semantics.
* Improved generator re-entry and resumed-value handling.
* Improved iterator cleanup and destructuring reconstruction, including object rest/default patterns.
* Improved exception handling around catch registers, rethrows, and `try/finally` control-flow paths.
* Improved CFG verification, flow auditing, and diagnostic reporting.
* Expanded lint and type-check coverage to include both `hermes_decompiler` and `hermes_disassembler`.
* Updated the development requirements to Python 3.11 or newer.
* Updated test-project documentation with current React Native and Expo SDK / Hermes bytecode version mappings.
* Updated Hermes 96 and 98 demo outputs and added Hermes 99 demo fixtures and results.

### Fixed

* Fixed register-value propagation when a copied value is read after a branch or control-flow join.
* Fixed stale register reads and incorrect substitutions caused by later register definitions

## - 2026-12-01

### Added

* Added CFG analysis and transformation support for constant-edge threading, decided-test threading, terminal-tail
  copying, and improved short-circuit condition reconstruction.
* Added shared liveness analysis and instruction-cloning utilities for safer CFG transformations.
* Added loop-exit and break reconstruction support for forwarded exits, shared exits, and complex loop control-flow
  layouts.
* Added region passes for nested-if merging, conditional expressions, boolean chains, resumed-return collapsing, and
  unfolded merge repair.
* Added regression fixtures for complex branch joins, shared returns, loop exits, generator resumption, destructuring,
  switch fall-through, and try/finally control flow.
* Added `make test` and `make lint` targets for running the test suite and performing compile/lint checks.

### Changed

* Improved CFG structuring and dominance analysis to handle more complex branch layouts, shared targets, fall-through
  paths, and conditional joins.
* Improved short-circuit condition reconstruction, including nested logical conditions and branches with shared tails.
* Improved loop reconstruction, including conditional `continue`, forwarded `break` exits, loop-carried values,
  induction-variable aliases, and loop-condition merging.
* Improved generator and async reconstruction, including resumed return values, generator state transitions, suspension
  paths, and yield handling across complex control-flow regions.
* Improved array destructuring reconstruction, including member-expression targets, default values, environment slots,
  and cleanup inside `try` regions.
* Improved `for...of` reconstruction and iterator handling.
* Improved switch reconstruction and jump-table analysis, including fall-through layout and shared case targets.
* Improved try/catch/finally structuring, including handler construction, finally-copy attachment, catch fall-through,
  and shared exits.
* Improved register and expression tracking across copied values, conditional joins, and loop boundaries.
* Improved JavaScript emission for labeled exits, region boundaries, and reconstructed control-flow paths.
* Improved opcode dispatch and handler infrastructure, including class-environment handling and opcode metadata.
* Updated Hermes 96 and Hermes 98 demo outputs, regression fixtures, and findings documentation.

### Fixed

* Fixed incorrect branch reconstruction when multiple paths converge on shared tails or return blocks.
* Fixed conditional expressions and logical chains that were incorrectly reconstructed across complex CFG joins.
* Fixed loop exits and `continue` paths that could be incorrectly associated with the wrong branch or region.
* Fixed break reconstruction when exits are forwarded through intermediate blocks or shared targets.
* Fixed incorrect loop-condition and induction-variable handling when values are copied or redefined across iterations.
* Fixed generator resumed-return paths and control flow around suspension and resumption.
* Fixed destructuring reconstruction in complex control-flow and exception-handling regions.
* Fixed try/finally reconstruction where duplicated finally bodies, branch paths, or jumps into stripped finally copies
  caused incorrect output.
* Fixed redundant jumps and fall-through layout issues that interfered with region reconstruction.
* Fixed register-value loss and unsafe expression folding across branch and loop joins.
* Fixed several cases where the emitted JavaScript could have incorrect branch behavior despite appearing structurally
  valid.

### Testing

* Expanded the regression suite with 198 updated or added test modules.
* Added or updated 104 Hermes assembly fixtures.
* Expanded coverage for CFG transformations, branch joins, shared returns, short-circuit conditions, loop exits,
  conditional continues, generator resumption, destructuring, switch reconstruction, and exception handling.
* Updated Hermes 96 and Hermes 98 demo outputs and findings documentation.
* Added standard test and lint/compile-check entry points through the Makefile.

## - 2026-11-15

### Added

* Added string switch table extraction to the disassembler, making string case values and their targets available to the
  decompiler.
* Added string-based case reconstruction in switch regions, including multiple string labels sharing the same target.
* Added CFG-level shared-tail duplication to preserve branch-specific control flow when multiple paths converge.
* Added CFG-level value-condition folding for conditional expressions and short-circuit chains.
* Added support for recognizing `for...of` loops without iterator close scaffolding.
* Added generator yield-value tracking based on the corresponding `SaveGenerator` and unreachable return instructions.
* Added regression fixtures for generator suspension/resumption, string switches, destructuring, shared tails, loop
  exits, and complex branch joins.

### Changed

* Improved generator state-machine reconstruction, including `yield` and `await` expressions, resumed values, resume
  flags, and generator control-flow paths.
* Improved handling of generator loops and `yield` expressions when the yielded value is not the instruction immediately
  preceding `SaveGenerator`.
* Improved `for...of` reconstruction, including parameter-based iterables, iterator copies, guarded bodies, and inline
  iterator closing.
* Improved array destructuring reconstruction, including member-expression targets, environment creation, default
  values, holes, and delayed undefined stores.
* Improved switch structuring by supporting string cases, empty cases, shared targets, and fall-through behavior.
* Improved `if` structuring by recognizing sibling conditions that can be combined into logical OR expressions.
* Improved shared-tail and shared-return handling across branches, loops, and exception-handler boundaries.
* Improved try/catch reconstruction, including catch fall-through, shared exits, and guard-related control-flow paths.
* Improved loop structuring and break handling to preserve forwarded exits and avoid incorrect block-address resolution.
* Improved register tracking and expression folding to preserve values across joins, copied registers, and conditional
  branches.
* Improved dead move elimination and redundant jump cleanup.
* Updated Hermes 96 and Hermes 98 fixture outputs and findings documentation.

### Fixed

* Fixed incorrect generator output where yielded values were emitted as ordinary returns or omitted from the
  reconstructed function.
* Fixed generator resume handling when resumed values are copied into different registers or referenced by statements
  following the resume guard.
* Fixed cases where unreachable `Ret` instructions following `SaveGenerator` were incorrectly emitted as executable
  returns.
* Fixed missing string switch case labels caused by unresolved out-of-line switch tables.
* Fixed incorrect switch reconstruction when multiple string labels share a target or cases jump directly to the merge
  block.
* Fixed `for...of` loops that were incorrectly left as ordinary `while` loops when iterator close scaffolding was
  absent.
* Fixed iterator cleanup when close calls use temporary register copies.
* Fixed array destructuring cases involving member targets, environment slots, and default-value handling.
* Fixed lost branch behavior when shared tails or return blocks were reached through multiple control-flow paths.
* Fixed incorrect `if` / `else` reconstruction around catch handlers, throws, and shared exits.
* Fixed loop break reconstruction where synthetic blocks could shadow original CFG blocks during address lookup.
* Fixed unsafe value folding when calls or other side effects occur inside conditional value-producing branches.
* Fixed register definition loss when copied values are folded into conditional joins.

### Testing

* Added 90 Hermes assembly fixtures under `tests/data`.
* Added 76 regression test modules covering generators, async functions, destructuring, string switches, shared tails,
  conditional expressions, loops, and exception handling.
* Expanded coverage for generator yield/resume behavior, including loop yields, awaited values, catch re-entry, and
  resume-register copies.
* Added tests for string switch tables, shared case targets, switch exit trampolines, and fall-through layout.
* Added tests for complex branch joins, shared returns, catch fall-through, and loop exit reconstruction.
* Updated Hermes 96 and Hermes 98 demo fixture outputs.

## - 2026-11-01

### Added

* Added CFG-level value-condition folding to recognize value-producing ternary, `&&`, and `||` expressions that are
  subsequently used as branch conditions.
* Added shared-tail duplication strategies to preserve control-flow paths when multiple branches converge on common
  code.
* Added CFG flow auditing to detect control-flow edges that are lost during region structuring.
* Added audit tools to compare decompiler output directories, track `goto` changes, inspect definite-assignment
  regressions, and report potentially lost CFG edges.
* Added a shared `typeof` mask decoder for `TypeOfIs` and `JmpTypeOfIs`, based on experimentally verified Hermes opcode
  behavior.

### Changed

* Improved switch reconstruction, including case fall-through, shared case labels, nested comparison chains, and
  preservation of setup instructions before switch dispatch.
* Improved shared return and shared tail handling, including safer duplication across branches and exception-handler
  boundaries.
* Improved short-circuit condition folding inside loops while preserving loop control-flow and switch-case boundaries.
* Improved ternary reconstruction to avoid stale register reads and incorrect expression substitution after register
  redefinitions.
* Improved `if` reconstruction by handling empty branches, guard exits, redundant jumps, and branches that converge on
  shared tails.
* Improved `for...in` and `for...of` reconstruction, including iterator guards, inline iterator closing, and guarded
  loop exits.
* Improved loop break structuring to avoid incorrect fall-through into return or throw paths.
* Improved register and expression tracking across nested control-flow joins, loop boundaries, and try/catch boundaries.
* Improved handling of `new` expressions and register copies to preserve object identity.
* Improved return-value resolution when conditional branches share merged return instructions.
* Updated Hermes 96 and Hermes 98 fixture outputs and expanded the findings documentation.

### Fixed

* Fixed lost control-flow paths when branches share a tail or return block.
* Fixed incorrect switch reconstruction when case labels share bodies or fall through into subsequent cases.
* Fixed cases where short-circuit folding could interfere with switch reconstruction inside loops.
* Fixed incorrect ternary folding when a register is redefined between the condition and a later reader.
* Fixed stale or incorrect register values being inlined across nested joins and exception-handler boundaries.
* Fixed cases where a copied `new` expression could incorrectly produce a second object instead of preserving the
  original object reference.
* Fixed loop break reconstruction that could skip or incorrectly execute terminal return and throw paths.
* Fixed empty `if` branches and redundant jumps left behind by earlier transformation passes.
* Fixed incorrect handling of shared return values when merged instructions no longer correspond directly to the
  original flow instructions.
* Fixed `typeof` condition reconstruction by replacing inconsistent bitmask assumptions with a shared, experimentally
  verified decoder.

### Testing

* Added regression tests for shared returns, shared tails, branch joins, and control-flow edge preservation.
* Added regression tests for switch fall-through, shared labels, nested case chains, and dropped case jumps.
* Added regression tests for loop conditions, conditional continues, loop exits, and guarded `for...of` behavior.
* Added regression tests for ternary expressions, short-circuit conditions, stale register reads, and nested register
  joins.
* Added regression tests for `typeof` masks, try/catch boundaries, and return-value resolution.
* Added 113 Hermes assembly fixtures and 64 test modules covering the new control-flow and expression-handling cases.
* Updated Hermes 96 and Hermes 98 expected decompilation outputs.

## - 2026-10-15

### Added

* Added CFG-level recognition and reconstruction of array destructuring patterns.
* Added environment-based array destructuring reconstruction and cleanup of associated iterator scaffolding.
* Added shared analysis utilities for expression folding, reference repointing, memory aliasing, and side-effect
  detection.
* Added regression tests for array and object literal folding, destructuring, conditional expressions, loop
  reconstruction, register semantics, and reference propagation.
* Updated Hermes 98 opcode metadata and opcode table generation tooling.

### Changed

* Improved array and object literal folding, including literals used within conditional branches and boolean
  expressions.
* Improved `if` / `else if`, short-circuit boolean chains, and ternary expression reconstruction.
* Improved loop reconstruction, including `for` loop headers, initializer placement, induction variables, loop-carried
  definitions, and conditional `continue` statements.
* Improved `for...of` reconstruction and cleanup of iterator-related scaffolding, including patterns involving nested
  `try` blocks.
* Improved handling of shared return blocks and control-flow paths that converge on common exits.
* Improved register and expression tracking across conditional branches, joins, and loop boundaries.
* Improved memory-store invalidation and alias analysis to prevent stale property reads and unsafe expression folding.
* Improved side-effect and purity analysis to preserve required computations when simplifying expressions.
* Improved constructor and function-call handling, including `super()` call argument windows and `this` placeholder
  cleanup.
* Improved JavaScript output formatting and statement termination.
* Updated fixture outputs and usage documentation to reflect the latest reconstruction behavior.

### Fixed

* Fixed incorrect expression folding when conditional branches read or overwrite shared registers.
* Fixed loss of register definitions required after conditional expressions and control-flow joins.
* Fixed unsafe reference replacement when expressions have side effects or depend on mutable object properties.
* Fixed stale member-expression values after potentially mutating function calls or memory stores.
* Fixed incorrect placement of loop initializers and handling of loop-carried register definitions.
* Fixed reconstruction issues involving crossed conditional guards and shared exit blocks.
* Fixed incorrect handling of conditional `continue` statements.
* Fixed cases where short-circuit and ternary expressions could be moved ahead of computations required to evaluate
  their conditions.
* Fixed cleanup of destructuring-related control flow in exception-handling paths.
* Fixed cases where unused `undefined` stores and constructor `this` placeholders remained in generated output.

### Testing

* Expanded regression coverage across array/object literal folding, destructuring, boolean chains, ternary expressions,
  and conditional control flow.
* Added tests for loop headers, loop-carried definitions, loop exit joins, and initializer reconstruction.
* Added tests for register semantics, alias readers, memory-store staleness, and reference repointing.
* Added tests for side-effect preservation, short-circuit setup liveness, shared return blocks, and constructor call
  handling.
* Updated Hermes 96 and Hermes 98 fixture outputs to reflect the latest decompiler behavior.

## - 2026-10-01

### Added

* Added generator state-machine reconstruction for newer Hermes bytecode versions.
* Added cross-section batch metadata processing for:

    * generator and async function identification
    * creator relationships
    * class environment information
    * private-name resolution
    * environment origin tracking
* Added shared expression/reference analysis utilities for:

    * reference repointing
    * reaching definitions
    * structural equality
    * side-effect detection
* Added JavaScript identifier sanitization for Hermes-generated anonymous function names.
* Added regression coverage for:

    * fragmented exception-handler ranges
    * generator and async state machines
    * loop reconstruction across `try` / `finally` boundaries
    * expression reference repointing
    * side-effect and purity analysis
    * `try` / `finally` reinterpretation

### Changed

* Reworked generator and async reconstruction to distinguish Hermes generator implementations across bytecode versions.
* Reworked loop-condition reconstruction to preserve bytecode evaluation order when loop headers contain pre-condition
  computations.
* Improved `for` / `while` / `do...while` classification and loop initializer validation.
* Improved `for...of` reconstruction and iterator `.next()` scaffolding removal.
* Reworked `try` / `catch` / `finally` analysis and `finally` attachment.
* Improved handling of fragmented and overlapping exception-handler ranges in the CFG.
* Improved register definition tracking by preserving operand-definition versions.
* Introduced shared reference-repointing and reaching-definition analysis for safer expression transformations.
* Improved expression folding to account for side effects and reference identity.
* Updated call reconstruction to correctly handle explicit `this` values and ordinary function calls.
* Added support for resolving cross-function metadata through a shared `BatchTables` context.
* Improved function-name generation for anonymous Hermes generator and async functions.
* Updated the project metadata and development configuration for Python 3.14 and pytest.
* Refined documentation and usage instructions around the current Hermes bytecode/disassembly workflow.

### Fixed

* Fixed incorrect reconstruction of generator and async functions.
* Fixed anonymous generator and async function names producing invalid JavaScript identifiers.
* Fixed ordinary function calls being emitted with an incorrect `.call(...)` receiver.
* Fixed register definitions being incorrectly retained or discarded during expression folding.
* Fixed loop conditions being evaluated in the wrong order when the loop header contains prerequisite computations.
* Fixed `for` loops whose initial condition depended on registers without a valid pre-loop definition.
* Fixed loop reconstruction across `try` / `finally` boundaries.
* Fixed incorrect merging of fragmented exception-handler ranges.
* Fixed incorrect reinterpretation of `catch` / rethrow patterns as `finally` blocks.
* Fixed expression transformations that could discard side-effecting computations.
* Fixed reference updates after expression folding so all affected consumers see the rewritten value.

### Testing

* Added extensive regression coverage for Hermes 96 and 98 generator, async, loop, and exception-control-flow cases.
* Added dedicated tests for CFG exception-handler range merging.
* Added tests for expression reference repointing and reaching-definition behavior.
* Added tests for side-effect and purity analysis.
* Added tests protecting `try` / `finally` reconstruction from incorrect catch-to-finally reinterpretation.
* Expanded golden-output regression coverage for the updated reconstruction behavior.

## - 2026-09-15

### Added

* Added native Hermes 96 and Hermes 98 bytecode disassembly support.
* Added a structured Hermes bytecode parser.
* Added `.hasm` disassembly output and section-based processing.
* Added parsing support for:

    * bytecode file headers
    * function headers
    * overflowed function headers
    * opcode definitions and operands
    * string tables
    * built-in tables
    * BigInt tables
    * literal buffers
    * object literal data
    * exception handler tables
    * switch tables
    * debug offsets
    * jump targets
* Added versioned Hermes opcode and built-in definitions.
* Added Hermes compiler tooling for:

    * fetching Hermes compiler versions
    * dumping bytecode with `hermesc`
    * generating opcode and built-in tables
    * managing supported Hermes versions
    * platform-specific compiler handling
* Added Makefile workflows for preparing and decompiling Hermes 96 and Hermes 98 fixtures.
* Added Hermes compiler oracle tests for validating parsed bytecode structures against `hermesc`.
* Added Hermes 96 and Hermes 98 disassembly and decompilation fixtures.
* Added golden-output regression tests for section-level decompilation.

### Changed

* Updated the disassembly workflow to use the in-repository `hermes_disassembler`.
* Reworked fixture processing around Hermes bytecode sections.
* Updated generated-output and fixture naming for Hermes 96/98 section-based workflows.
* Expanded bytecode version support with version-specific opcode and built-in data.

### Fixed

* Fixed parsing of regular, async, and generator function headers.
* Fixed handling of overflowed function headers.
* Fixed jump-target resolution.
* Fixed opcode handling for environment, call, object, property, generator, and control-flow operations.
* Fixed argument ordering for call operations.
* Fixed generator and loop reconstruction issues.
* Fixed handling of exception regions and `try` / `catch` / `finally` structures.
* Fixed redundant control-flow output in generated JavaScript.

### Testing

* Added end-to-end regression coverage for Hermes 96 and Hermes 98.
* Added tests for bytecode metadata and table parsing.
* Added tests for HASM generation and section splitting.
* Added tests comparing parsed disassembler structures with Hermes compiler output.
* Expanded golden-output coverage for Hermes bytecode decompilation.

## - 2026-09-01

### Added

* Added `pyproject.toml` project configuration.
* Added Python package metadata and pytest configuration.
* Added diagnostics for unresolved conditional branches and switch terminators.
* Added dedicated transformations for:

    * loop condition extraction
    * loop update detection
    * `for` induction-variable alias elimination
    * redundant loop jumps
    * loop-carried register handling
* Added region-level expression transformations for:

    * boolean `&&` / `||` chain folding
    * conditional / ternary expressions
    * nullish assignment (`??=`)
    * return-value resolution
    * throw-value resolution
* Added a compositional JavaScript printer architecture with:

    * `ExpressionPrinter`
    * `StatementPrinter`
    * `RegionPrinter`
    * `PrinterContext`
    * `ConditionCommentPrinter`
    * `PrinterVisitor`

### Changed

* Substantially improved CFG → Region → JavaScript reconstruction.
* Refined dominance, post-dominance, and loop analysis.
* Improved reconstruction of:

    * `while`
    * `do...while`
    * `for`
    * `for...of`
    * `for...in`
    * `break`
    * `continue`
    * labeled exits
    * nested loop exits
* Improved `try` / `catch` / `finally` reconstruction.
* Improved handling of fragmented Hermes exception ranges.
* Improved nested exception-region analysis.
* Improved `finally` wrapper detection.
* Improved matching of duplicated and inlined `finally` bodies.
* Improved register definition and value tracking.
* Added dead register-move elimination.
* Replaced the monolithic JavaScript printer with a compositional printer architecture.
* Improved opcode handler loading, validation, argument patterns, and register/value handling.
* Clarified the separation between Hermes2JS and the external `hermes-dec` disassembler.
* Moved `hermes-dec` from a vendored dependency to an externally fetched tool.

### Fixed

* Fixed incorrect reconstruction of complex loop control flow.
* Fixed incorrect handling of nested `try` / `catch` / `finally` structures.
* Fixed incorrect register resolution caused by linear bytecode-order processing.
* Fixed incorrect expression folding caused by insufficient identity and structural checks.
* Fixed incorrect relocation of statements around nested exception regions.
* Fixed incorrect handling of compiler-generated control-flow shapes.

### Testing

* Expanded JavaScript expected-output fixtures.
* Added bytecode sections covering complex control-flow scenarios.
* Added coverage for iterator and loop reconstruction.
* Added coverage for nested `try` / `catch` / `finally` scenarios.
* Expanded opcode-handler validation tests.
* Updated expected outputs for improved structural reconstruction.

## - 2026-08-15

### Changed

* Reorganized the project folder structure.
* Moved `dispatch`, `opcode`, and `parsing` into `frontend`.
* Moved `io` into `core/IO.py`.
* Renamed and reorganized analysis transforms.
* Improved handler and printer organization.
* Improved opcode catalog and opcode verification tests.
* Refined structurer implementations.

### Added

* Added raw JavaScript output files (`*_raw.js`).

### Improved

* Improved opcode handlers.
* Improved JavaScript printing.
* Improved structural transformation and region structuring.

## - 2026-08-01

### Added

* Added React Native test applications for generating Hermes bundles from different Hermes versions.
* Added Hermes 96 and Hermes 98 test bundles.
* Added disassembled and split Hermes sections for use as decompiler fixtures.
* Added `Terminator` abstraction.
* Added documentation for handler classes.

### Changed

* Reorganized the project structure.
* Moved region rendering into `emit/`.
* Reorganized region analysis under `analysis/`.
* Reconstructed opcode handlers.
* Renamed and reorganized scripts.

### Improved

* Improved logging.
* Improved `TryStructurer` and `SwitchStructurer`.
* Improved `Construct`, `SelectObject`, and `CallBuiltin` handlers.
* Improved `OpcodeEntry` and `OpcodeResult`.

## - 2026-07-26

### Changed

* Introduced the initial project folder structure.
