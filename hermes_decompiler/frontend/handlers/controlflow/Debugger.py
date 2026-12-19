from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.statements import DebuggerStatement


# (total size 0)
# DEFINE_OPCODE_0(Debugger)
# Example: <Debugger>:
class Debugger(OpcodeHandler):
    """The `debugger;` statement. It has no operands and writes no register."""

    ARGUMENTS = ArgsPattern(sequence(), "no operands")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        result = OpcodeResult(ctx.entry, value=None, statement=DebuggerStatement(), dest_reg=None)
        ctx.analysis.add_result(result)

        return result
