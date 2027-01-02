from __future__ import annotations

from typing import TYPE_CHECKING

from hermes_decompiler.backend.analysis.cfg.BasicBlock import BasicBlock
from hermes_decompiler.backend.analysis.cfg.CFGVerifier import CFGVerifier
from hermes_decompiler.frontend.opcode import OpcodeResult

if TYPE_CHECKING:
    from hermes_decompiler.backend.analysis.dominance.DominatorTree import DominatorTree
    from hermes_decompiler.backend.analysis.dominance.PostDominatorTree import PostDominatorTree
    from hermes_decompiler.backend.analysis.loops.LoopAnalysis import LoopAnalysis


class CFG:
    # Set by the passes and the retry ladder that use them; declared here for the type checker only (no value:
    # an unset one is still absent, which `getattr(cfg, name, default)` readers rely on).
    duplicated_returns: bool
    folded_values: list
    unresolved_dispatch: bool
    sibling_loop_exits: bool
    refused_sibling_exits: bool
    test_moved_past_code: bool
    loop_stubs: bool
    finally_copy_addresses: set

    def __init__(self) -> None:
        self.loop_analysis: "LoopAnalysis | None" = None
        self.blocks: list[BasicBlock] = []

        self.entry: BasicBlock | None = None

        self.dominator_tree: "DominatorTree | None" = None
        self.post_dominator_tree: "PostDominatorTree | None" = None

        self.exception_handlers: list[dict] = []

        # `if`s whose arm jumps over what the tree runs behind them, and the blocks copied for them (F-435).
        self.skipped_joins: int = 0
        # Blocks whose conditional jump no `if` may take the place of: it has to stay a jump (F-469). Each maps to
        # the block that jump leaves to (F-472).
        self.kept_exits: dict[BasicBlock, BasicBlock] = {}
        # (blocks a kept exit goes past, the block it goes to): code that does not run on every way there (F-471).
        self.skipped_by_exits: list[tuple[list[BasicBlock], BasicBlock]] = []
        self.fallen_into_copies: int = 0

        # (copy, replacement) pairs the merge folds recorded; applied by `apply_reread_repoints`.
        self.reread_repoints: list[tuple] = []

        # dest_reg -> [(address, BasicBlock, OpcodeResult), ...]
        # Entries are stored in program order. Unlike
        # HermesAnalysis.registers, this preserves every register
        # definition along with the BasicBlock where it occurs, rather
        # than only the latest definition.
        #
        # CFGBuilder populates this mapping in a single pass for
        # reaching-definition-style queries, such as detecting loop
        # induction registers and distinguishing initializers from
        # updates.
        self.reg_definitions: dict[
            int, list[tuple[int, BasicBlock, OpcodeResult]]
        ] = {}

    def allocate_block_id(self) -> int:
        """A block id no block has had so far, synthetic blocks that never joined `blocks` included.

        `max(b.id for b in cfg.blocks) + 1` hands out the id of a synthetic block again (a loop `break` or a labeled
        exit lives in the region tree only): two blocks with one id are one key of `RegionGraph.block_owner`, and
        the second silently drops out of every pass (99/12858: the merged `return r0` was never resolved)."""
        self._last_block_id = max(getattr(self, "_last_block_id", 0), max((b.id for b in self.blocks), default=0)) + 1

        return self._last_block_id

    @classmethod
    def from_results(cls, results: list[OpcodeResult], exception_handlers: list[dict] | None = None) -> "CFG":
        from hermes_decompiler.backend.analysis.cfg.CFGBuilder import CFGBuilder

        return CFGBuilder().build(results, exception_handlers or [])

    def verify(self) -> None:
        CFGVerifier(self).verify()

    def compute_dominators(self) -> None:
        from hermes_decompiler.backend.analysis.dominance.DominatorTree import DominatorTree

        dominator_tree = DominatorTree(self)
        dominator_tree.compute()
        self.dominator_tree = dominator_tree

    def compute_post_dominators(self) -> None:
        from hermes_decompiler.backend.analysis.dominance.PostDominatorTree import PostDominatorTree

        post_dominator_tree = PostDominatorTree(self)
        post_dominator_tree.compute()
        self.post_dominator_tree = post_dominator_tree

    def compute_loops(self) -> None:
        from hermes_decompiler.backend.analysis.loops.LoopAnalysis import LoopAnalysis

        loop_analysis = LoopAnalysis(self)
        loop_analysis.compute()
        self.loop_analysis = loop_analysis
