from __future__ import annotations

from typing import Any

from hermes_decompiler.backend.analysis.flow_audit import count_lost_edges
from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.regions import RegionGraph
from hermes_decompiler.backend.transforms.shared import apply_reread_repoints
from hermes_decompiler.backend.transforms.cfg_passes import (
    RedundantRestoreCfgPass,
    ShortCircuitConditionCfgPass,
    ValueConditionFoldCfgPass,
)
from hermes_decompiler.backend.transforms.region_passes import (
    BooleanChainRegionPass,
    ConditionalExpressionRegionPass,
    UnfoldedMergeRepairPass,
    ConditionalContinueRegionPass,
    LoopExitBreakRegionPass,
    GuardExitRegionPass,
    LoopCarriedDefinitionPass,
    DeadThisPlaceholderPass,
    DeadMovEliminationPass,
    FreshValueCopyFoldPass,
    DeadPureStorePass,
    DeadUndefinedStorePass,
    EmptyIfArmRegionPass,
    FlowSnapshot,
    ForEachRegionPass,
    GeneratorStateMachineRegionPass,
    ResumedReturnCollapseRegionPass,
    InductionVariableNamingPass,
    ConstantConditionRegionPass,
    NestedIfMergeRegionPass,
    IfTailMergeRegionPass,
    LoopConditionRegionPass,
    LoopContinueRegionPass,
    LoopGuardInitializerPass,
    LoopInductionAliasPass,
    LoopUpdateFoldPass,
    NullishAssignmentRegionPass,
    RedundantJumpRegionPass,
    SwitchLoopBreakRegionPass,
    ReturnValueResolutionPass,
    TrailingReturnRegionPass,
)
from hermes_decompiler.backend.transforms.structurers import (
    SequenceStructurer,
    LoopStructurer,
    LoopBreakStructurer,
    LoopLabeledExitStructurer,
    IfStructurer,
    TryStructurer,
    SwitchStructurer,
)
from hermes_decompiler.backend.transforms.structurers.if_structurer import restore_dropped_case_jumps
from hermes_decompiler.core.logging import get_logger
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch, TerminatorSwitch

logger = get_logger(__name__)

