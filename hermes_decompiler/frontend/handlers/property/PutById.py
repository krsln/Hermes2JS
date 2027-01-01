from hermes_decompiler.frontend.handlers import OpcodeHandler, OpcodeContext, ArgsPattern, sequence, REG, STRING_ID, UINT8
from hermes_decompiler.frontend.opcode import OpcodeResult
from hermes_decompiler.ir.Operators import AssignmentOperator
from hermes_decompiler.ir.expressions import AssignmentExpression, Identifier, MemberExpression


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# Example: <PutById>: <Reg8: 10, Reg8: 2, UInt8: 3, string_id: 12108>  # String: 'allowAbsoluteUrls' (Identifier)
class PutById(OpcodeHandler):
    """
    Put object property by identifier.

    Hermes:
        PutById rObj, rValue, cache, string_id

    JavaScript:
        rObj.foo = rValue;
    """

    ARGUMENTS = ArgsPattern(
        sequence(REG, REG, UINT8, STRING_ID),
        "Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)"
    )

    def handle(self, ctx: OpcodeContext) -> OpcodeResult:
        match = self.match_arguments(ctx)
        if isinstance(match, OpcodeResult):
            return match

        obj_reg, value_reg, _cache, string_id = map(int, match.groups())

        property_name = (ctx.entry.identifier_name or f"string_{string_id}")

        left = MemberExpression(
            obj=self.get_member_base_expression(ctx.analysis, obj_reg),
            prop=Identifier(name=property_name),
            computed=False,
        )

        right = self.get_register_expression(ctx.analysis, value_reg)

        # No destination register (name=""): OpcodeResult/JSRenderer
        # already render a name-less Expression as a bare statement
        # (`obj.foo = value;`), same pattern as StoreToEnvironment.
        expression = AssignmentExpression(left=left, operator=AssignmentOperator.ASSIGN, right=right)

        result = OpcodeResult(ctx.entry, value=expression, dest_reg=None)
        ctx.analysis.add_result(result)

        return result


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# Example:
class PutByIdLong(PutById):
    pass


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# DEFINE_OPCODE_4(PutByIdStrict, Reg8, Reg8, UInt8, UInt16)
# Example: <PutByIdStrict>: <Reg8: 0, Reg8: 1, UInt8: 0, string_id: 186>  # String: 'name' (Identifier)
class PutByIdStrict(PutById):
    pass


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# DEFINE_OPCODE_4(PutByIdStrictLong, Reg8, Reg8, UInt8, UInt32)
# Example:
class PutByIdStrictLong(PutByIdStrict):
    pass


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# DEFINE_OPCODE_4(PutByIdLoose, Reg8, Reg8, UInt8, UInt16)
# Example: <PutByIdLoose>: <Reg8: 1, Reg8: 2, UInt8: 0, string_id: 140>  # String: 'exports' (Identifier)
class PutByIdLoose(PutById):
    pass


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# DEFINE_OPCODE_4(PutByIdLooseLong, Reg8, Reg8, UInt8, UInt32)
# Example:
class PutByIdLooseLong(PutByIdLoose):
    pass


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# DEFINE_OPCODE_4(TryPutByIdLoose, Reg8, Reg8, UInt8, UInt16)
class TryPutByIdLoose(PutById):
    pass


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# DEFINE_OPCODE_4(TryPutByIdStrict, Reg8, Reg8, UInt8, UInt16)
class TryPutByIdStrict(PutById):
    pass


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# DEFINE_OPCODE_4(TryPutByIdLooseLong, Reg8, Reg8, UInt8, UInt32)
class TryPutByIdLooseLong(TryPutByIdLoose):
    pass


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# DEFINE_OPCODE_4(TryPutByIdStrictLong, Reg8, Reg8, UInt8, UInt32)
class TryPutByIdStrictLong(TryPutByIdStrict):
    pass


# Reg8, Reg8, UInt8, UInt16 (string_id) (total size 5)
# DEFINE_OPCODE_4(TryPutById, Reg8, Reg8, UInt8, UInt16)
# Bytecode 96 only (98 and later: `TryPutByIdLoose`/`TryPutByIdStrict`). Not used by apps/testy.
class TryPutById(PutById):
    pass


# Reg8, Reg8, UInt8, UInt32 (string_id) (total size 7)
# DEFINE_OPCODE_4(TryPutByIdLong, Reg8, Reg8, UInt8, UInt32)
class TryPutByIdLong(TryPutById):
    pass
