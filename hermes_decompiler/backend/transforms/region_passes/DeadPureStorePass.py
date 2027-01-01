from __future__ import annotations

from hermes_decompiler.backend.analysis.cfg import BasicBlock
from hermes_decompiler.backend.analysis.RegionLiveness import RegionLiveness
from hermes_decompiler.backend.regions import (
    IfRegion,
    LoopRegion,
    SequenceRegion,
    SwitchRegion,
    TryRegion,
)
from hermes_decompiler.ir.expressions import (
    BinaryExpression,
    CallExpression,
    ConditionalExpression,
    Identifier,
    Literal,
    MemberExpression,
    NewExpression,
    UnaryExpression,
)
from hermes_decompiler.ir.statements import ExpressionStatement
from hermes_decompiler.ir.terminators import TerminatorConditionalBranch
from ._base import RegionPass

_ROUNDS = 4


class DeadPureStorePass(RegionPass):
    """Drops a printed `rN = <value>;` that nothing reads afterwards, when evaluating the value can do nothing else
    (`r0 = 0;`, `r5 = -1;`, `r2 = r3 === 0 ? 1 : -1;`).

    What a store leaves behind is decided by `RegionLiveness`, the liveness over the tree as it prints (F-31/F-140),
    not by the CFG. Only a printed, plain definition is a candidate (no `statement`, no inlined use, not pinned), and
    only a value made of literals, registers, and unary/binary/conditional operators over them: a member read can
    throw on `null`, a call or construction does work, and neither is dropped. Dropping one store can kill the
    store that fed it, so the walk repeats until nothing changes.
    """

    def run(self) -> None:
        for _ in range(_ROUNDS):
            liveness = RegionLiveness(self.graph.root)
            dropped = False

            for block in _blocks(self.graph.root):
                # A conditional jump no region took (it prints as a labeled `break` or a `goto`): the liveness does
                # not follow it, so what its block stores may be read where it lands (99/2859:
                # `r7 = true; if (r10) break L;`).
                jumps = isinstance(block.terminator, TerminatorConditionalBranch)

                for instr in list(block.instructions):
                    plain = _is_candidate(instr)

                    if plain and jumps or not plain and not _is_a_dead_call_shape(instr):
                        continue

                    live = liveness.live_after_instruction(instr)

                    if live is None or instr.dest_reg in live:
                        continue

                    if plain:
                        block.instructions.remove(instr)
                        dropped = True
                    else:
                        # The call stays, its result goes: `r3 = r2.push(x);` prints `r2.push(x);`.
                        instr.statement = ExpressionStatement(expression=instr.value)
                        instr.dest_reg = None

            if not dropped:
                return


def _is_a_dead_call_shape(instr) -> bool:
    return (
        instr.dest_reg is not None
        and isinstance(instr.value, (CallExpression, NewExpression, MemberExpression))
        and instr.statement is None
        and instr.terminator is None
        and not instr.definition_used
        and not instr.definition_pinned
        and not instr.handler.startswith("Put")
        and not _is_plain(instr.value)
        and not _is_an_environment_load(instr)
    )


def _is_candidate(instr) -> bool:
    return (
        instr.dest_reg is not None
        and instr.value is not None
        and instr.statement is None
        and instr.terminator is None
        and not instr.definition_used
        and (not instr.definition_pinned or isinstance(instr.value, Literal))
        and not instr.handler.startswith("Put")
        and not (isinstance(instr.value, Identifier) and instr.value.name == f"r{instr.dest_reg}")
        and (_is_plain(instr.value) or _is_an_environment_load(instr))
    )


# A slot of a closure environment is read like a variable: it cannot throw or run a getter.
_ENVIRONMENT_LOADS = frozenset({"LoadFromEnvironment", "LoadFromEnvironmentL"})

def _is_an_environment_load(instr) -> bool:
    return (
        instr.handler in _ENVIRONMENT_LOADS
        and isinstance(instr.value, MemberExpression)
        and isinstance(instr.value.obj, Identifier)
    )


# Reads of the closure environment chain: they do nothing but return it.
_ENVIRONMENT_READS = frozenset({"getEnvironment", "getParentEnvironment"})


def _is_plain(node) -> bool:
    if isinstance(node, (Literal, Identifier)):
        return True

    if isinstance(node, CallExpression):
        return isinstance(node.callee, Identifier) and node.callee.name in _ENVIRONMENT_READS and all(
            isinstance(argument, Literal) for argument in node.arguments
        )

    if isinstance(node, UnaryExpression):
        return node.operator != "delete" and _is_plain(node.operand)

    if isinstance(node, BinaryExpression):
        return _is_plain(node.left) and _is_plain(node.right)

    if isinstance(node, ConditionalExpression):
        return _is_plain(node.test) and _is_plain(node.consequent) and _is_plain(node.alternate)

    return False


def _blocks(root):
    stack = [root]

    while stack:
        node = stack.pop()

        if node is None:
            continue

        if isinstance(node, BasicBlock):
            yield node
        elif isinstance(node, SequenceRegion):
            stack.extend(node.children)
        elif isinstance(node, IfRegion):
            stack.extend((node.then_body, node.else_body))
        elif isinstance(node, LoopRegion):
            stack.append(node.body)
        elif isinstance(node, SwitchRegion):
            stack.extend(case.body for case in node.cases)
            stack.append(node.default_body)
        elif isinstance(node, TryRegion):
            stack.append(node.try_body)
            stack.extend(part.body for part in (node.catch, node.finally_) if part is not None)
