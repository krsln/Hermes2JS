from hermes_decompiler.backend.analysis.cfg import CFG
from hermes_decompiler.backend.emit import JSEmitter
from hermes_decompiler.backend.transforms import StructuralAnalyzer
from hermes_decompiler.backend.transforms.cfg_passes import (
    ArrayDestructuringCfgPass, EnvArrayDestructuringCfgPass, GeneratorStateDispatchCfgPass,
    ConstantEdgeThreadingCfgPass, DecidedTestThreadingCfgPass, SharedReturnDuplicationCfgPass,
    TerminalTailRegionCopyCfgPass, SharedTailDuplicationCfgPass,
    TestConstantSinkCfgPass, FallThroughLayoutCfgPass,
    generator_dispatch,
)
from hermes_decompiler.backend.transforms.structurers import SequenceStructurer
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.frontend.batch_pipeline.tables import CreatorFacts
from hermes_decompiler.frontend.analysis import AnalysisState
from .RetryLadder import RetryLadder, _Rung

logger = get_logger(__name__)


class HermesAnalysis(AnalysisState, RetryLadder):
    """`AnalysisState` plus the code generation of one function: `generate_js` and the passes of one attempt."""

    @staticmethod
    def _resolve_generator_dispatch(cfg: CFG, creator_facts: CreatorFacts | None) -> tuple[str, bool] | None:
        """Rewrites a generator/async body's suspend/resume dispatch in `cfg`; returns why it may still be left raw.

        The reason is `(text, confirmed)`: `confirmed=False` is only a plausible explanation (no batch tables
        also means nobody knows whether this body is a generator at all), so the warning words the two cases
        differently."""
        unresolved_dispatch_reason: tuple[str, bool] | None = None

        if creator_facts is None:
            unresolved_dispatch_reason = (
                "no batch_tables were provided (see FileOperations.build_batch_tables), "
                "so if this body is a generator/async function its suspend-resume dispatch "
                "could not be detected or resolved",
                False,
            )
        elif creator_facts.is_generator:
            # Must run before verify()/compute_dominators()/compute_loops()
            # below: it can replace cfg.entry and cfg.blocks outright, and
            # every one of those would otherwise be computed against a CFG
            # shape this rewrite is about to discard. See
            # GeneratorStateDispatchCfgPass's module docstring for why this
            # has to happen at the CFG level at all, rather than as an
            # ordinary StructuralAnalyzer pass - the short version is that
            # unlike every other pass there, this one is gated on a fact
            # (`creator_facts`) no single CFG can determine about itself on
            # hbc97+ (see CreatorTable).
            dispatch = generator_dispatch.detect(cfg)

            if dispatch is not None:
                applied = GeneratorStateDispatchCfgPass(
                    cfg, dispatch, is_async=creator_facts.is_async,
                ).run()

                if applied:
                    logger.debug(
                        "Generator dispatch on env[%d] rewritten: %d suspend site(s).",
                        dispatch.resume_slot, len(dispatch.suspend_sites),
                    )
                else:
                    unresolved_dispatch_reason = (
                        "a generator/async dispatch chain was recognized but this "
                        "pass declined to fold it (see GeneratorStateDispatchCfgPass.run's "
                        "own all-or-nothing contract - logged above at DEBUG)",
                        True,
                    )
            else:
                # A resolved generator/async body with no recognized
                # dispatch - most likely a shape `generator_dispatch`
                # doesn't cover yet (`yield*`, an async generator, or
                # something else entirely). Left as the raw goto form;
                # worth knowing about rather than silently accepting.
                logger.debug(
                    "Function is a resolved generator/async body but no state-dispatch "
                    "machine was recognized in it; rendering the raw goto form.",
                )
                unresolved_dispatch_reason = (
                    "this is a resolved generator/async body whose suspend-resume dispatch "
                    "shape isn't one generator_dispatch.detect recognizes yet "
                    "(e.g. `yield*`, an async generator)",
                    True,
                )

        return unresolved_dispatch_reason

    @staticmethod
    def _run_layout_passes(cfg: CFG, rung: _Rung) -> None:
        """The CFG passes of one retry rung: the copies of shared returns/tails, then the layout fix-ups."""
        if rung.fallen_into_tails:
            cfg.fallen_into_copies = SharedTailDuplicationCfgPass(cfg).copy_fallen_into_tails()

        if rung.copies:
            SharedReturnDuplicationCfgPass(
                cfg, widen=rung.widen, statements=rung.statements, own_values=rung.own_values
            ).run()
            if rung.edge_threading:
                ConstantEdgeThreadingCfgPass(cfg).run()

            if rung.tail_copy:
                TerminalTailRegionCopyCfgPass(cfg).run()

            SharedTailDuplicationCfgPass(
                cfg, regions=rung.regions, per_predecessor=rung.per_predecessor, large=rung.large,
            ).run()

            if rung.decided_threading:
                DecidedTestThreadingCfgPass(cfg).run()

            if rung.constant_sink:
                TestConstantSinkCfgPass(cfg).run()

            FallThroughLayoutCfgPass(cfg).run()

        if rung.relocate_terminal_tails or rung.loop_stubs:
            FallThroughLayoutCfgPass(cfg).relocate_terminal_tails(loop_stubs=rung.loop_stubs)
        FallThroughLayoutCfgPass(cfg).bridge_remaining(everywhere=rung.bridge_everywhere)

    def _generate_js(
            self,
            verbose: bool,
            raw: bool,
            creator_facts: CreatorFacts | None,
            duplicate_returns: int,
            labeled_exits: bool = False,
    ) -> tuple[list[str], tuple[str, bool] | None]:
        # Clone every result before handing it to the CFG/structuring
        # passes below: those passes routinely reassign an OpcodeResult's
        # `.value`/`.statement`/`.terminator`/`.definition_used` in place
        # (see `OpcodeResult.clone`'s docstring for why that's otherwise
        # unsafe). Building the CFG from clones means those reassignments
        # land on throwaway wrappers instead of `self.results`, so this
        # method stays safe to call more than once against the same
        # `HermesAnalysis` - e.g. `Decompiler.render()` called for both
        # `raw=True` and `raw=False` output from one `build_context()`.
        rung = self._rung(duplicate_returns)

        results = [result.clone() for result in self.results]

        cfg = CFG.from_results(results, self.metadata.get("exception_handlers", []))

        # Why this function's own suspend/resume dispatch might still be
        # left in its raw, unstructured `goto`/`if (...) goto` form by the
        # time `JSEmitter` runs below - tracked here (reason, confirmed)
        # so the invalid-JS check after `JSEmitter.emit` can explain
        # *why*, not just *that*. `confirmed=False` means this is only a
        # plausible explanation (batch_tables being absent also means we
        # don't even know whether this body is a generator/async at
        # all), not a definite diagnosis - the warning below has to word
        # those two cases differently rather than asserting a cause this
        # function was never actually able to verify.
        unresolved_dispatch_reason = self._resolve_generator_dispatch(cfg, creator_facts)

        # `[a, b] = src` as one statement instead of the iterator-protocol
        # diamonds. Needs to see the final block order, after the generator
        # rewrite above, and before any analysis is computed.
        # A suspend-resume machine nothing recognised stays in its raw form: layout passes that only
        # relax for ordinary functions leave it alone.
        cfg.unresolved_dispatch = bool(unresolved_dispatch_reason and unresolved_dispatch_reason[1])
        ArrayDestructuringCfgPass(cfg).run()
        EnvArrayDestructuringCfgPass(cfg).run()
        self._run_layout_passes(cfg, rung)
        # The last rung also lets one loop exit be a `break` while others leave for the same block (LoopBreakStructurer).
        cfg.sibling_loop_exits = rung.sibling_loop_exits or self._force_sibling_exits
        cfg.refused_sibling_exits = False
        cfg.test_moved_past_code = False
        cfg.loop_stubs = rung.loop_stubs
        cfg.verify()
        cfg.compute_dominators()
        cfg.compute_post_dominators()

        # ShortCircuitConditionCfgPass (stage 1 of StructuralAnalyzer.build())
        # requires cfg.loop_analysis to distinguish ordinary short-circuit
        # conditions from loop rotation artifacts.
        #
        # A rotated loop may duplicate the same guard or continue condition at
        # different points in the loop. Both tests can jump forward to the same
        # exit, which could otherwise be incorrectly folded into `a || b`.
        #
        # Therefore, loop analysis must be computed before build() runs.
        cfg.compute_loops()

        self._lost_edges = 0
        self._skipped_joins = 0
        self._fallen_into_copies = 0
        self._refused_sibling_exits = False
        self._test_moved_past_code = False

        if raw:
            root = SequenceStructurer(cfg).run()
        else:
            root = StructuralAnalyzer(cfg).build()
            self._lost_edges = getattr(cfg, "lost_edges", 0)
            self._skipped_joins = cfg.skipped_joins
            self._fallen_into_copies = cfg.fallen_into_copies
            self._refused_sibling_exits = cfg.refused_sibling_exits
            self._test_moved_past_code = cfg.test_moved_past_code

        lines = JSEmitter(verbose).emit(root, labeled_exits=labeled_exits)

        # Raw output is the unstructured form on purpose: `goto`/`if (...) goto` there is expected, not a defect.
        return lines, unresolved_dispatch_reason

    @staticmethod
    def _warn_if_invalid_js(
            lines: list[str],
            unresolved_dispatch_reason: tuple[str, bool] | None,
    ) -> list[str]:
        """
        `StatementPrinter.visit_TerminatorJump`/`visit_TerminatorConditionalBranch`
        are the Printer's own fallback for a terminator no structurer
        pass claimed - `goto label_N;` / `if (...) goto label_N;`. Both
        are real Python-side output but neither is valid JavaScript
        syntax at all (`goto` isn't a JS keyword), so a caller that
        writes this straight to a `.js` file or feeds it to a JS parser
        gets a hard syntax error with no hint why.

        This is checked here, on the final emitted lines, rather than by
        asking every individual structurer pass whether it fully
        succeeded: `goto`/`label_` never appear in genuine output (no
        real JS construct this printer emits contains either token), so
        a plain substring scan is exact, and it catches every route to
        this shape in one place - not just the generator/async
        no-batch-context case this method's own caller already tracks a
        reason for (`unresolved_dispatch_reason`), but any other
        genuinely irreducible control flow a structurer pass simply
        doesn't cover yet.
        """
        if not any("goto label_" in line for line in lines):
            return lines

        if unresolved_dispatch_reason is not None:
            reason, confirmed = unresolved_dispatch_reason
            cause = reason if confirmed else f"possibly because {reason}"
        else:
            cause = (
                "this function's control flow could not be fully structured "
                "by any recognized loop/if/switch/try shape"
            )

        warning = [
            "// ⚠ WARNING: this output is NOT valid JavaScript.",
            f"// Cause: {cause}.",
            "// It contains raw `goto label_N;` / `if (...) goto label_N;` statements -",
            "// `goto` is not a JavaScript keyword, so this will fail to parse as-is.",
            "// If this is a generator/async function, re-run decompilation with batch_tables",
            "// built from the full section directory (FileOperations.build_batch_tables) so",
            "// its suspend/resume dispatch can be recognized before structuring runs.",
        ]

        logger.warning(
            "Emitted output contains unstructured `goto` statements and is not valid "
            "JavaScript (cause: %s).",
            cause,
        )

        return warning + lines
