from hermes_decompiler.ir import Expression
from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence, REG, UINT8
from hermes_decompiler.frontend.handlers.shared import define_non_enumerable, fold_object_property
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.Operators import AssignmentOperator
from hermes_decompiler.ir.expressions import AssignmentExpression, MemberExpression


# Reg8, Reg8, Reg8 (total size 3)
# DEFINE_OPCODE_3(PutByVal, Reg8, Reg8, Reg8)
# Example: <PutByVal>: <Reg8: 98, Reg8: 2, Reg8: 0>
class PutByVal(OpcodeHandler):
    """Set an existing own property identified at a slot index."""

    ARGUMENTS = ArgsPattern(sequence(REG, REG, REG), "Reg8, Reg8, Reg8 (total size 3)")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        obj_reg, key_reg, value_reg = map(int, match.groups())

        left = MemberExpression(
            obj=self.get_member_base_expression(ctx.analysis, obj_reg),
            prop=self.get_register_expression(ctx.analysis, key_reg),
            computed=True,
        )
        right = self.get_register_expression(ctx.analysis, value_reg)

        expression = AssignmentExpression(left=left, operator=AssignmentOperator.ASSIGN, right=right)

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=None)
        ctx.analysis.add_result(result)

        return result


# Reg8, Reg8, Reg8 (total size 3)
# DEFINE_OPCODE_3(PutByValLoose, Reg8, Reg8, Reg8)
# Example: <PutByValLoose>: <Reg8: 3, Reg8: 2, Reg8: 4>
class PutByValLoose(PutByVal):
    """
    Set a property by value. Constant string values should instead use GetById
    (unless they are array indices according to ES5.1 section 15.4, in which
    case this is still the right opcode)
    """
    pass


# Reg8, Reg8, Reg8 (total size 3)
# DEFINE_OPCODE_3(PutByValStrict, Reg8, Reg8, Reg8)
# Example: <PutByValStrict>: <Reg8: 2, Reg8: 3, Reg8: 1>
class PutByValStrict(PutByVal):
    pass


# Reg8, Reg8, Reg8, Reg8, UInt8 (total size 5)
# DEFINE_OPCODE_5(PutByValWithReceiver, Reg8, Reg8, Reg8, Reg8, UInt8)
class PutByValWithReceiver(OpcodeHandler):
    """
    Property store with an explicit receiver (used by super/proxy semantics).

    Current IR does not distinguish receiver-based stores, therefore the
    receiver register and cache index are parsed but ignored.
    """

    ARGUMENTS = ArgsPattern(sequence(REG, REG, REG, REG, UINT8), "Reg8, Reg8, Reg8, Reg8, UInt8 (total size 5)")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        obj_reg, key_reg, value_reg, _receiver_reg, _cache_index = map(
            int, match.groups()
        )

        left = MemberExpression(
            obj=self.get_member_base_expression(ctx.analysis, obj_reg),
            prop=self.get_register_expression(ctx.analysis, key_reg),
            computed=True,
        )

        right = self.get_register_expression(ctx.analysis, value_reg)

        expression = AssignmentExpression(
            left=left,
            operator=AssignmentOperator.ASSIGN,
            right=right,
        )

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=None)
        ctx.analysis.add_result(result)
        return result


# Reg8, Reg8, Reg8, UInt8 (total size 4)
# DEFINE_OPCODE_4(PutOwnByVal, Reg8, Reg8, Reg8, UInt8)
# Example: <PutOwnByVal>: <Reg8: 4, Reg8: 11, Reg8: 3, UInt8: 1>
class PutOwnByVal(OpcodeHandler):
    """
    Define or update an own property using a computed key.

    NOTE: unlike PutByVal (Arg1[Arg2] = Arg3), PutOwnByVal's operand order
    is Arg1[Arg3] = Arg2 - the *second* register is the value, the *third*
    is the property key. Naming both handlers' parameters the same way
    (obj_reg, key_reg, value_reg) silently swapped key and value here.

    The trailing UInt8 is the enumerable flag; a clear one is printed as
    `Object.defineProperty` (see `define_non_enumerable`).
    """

    ARGUMENTS = ArgsPattern(sequence(REG, REG, REG, UINT8), "Reg8, Reg8, Reg8, UInt8 (total size 4)")

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        obj_reg, value_reg, key_reg, enumerable = map(int, match.groups())

        key = self.get_register_expression(ctx.analysis, key_reg)
        right = self.get_register_expression(ctx.analysis, value_reg)

        # An enumerable define is an object-literal property (`{ [k]: v }`);
        # see `DefineOwnByVal` for why a non-enumerable one is not folded.
        if enumerable == 1:
            folded = fold_object_property(ctx, obj_reg, key, right)

            if folded is not None:
                return folded

        obj = self.get_register_reference(ctx.analysis, obj_reg)

        if enumerable != 1:
            expression: Expression = define_non_enumerable(obj, key, right)
        else:
            left = MemberExpression(obj=obj, prop=key, computed=True)
            expression = AssignmentExpression(left=left, operator=AssignmentOperator.ASSIGN, right=right)

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=None)
        ctx.analysis.add_result(result)
        return result