# The order dependencies of `StructuralAnalyzer.build`, as data: (earlier, later, why). The reasons are the ones the
# comments in `build` give; `tests/test_pass_order.py` checks that every name is a pass `build` runs and that each
# pair is in this order, so moving or renaming a pass fails a test instead of changing output silently (F-384).
# Passes without a pair here have no dependency their comments name.
PASS_ORDER: tuple[tuple[str, str, str], ...] = (
    ("RedundantRestoreCfgPass", "ValueConditionFoldCfgPass", "reads the bytecode before any fold takes a register write out of a block"),
    ("ValueConditionFoldCfgPass", "SequenceStructurer", "CFG passes run first, before any region exists"),
    ("ShortCircuitConditionCfgPass", "SequenceStructurer", "CFG passes run first, before any region exists"),
    ("LoopStructurer", "LoopBreakStructurer", "the break structurer reads the loops the first one built"),
    ("LoopBreakStructurer", "IfStructurer", "an `if` would otherwise claim the loop exit"),
    ("LoopLabeledExitStructurer", "IfStructurer", "an `if` would otherwise claim the labeled exit"),
    ("IfStructurer", "TryStructurer", "if nesting is established before try/catch"),
    ("IfStructurer", "SwitchStructurer", "comparison chains arrive as IfRegions"),
    ("IfTailMergeRegionPass", "BooleanChainRegionPass", "hoist the duplicated tail before shapes are matched"),
    ("IfTailMergeRegionPass", "ConditionalExpressionRegionPass", "hoist the duplicated tail before shapes are matched"),
    ("IfTailMergeRegionPass", "NullishAssignmentRegionPass", "hoist the duplicated tail before shapes are matched"),
    ("IfTailMergeRegionPass", "LoopConditionRegionPass", "see the ordering comment of LoopConditionRegionPass"),
    ("BooleanChainRegionPass", "ConditionalExpressionRegionPass", "arms must already hold folded `&&`/`||` conditions"),
    ("BooleanChainRegionPass", "UnfoldedMergeRepairPass", "repairs only what every fold pass left as an `if`"),
    ("ConditionalExpressionRegionPass", "UnfoldedMergeRepairPass", "repairs only what every fold pass left as an `if`"),
    ("NullishAssignmentRegionPass", "UnfoldedMergeRepairPass", "repairs only what every fold pass left as an `if`"),
    ("IfStructurer", "LoopConditionRegionPass", "inner conditions are clean IfRegion conditions only after it"),
    ("SwitchStructurer", "LoopConditionRegionPass", "inner conditions are clean SwitchRegion conditions only after it"),
    ("LoopConditionRegionPass", "LoopGuardInitializerPass", "needs loop.update/initializer populated"),
    ("LoopContinueRegionPass", "LoopUpdateFoldPass", "the fold is only sound for a body without a `continue`"),
    ("LoopExitBreakRegionPass", "SwitchLoopBreakRegionPass", "names every `break` written before it"),
    ("ConditionalContinueRegionPass", "SwitchLoopBreakRegionPass", "names every `break` written before it"),
    ("SwitchLoopBreakRegionPass", "DeadPureStorePass", "the named `break` decides what is read behind it"),
    ("FreshValueCopyFoldPass", "LoopUpdateFoldPass", "a fall-through `continue` is gone and the body's copies are final"),
    ("LoopConditionRegionPass", "LoopInductionAliasPass", "needs loop.update/initializer populated"),
    ("LoopInductionAliasPass", "ForEachRegionPass", "unaliased registers keep its register walk on the right candidate"),
    ("LoopGuardInitializerPass", "ForEachRegionPass", "unaliased registers keep its register walk on the right candidate"),
    ("LoopStructurer", "ForEachRegionPass", "reclassifies a loop an earlier pass built"),
    ("TryStructurer", "ForEachRegionPass", "reclassifies a loop an earlier pass built"),
    ("LoopConditionRegionPass", "ForEachRegionPass", "the header terminator must already be `loop.condition`"),
    ("LoopConditionRegionPass", "GeneratorStateMachineRegionPass", "a folded yield disturbs block adjacency"),
    ("LoopInductionAliasPass", "GeneratorStateMachineRegionPass", "a folded yield disturbs block adjacency"),
    ("ForEachRegionPass", "GeneratorStateMachineRegionPass", "folding first corrupted for-of recognition (15185)"),
    ("DeadMovEliminationPass", "FreshValueCopyFoldPass", "the copy fold relies on the dead copies being gone"),
    ("DeadMovEliminationPass", "DeadUndefinedStorePass", "needs liveness after every pass that rewrites reads"),
    ("FreshValueCopyFoldPass", "DeadUndefinedStorePass", "can expose more dead stores"),
    ("DeadUndefinedStorePass", "DeadPureStorePass", "its stores are gone, so what they fed can go too"),
    ("FreshValueCopyFoldPass", "DeadPureStorePass", "the folds are final: a dead store has no later reader"),
    ("DeadPureStorePass", "EmptyIfArmRegionPass", "an arm only a dead store filled prints nothing"),
    ("DeadPureStorePass", "TrailingReturnRegionPass", "that pass still sees the return as a read"),
    ("ReturnValueResolutionPass", "TrailingReturnRegionPass", "turns `return r0;` into `return undefined;` first"),
    ("DeadMovEliminationPass", "TrailingReturnRegionPass", "that pass still sees the return as a read"),
    ("ReturnValueResolutionPass", "EmptyIfArmRegionPass", "must see the final result of the passes above"),
    ("DeadMovEliminationPass", "EmptyIfArmRegionPass", "must see the final result of the passes above"),
    ("FreshValueCopyFoldPass", "EmptyIfArmRegionPass", "must see the final result of the passes above"),
    ("DeadUndefinedStorePass", "EmptyIfArmRegionPass", "must see the final result of the passes above"),
    ("TrailingReturnRegionPass", "EmptyIfArmRegionPass", "must see the final result of the passes above"),
    ("EmptyIfArmRegionPass", "ConstantConditionRegionPass", "drop the empty arms before folding constants"),
    ("EmptyIfArmRegionPass", "NestedIfMergeRegionPass", "needs the empty arms gone first"),
)

# Runs after everything else: it names variables from what the passes before it left.
LAST_PASS = "InductionVariableNamingPass"

# Terminators that should always be consumed by a structurer.
# If one remains after build(), the CFG shape was not recognized and
# will be emitted as a raw goto/switch instead of structured JS.
#
# Jump, Return, and Throw are intentionally excluded because they are
# valid leaf terminators and do not indicate an incomplete structure.
_UNSTRUCTURED_TERMINATOR_KINDS = (TerminatorConditionalBranch, TerminatorSwitch)


