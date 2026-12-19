from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence, REG
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.expressions import CallExpression, Identifier


# Reg8, Reg8 (total size 2)
# DEFINE_OPCODE_2(CoerceThisNS, Reg8, Reg8)
# Example: <CoerceThisNS>: <Reg8: 1, Reg8: 0>
# Not used by apps/testy.
class CoerceThisNS(OpcodeHandler):
    """The `this` of a non-strict function: `undefined`/`null` become the global object, a primitive its wrapper
    object, an object stays. Printed as a call of a pseudo function (like `__getPrototypeOfNoTraps__`), because
    JavaScript has no expression for the coercion."""

    ARGUMENTS = ArgsPattern(sequence(REG, REG), "Reg8, Reg8")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        dest_reg, source_reg = map(int, match.groups())

        expression = CallExpression(
            callee=Identifier(name="__coerceThisNS__"),
            arguments=(self.get_register_expression(ctx.analysis, source_reg),),
        )

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=dest_reg)
        ctx.analysis.add_result(result)

        return result
