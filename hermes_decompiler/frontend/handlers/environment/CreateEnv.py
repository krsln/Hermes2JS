from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence, REG, UINT32
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.expressions import CallExpression, Identifier


# Reg8, Reg8, UInt32 (total size 6)
# DEFINE_OPCODE_3(CreateEnvironment, Reg8, Reg8, UInt32)
# DEFINE_OPCODE_1(CreateEnvironment, Reg8)
# Example: <CreateEnvironment>: <Reg8: 3, Reg8: 2, UInt32: 1>
class CreateEnvironment(OpcodeHandler):
    """
    Allocate a new lexical environment.

    Hermes uses environment objects to store variables
    captured by nested closures.
    """

    ARGUMENTS = (
        ArgsPattern(sequence(REG, REG, UINT32), "Reg8, Reg8, UInt32"),
        ArgsPattern(sequence(REG), "Reg8"),  # DEFINE_OPCODE_1
    )

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        dest_reg = int(match.group(1))

        expression = CallExpression(callee=Identifier(name="createEnvironment"), arguments=())

        # Always depth 0 by definition - this call IS what establishes
        # this function's own frame. See EnvironmentOriginTable's own
        # docstring for what "effective depth" means and why
        # GetParentEnvironment needs to know this happened at all.
        result = OpcodeResult(ctx.entry, value=expression, dest_reg=dest_reg, env_source=(0, None))
        ctx.analysis.add_result(result)

        return result


# Reg8, Reg8, UInt32 (total size 6)
# DEFINE_OPCODE_3(CreateInnerEnvironment, Reg8, Reg8, UInt32)
# Bytecode 96 only. Not used by apps/testy.
class CreateInnerEnvironment(CreateEnvironment):
    """A new environment nested in the one in the second register: printed like `CreateEnvironment`."""