class StructuralAnalyzer:
    """
    Builds the structured representation from a CFG.

    The pipeline has three stages:

        1. CFG passes
           Rewrite the CFG before region construction.

        2. Structurers
           Convert CFG blocks into the region tree.

        3. Region passes
           Fold or extract expressions from the completed region tree.

    This class is the single entry point for all structural passes.
    Passes are invoked here in dependency order so that each stage only
    operates on the representation produced by the previous stage - and,
    within a stage, several passes have real correctness dependencies on
    each other's output, not just a conventional ordering. Each call
    below documents its own "must run after X" reasoning inline; when
    adding a new pass, place it where its actual data dependency lives
    rather than at the end of its stage by default.
    """

    def __init__(self, cfg) -> None:
        self.cfg = cfg

    def build(self) -> Any:
        flow = self._run_cfg_passes()
        root, graph = self._run_structurers()
        self._run_region_passes(root, graph, flow)

        # ---- Diagnostics ------------------------------------------------

        self._audit_unstructured_blocks(root, graph, self.cfg)

        # Read by `HermesAnalysis.generate_js`: a goto-free tree that lost a path gets the same
        # retries (private copies of shared returns/tails) as one that printed a `goto`.
        self.cfg.lost_edges = count_lost_edges(root, self.cfg)

        return root

    def _run_cfg_passes(self) -> FlowSnapshot:
        """Stage 1: rewrites the CFG before any region exists; returns the flow snapshot the region passes read."""

        # ---- 1. cfg_passes --------------------------------------------

        # Collapses a chain of single-purpose test blocks that share a
        # branch target (the CFG-level encoding of a pure control-flow
        # `&&`/`||`, e.g. `if (a||b) { ... }`) into one block with a
        # combined condition. Must run FIRST before any region exists:
        # it operates on raw block/edge shape, and once IfStructurer
        # has built an IfRegion around one of these blocks, the merge
        # this pass performs can no longer be expressed as a simple
        # CFG edit.
        # A value diamond that is only tested becomes one test block first.
        # Counted BEFORE the fold: it removes blocks too, and the analyses below must be redone for them.
        blocks_before = len(self.cfg.blocks)

        # FIRST, on the bytecode as it is: a restore `rA = rB` that changes nothing goes (its save dies later).
        RedundantRestoreCfgPass(self.cfg).run()
        ValueConditionFoldCfgPass(self.cfg).run()
        ShortCircuitConditionCfgPass(self.cfg).run()

        if len(self.cfg.blocks) != blocks_before:
            # A folded-away or merged-away test block that sat in a loop is still a member of the
            # loop (and a node of the dominator trees) the analyses found earlier.
            alive = set(self.cfg.blocks)

            for handler in getattr(self.cfg, "exception_handlers", []):
                handler["try_blocks"] = [b for b in handler["try_blocks"] if b in alive]

            self.cfg.compute_dominators()
            self.cfg.compute_post_dominators()
            self.cfg.compute_loops()

        self.cfg.loop_analysis.include_protected_blocks()

        flow = FlowSnapshot(self.cfg)

        return flow

    def _run_structurers(self) -> tuple[Any, RegionGraph]:
        """Stage 2: the CFG blocks become the region tree."""

        # ---- 2. structurers -------------------------------------------
        root = SequenceStructurer(self.cfg).run()
        graph = RegionGraph(root)

        LoopStructurer(graph, self.cfg).run()

        # LoopBreakStructurer must run after LoopStructurer so it can
        # distinguish loop-internal blocks from loop exit targets.
        # It must also run before IfStructurer, which could otherwise
        # consume the break-test block as an ordinary conditional.
        LoopBreakStructurer(graph, self.cfg).run()

        # Handles exits that cross one or more enclosing loops and
        # therefore require a labeled break/continue.
        #
        # This must remain before IfStructurer for the same reason as
        # LoopBreakStructurer: once the block is consumed by an IfRegion,
        # the loop-level exit can no longer be recognized reliably.
        LoopLabeledExitStructurer(graph, self.cfg).run()

        # Builds IfRegions out of whatever conditional branches the
        # loop-exit structurers above didn't already claim. Must run
        # after both of them for the shared reason noted on each:
        # once a block is folded into an IfRegion here, its original
        # branch is gone, so a loop-exit shape that IfStructurer
        # reaches first can never be recovered as a `break`/`continue`
        # afterward - only ever as a plain (and, for a labeled exit,
        # WRONG) nested `if`.
        IfStructurer(graph, self.cfg).run()

        # Try regions may cover only part of a loop iteration, so loop
        # and if nesting must already be established before try/catch
        # ranges are identified.
        TryStructurer(graph, self.cfg).run()

        # SwitchStructurer handles both raw switch terminators and
        # comparison chains already converted into IfRegions.
        SwitchStructurer(graph, self.cfg).run()

        # A `case` test the if-fold left to the `switch` pass that did not get one keeps its jump (F-179).
        restore_dropped_case_jumps(graph, self.cfg)

        return root, graph

    def _run_region_passes(self, root, graph: RegionGraph, flow: FlowSnapshot) -> None:
        """Stage 3: folds and extracts expressions in the finished tree (the order is pinned by `PASS_ORDER`).

        Four steps, run in this order: `_fold_expression_passes`, `_run_loop_passes`, `_run_value_passes`,
        `_run_cleanup_passes`."""

        self._fold_expression_passes(graph, flow)
        self._run_loop_passes(graph, flow)
        self._run_value_passes(graph, flow)
        self._run_cleanup_passes(graph)

    def _fold_expression_passes(self, graph: RegionGraph, flow: FlowSnapshot) -> None:
        """Stage 3a: `&&`/`||`, ternaries and the folds that repair what they leave."""

        # Must run before BooleanChainRegionPass/ConditionalExpressionRegionPass/
        # NullishAssignmentRegionPass: those look for specific
        # then/else body SHAPES, so a duplicated tail Hermes copied
        # into both branches should already be hoisted out (leaving
        # each branch with just its OWN distinct content) before any
        # of them tries to interpret what's left. Must ALSO run before
        # LoopConditionRegionPass - see that pass's own ordering
        # comment below.
        IfTailMergeRegionPass(graph, self.cfg).run()

        BooleanChainRegionPass(graph, self.cfg).run()  # `&&`/`||` (e.g. a bare-if (a || b) { ... }

        # Must run after BooleanChainRegionPass: a then/else arm's own
        # condition may itself be an unfolded `&&`/`||` chain that
        # needs collapsing first, so this pass can read clean,
        # already-folded conditions instead of having to fold
        # sub-chains itself.
        ConditionalExpressionRegionPass(graph, self.cfg).run()  # ternary

        # No ordering dependency on the other region_passes - matches
        # a narrow, self-contained `if (x == null) { x = v; }` shape
        # and only ever touches the one IfRegion it folds.
        NullishAssignmentRegionPass(graph, self.cfg).run()

        # After EVERY fold pass: it repairs only the merges they left as an `if`.
        UnfoldedMergeRepairPass(graph, self.cfg, flow).run()

        # The later reads of a merged literal or name (F-412), now that no fold can mistake them.
        apply_reread_repoints(self.cfg, graph.root)

        # A register a loop overwrites and the code after it reads by name.
        LoopCarriedDefinitionPass(graph, self.cfg).run()

        # Placeholders nothing consumed or reads (see the pass docstring).
        DeadThisPlaceholderPass(graph, self.cfg).run()


    def _run_loop_passes(self, graph: RegionGraph, flow: FlowSnapshot) -> None:
        """Stage 3b: loop condition, induction, `continue`/`break` and `for-of`/`for-in`."""

        # Must run after IfStructurer/SwitchStructurer, not just after
        # the loop structurers above: for a `for` loop, the body's own
        # inner conditions (e.g. `if (i === 3) continue;`) are only
        # available as clean IfRegion/SwitchRegion conditions once
        # those two have already run - beforehand they're still raw
        # BasicBlock terminators. LoopInductionAliasPass (right below)
        # depends on that same ordering to repoint those conditions,
        # not just this pass's own condition/initializer/update
        # extraction.
        LoopConditionRegionPass(graph, self.cfg, flow).run()

        # Must run right after LoopConditionRegionPass (needs
        # loop.update/loop.initializer already populated to know the
        # induction register's identity. See its own docstring for
        # why it derives that from metadata rather than position) and
        # before ForEachRegionPass (fewer, unaliased registers make
        # that pass's own register-resolution walk less likely to
        # land on the wrong candidate).
        LoopGuardInitializerPass(graph, self.cfg).run()
        LoopInductionAliasPass(graph, self.cfg).run()

        # Converts residual unconditional jumps to the loop latch into
        # a `continue` statement. This requires the final If/Loop nesting.
        LoopContinueRegionPass(graph, self.cfg).run()

        # `while (true) { try { ...; break } catch { } }`: the way out of the body is a jump to the code after the loop.
        LoopExitBreakRegionPass(graph, self.cfg).run()

        # `if (c) continue;` compiled as a conditional branch back to the loop.
        ConditionalContinueRegionPass(graph, self.cfg).run()

        # `if (c) return x;` whose exit block was laid out after the guarded code.
        GuardExitRegionPass(graph, self.cfg).run()

        # Drops a bare unconditional-Jmp block whose target is simply
        # the very next sibling block that already executes right
        # after it - the trampoline blocks LoopLabeledExitStructurer's
        # address-chasing walks through but doesn't itself remove
        # (see that structurer's `_chase_trampoline_address` and this
        # pass's own docstring). No ordering dependency on
        # LoopContinueRegionPass - grouped here only because both
        # clean up leftover TerminatorJump-only blocks.
        RedundantJumpRegionPass(graph, self.cfg).run()

        # A loop `break` inside a `switch` needs the loop's name; after every pass above that writes a `break`.
        SwitchLoopBreakRegionPass(graph, self.cfg).run()

        # Reclassifies a plain `while` LoopRegion as `for-of`/`for-in`
        # by matching a fixed IteratorNext/GetNextPName instruction
        # sequence at the loop header. Must run after LoopStructurer,
        # TryStructurer, AND LoopConditionRegionPass - the last
        # because it relies on the header's terminator already having
        # been consumed into `loop.condition`, so the header's first
        # remaining instruction is reliably the iterator call and
        # nothing else. Ordering relative to LoopInductionAliasPass/
        # LoopContinueRegionPass doesn't matter; neither touches the
        # header's leading instruction the way this pass needs to.
        ForEachRegionPass(graph, self.cfg).run()


    def _run_value_passes(self, graph: RegionGraph, flow: FlowSnapshot) -> None:
        """Stage 3c: generator state machines and the passes that resolve or drop register values."""

        # Collapses the raw StartGenerator/ResumeGenerator/SaveGenerator/
        # CompleteGenerator state machine (see the opcode handlers' own
        # docstrings, and this pass's own docstring for the exact
        # shape) into plain `yield value;` statements. Must run after
        # every loop-shape pass above (LoopConditionRegionPass/
        # LoopInductionAliasPass/ForEachRegionPass in particular):
        # folding a yield sitting inside a loop body first can disturb
        # block adjacency those passes still depend on to recognize the
        # loop's real shape - confirmed by tracing asyncLoopTest/
        # section_15185 (an `await` inside a `for...of` body), where
        # running this pass BEFORE ForEachRegionPass corrupted the
        # loop's for-of recognition and its synthesized iterator-
        # cleanup try/finally entirely. No ordering dependency on
        # ReturnValueResolutionPass below (in either direction): that
        # pass now explicitly refuses to inline a YieldExpression/
        # AwaitExpression across a Return/Throw statement boundary
        # regardless of which pass ran first - see its own docstring
        # and the identity-sensitive-expression check in
        # `_resolve_register`.
        GeneratorStateMachineRegionPass(graph, self.cfg).run()
        ResumedReturnCollapseRegionPass(graph, self.cfg).run()

        # Folds a bare `return rN;`/`throw rN;` (see Ret.py/Throw.py's
        # own opcode-handler docstrings) back into its defining
        # expression, now that real CFG predecessor edges are
        # available to verify every reaching definition agrees. No
        # ordering dependency on any other region pass here - it only
        # reads `block.predecessors`/`.instructions`, which none of
        # the passes above rewrite in a way this one's own
        # reaching-definition walk would be misled by; placed last so
        # it sees the fully-settled block contents (e.g. induction
        # aliasing already resolved by LoopInductionAliasPass) rather
        # than a still-aliased register name.
        ReturnValueResolutionPass(graph, self.cfg, flow).run()

        # Removes a dead `rN = rM;` register-copy instruction (see its
        # own docstring for the concrete motivating case -
        # forOfTest/section_15092's leftover `r4 = r3`). No ordering
        # dependency on anything above: it only ever deletes an
        # instruction outright, never rewrites one, so it can't affect
        # any earlier pass's own analysis - placed last so it sees
        # every register copy any earlier pass may have left behind
        # (e.g. ForEachRegionPass's own for-of/for-in binding setup)
        # rather than risking a copy some earlier pass still expected
        # to find in place.
        DeadMovEliminationPass(graph, self.cfg).run()
        FreshValueCopyFoldPass(graph, self.cfg).run()

        # The fold is only sound for a body without a printed `continue`: it must see the loop after the passes that
        # dissolve a fall-through `continue loop_N` (96/10224) and after the copies are folded.
        LoopUpdateFoldPass(graph, self.cfg).run()


        # Removes the function-entry `rN = undefined;` of a binding whose real
        # value is assigned later (Hermes initialises every local). Needs real
        # liveness over the CFG, so it sits after every pass that still
        # rewrites reads (and after the one above, which can expose more).
        DeadUndefinedStorePass(graph, self.cfg, flow).run()


    def _run_cleanup_passes(self, graph: RegionGraph) -> None:
        """Stage 3d: drops what the passes above left empty, and names the loop variables (last)."""

        # Drops a `rN = 0;`-like store of a plain value that nothing reads afterwards (RegionLiveness).
        DeadPureStorePass(graph, self.cfg).run()

        # Drops the function's own final `return undefined;` (falling off
        # the end of a JS function already IS that). Needs
        # ReturnValueResolutionPass above to have turned `return r0;` into
        # `return undefined;` first; placed after DeadMovEliminationPass so
        # that pass still sees the return as a read of its register.
        TrailingReturnRegionPass(graph, self.cfg).run()

        # Drops `if` arms that print nothing, which the passes above leave
        # behind once they have folded or removed what the arm held: it
        # must see their final result, so it comes after all of them.
        EmptyIfArmRegionPass(graph, self.cfg).run()

        # `if (0) { dead } else { live }` over a literal left by a threaded constant edge.
        ConstantConditionRegionPass(graph, self.cfg).run()

        # `if (A) { if (B) { X } }` -> `if (A && B) { X }`; needs the empty arms gone first.
        NestedIfMergeRegionPass(graph, self.cfg).run()

        # Purely cosmetic, purely presentational - must be the very LAST
        # transform pass. It rewrites a for-loop's induction register into
        # an explicit `i`/`j`/`k` AssignmentExpression with dest_reg cleared
        # (see its own docstring), so anything running after it that keys
        # off a register NUMBER would silently stop matching.
        InductionVariableNamingPass(graph, self.cfg).run()


    @staticmethod
    def _audit_unstructured_blocks(root, graph: RegionGraph, cfg) -> None:
        """
        Report blocks that still contain a conditional or switch
        terminator after all structurers have run.

        Such blocks indicate a CFG shape that was not recognized by the
        structuring pipeline and will be emitted as a raw goto/switch.

        Conditional branches additionally report the relationship between
        the source block and its target:

        - Same region:
          Unexpected; the branch should normally have been consumed.

        - Different region:
          Likely a cross-branch or tail-merged block that is not handled
          by the current structurers.

        - No owner or unknown target:
          Indicates an inconsistent or incomplete CFG.
        """

        unresolved: list[BasicBlock] = sorted(
            (
                block for block in root.covered_blocks
                if isinstance(block.terminator, _UNSTRUCTURED_TERMINATOR_KINDS)
            ),
            key=lambda block: block.id,
        )

        if not unresolved:
            return

        address_to_block = {block.address: block for block in cfg.blocks}

        def describe(block: BasicBlock) -> str:
            terminator = block.terminator
            own_owner = graph.owner(block)

            if not isinstance(terminator, TerminatorConditionalBranch):
                # TerminatorSwitch has no single target to resolve.
                return f"block {block.id} (0x{block.address:x})"

            target_block = address_to_block.get(terminator.target)

            if target_block is None or not isinstance(target_block, BasicBlock):
                return (
                    f"block {block.id} (0x{block.address:x}) -> target "
                    f"0x{terminator.target:x} doesn't match any known block"
                )

            target_owner = graph.owner(target_block)

            if target_owner is None:
                relation = "target has no region owner (already consumed/detached?)"
            elif target_owner is own_owner:
                relation = "target IS a sibling in the same region - unexpected, investigate"
            else:
                relation = "target belongs to a DIFFERENT region (likely cross-branch/tail-merged code)"

            return (
                f"block {block.id} (0x{block.address:x}) -> goto "
                f"block {target_block.id} (0x{target_block.address:x}): {relation}"
            )

        details = "; ".join(describe(b) for b in unresolved)
        logger.warning(
            "%d block(s) were not fully structured by any structurer and "
            "will render as raw goto/switch statements: %s",
            len(unresolved), details,
        )
