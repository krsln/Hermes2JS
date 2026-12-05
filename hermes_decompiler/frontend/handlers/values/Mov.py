from hermes_decompiler.ir import Expression
from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence, REG
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.expressions import Identifier, NewExpression, UndefinedLiteral


# Reg8, Reg8 (total size 2)
# DEFINE_OPCODE_2(Mov, Reg8, Reg8)
# Example: <Mov>: <Reg8: 1, Reg8: 6>
class Mov(OpcodeHandler):
    """Move value between registers: rX = rY"""

    ARGUMENTS = ArgsPattern(sequence(REG, REG), "Reg8, Reg8 (total size 2)")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        dest_reg, src_reg = map(int, match.groups())

        src = ctx.analysis.get_register_state(src_reg)

        if src is not None and isinstance(src.value, NewExpression):
            # A copy of a `new` object is the same object, not a second `new` (96/15130 `tag`:
            # `r0[0] = new Array(n)` stored one array, the loop filled another).
            expression: Expression = self.get_register_reference(ctx.analysis, src_reg)
        else:
            expression = self.get_register_expression(ctx.analysis, src_reg, keep_placeholder=True)

        if isinstance(expression, UndefinedLiteral) and getattr(ctx.analysis, 'is_generator_body', False):
            # Its own node: a repair that follows one write's value by identity must not find the register
            # the constant was loaded into (96/8059, `Mov r6, r2` of `r2 = undefined`). Generators only: elsewhere the
            # join repairs rely on the shared node (96/3206 `send`, `r21 = r7`).
            expression = UndefinedLiteral()

        if (
                src is not None
                and isinstance(expression, Identifier)
                and expression.name == f"r{dest_reg}"
                and ctx.analysis.is_join_value(src)
        ):
            # `if (r0 == null) r0 = r1; r1 = r0` (98/6705): the arm's `r1` inlined into the join read made
            # `r1 = r1`, which prints nothing, for a value that is `r0` on the path that skipped the arm.
            expression = self.get_register_reference(ctx.analysis, src_reg)

        # Carry env_source forward (see OpcodeResult's own docstring) -
        # a private-field/class-reference opcode several Movs downstream
        # from the GetEnvironment/GetParentEnvironment/LoadFromEnvironment
        # that actually set it still needs to trace back to it (see
        # CreateThis.py's own Mov of a placeholder for the same reasoning
        # applied to a different kind of value).
        src_state = ctx.analysis.get_register_state(src_reg)
        env_source = src_state.definition.env_source if src_state is not None else None

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=dest_reg, env_source=env_source)
        ctx.analysis.add_result(result)

        return result


# Reg32, Reg32 (total size 8)
# DEFINE_OPCODE_2(MovLong, Reg32, Reg32)
# Example:
class MovLong(Mov):
    pass
