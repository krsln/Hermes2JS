# Hermes2JS Project Rules

These rules supplement `GLOBAL-RULES.md`.
Read and follow both files before making any changes.

## Project

- Repository: https://github.com/krsln/Hermes2JS (public)
- Project: Hermes bytecode decompiler and disassembler.
- Primary language: Python.
- Minimum Python version: 3.10.
- Development environment: Python virtual environment.
- Decompiler: `hermes_decompiler/`
- Disassembler: `hermes_disassembler/`

## Core Project Paths

| Purpose | Path |
|---|---|
| Decompiler | `hermes_decompiler/` |
| Disassembler | `hermes_disassembler/` |
| Original JavaScript code | `apps/code/testy/` |
| Hermes 96 fixture files | `apps/demo/fixtures/96/sections/` |
| Hermes 96 results | `apps/demo/fixtures/96/results/` |
| Hermes 98 fixture files | `apps/demo/fixtures/98/sections/` |
| Hermes 98 results | `apps/demo/fixtures/98/results/` |
| Findings | `docs/FINDINGS.md` |

## Architecture

- Preserve the existing separation between the decompiler and disassembler.
- Follow the existing module structure and package boundaries.
- Avoid unnecessary coupling between packages.
- Preserve existing public interfaces unless a change is explicitly requested.
- Prefer extending existing implementations over introducing parallel implementations.
- Do not introduce new abstractions without a clear technical justification.
- Keep Python compatibility with the project's declared minimum version.

## Hermes Bytecode Compatibility

- Bytecode version compatibility is a core project requirement.
- Preserve compatibility across supported Hermes bytecode versions.
- Do not assume that different bytecode versions share identical instruction formats, operands, or semantics.
- Verify opcode definitions, instruction formats, operand decoding, and version-specific behavior against appropriate Hermes references.
- Do not apply version-specific fixes globally unless the behavior is genuinely shared.
- Keep version-dependent logic explicit and maintainable.
- Do not silently change existing compatibility mappings.

Current React Native / Hermes bytecode reference mapping:

| React Native | HBC Version |
|---|---:|
| 0.71–0.73 | 93 |
| 0.74–0.83 | 96 |
| 0.84–0.86 | 98 |
| 0.87 | 99 |

Treat this table as the current project reference, not as an exhaustive compatibility guarantee. Verify new versions before extending it.

## Decompiler and Disassembler

- Preserve the distinction between disassembly and decompilation.
- Disassembly output should accurately represent bytecode instructions and operands.
- Decompilation should preserve program semantics as closely as possible.
- Do not prioritize aesthetically pleasing JavaScript output over semantic correctness.
- Preserve instruction ordering, control-flow relationships, and relevant metadata.
- Handle unsupported or unknown instructions explicitly rather than silently generating incorrect output.
- Avoid speculative opcode interpretations.
- Keep warnings and diagnostic messages meaningful and consistent.

## Fixture and Result Rules

- Treat `apps/code/testy/` as the original JavaScript source reference.
- Treat `sections/` directories as input fixtures.
- Treat `results/` directories according to their existing role in the test and decompilation workflow.
- Never assume that fixture files and result files are interchangeable.
- Preserve the separation between HBC 96 and HBC 98.
- When investigating a decompilation issue, identify the corresponding original source, fixture, and result files whenever available.
- Do not overwrite original source files or reference fixtures to make a decompiler test pass.
- Do not modify expected results merely to hide a regression.
- Verify the existing test workflow before regenerating result files.

## Testing and Verification

- Use the existing test infrastructure and project conventions.
- Main test command: `make test`.
- Inspect `Makefile`, `pyproject.toml`, and relevant test configuration before changing the test workflow.
- Do not assume optional development dependencies are installed.
- If a test cannot run because of a missing dependency or environment issue, report that limitation instead of treating it as a code failure.
- Run focused tests for the affected functionality before broader test suites.
- Preserve existing test coverage.
- Add regression tests for confirmed bug fixes when appropriate.
- Test version-specific behavior against the relevant HBC versions.

## Reference Implementations and Oracle

- Treat Hermes reference implementations and oracle outputs as validation sources.
- Do not modify reference outputs merely to make tests pass.
- Distinguish implementation defects from differences in reference versions or environments.
- When an oracle comparison fails, investigate the underlying instruction, version, and semantic difference before changing the implementation.
- Do not suppress or weaken existing comparisons without explicit approval.

## Projects and Test Fixtures

- Treat `projects/` as a collection of reference projects, fixtures, and test environments.
- Do not modify third-party project sources or dependency files unless explicitly required.
- Do not regenerate or replace reference artifacts without approval.
- Preserve existing project-specific configurations.
- Avoid including generated files, caches, virtual environments, and dependency directories in source changes.

## Dependencies and Environment

- Respect the Python version and dependency constraints declared in `pyproject.toml`.
- Do not upgrade, replace, or add dependencies without a clear technical reason and approval.
- Do not modify lock files or dependency configuration unnecessarily.
- Do not modify the user's virtual environment or global Python installation.
- Prefer the project's existing virtual environment and development workflow.

## Generated Files

- Do not deliver temporary outputs, caches, compiled artifacts, or generated files as source modifications.
- Preserve existing tracked files and user changes.
- Before running commands that may modify generated or tracked files, inspect their effects.
- Never delete or overwrite reference data without explicit approval.

## Findings Maintenance

- Findings are maintained in `docs/FINDINGS.md`.
- Keep `docs/FINDINGS.md` continuously synchronized with the current implementation.
- After every code change, review the relevant findings and determine whether they need to be added, updated, or removed.
- Automatically update `docs/FINDINGS.md` whenever an implementation change fixes, invalidates, introduces, or changes an existing finding.
- Do not wait for user approval to update findings.
- Only document verified findings. Do not record assumptions or unconfirmed observations as facts.
- Avoid duplicate findings.
- Preserve the existing document structure, terminology, and formatting.
- Do not rewrite unrelated findings.
- If no finding is affected, leave `docs/FINDINGS.md` unchanged.
- Include `docs/FINDINGS.md` among the modified files delivered according to `GLOBAL-RULES.md`.