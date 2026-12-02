function spreadObjectTest() {
    // ──────────────── Block 0 ──────────────── 
    // CODE → addr:  0 | <GetGlobalObject>: <Reg8: 2>
    // USED → r2 = globalThis;
    // CODE → addr:  2 | <TryGetById>: <Reg8: 5, Reg8: 2, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r5 = console;
    // CODE → addr:  8 | <GetByIdShort>: <Reg8: 4, Reg8: 5, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r4 = console.log;
    // CODE → addr: 13 | <LoadConstString>: <Reg8: 3, string_id: 5897>  # String: '__BC:Arrays/SpreadTests/spreadObjectTest/start' (String)
    // USED → r3 = "__BC:Arrays/SpreadTests/spreadObjectTest/start";
    // CODE → addr: 17 | <Call2>: <Reg8: 3, Reg8: 4, Reg8: 5, Reg8: 3>
    console.log("__BC:Arrays/SpreadTests/spreadObjectTest/start");
    // CODE → addr: 22 | <NewObject>: <Reg8: 5>
    r5 = {  };
    // CODE → addr: 24 | <NewObjectWithBuffer>: <Reg8: 8, UInt16: 64, UInt16: 42337>  # Object: <unresolved: object literal decoding is not supported for bytecode 99 - see hermes_disassembler.format.ObjectLiteral's module docstring>
    // Warning: No valid object parsed from comment: Object: <unresolved: object literal decoding is not supported for bytecode 99 - see hermes_disassembler.format.ObjectLiteral's module docstring>
    // CODE → addr: 30 | <Mov>: <Reg8: 9, Reg8: 5>
    r9 = r5;
    // CODE → addr: 33 | <CallBuiltin>: <Reg8: 3, UInt8: 46, UInt8: 3>  # Built-in function: [#46 copyDataProperties]
    r3 = copyDataProperties(r9, r8_undefined);
    // CODE → addr: 37 | <LoadConstUInt8>: <Reg8: 0, UInt8: 3>
    // USED → r0 = 3;
    // CODE → addr: 40 | <DefineOwnById>: <Reg8: 5, Reg8: 0, UInt8: 0, string_id: 7960>  # String: 'z' (Identifier)
    r5.z = 3;
    // CODE → addr: 46 | <TryGetById>: <Reg8: 4, Reg8: 2, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr: 52 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr: 57 | <Call2>: <Reg8: 3, Reg8: 3, Reg8: 4, Reg8: 5>
    console.log(r5);
    // CODE → addr: 62 | <GetByIdShort>: <Reg8: 6, Reg8: 5, UInt8: 2, string_id: 8>  # String: 'x' (Identifier)
    r6 = r5.x;
    // CODE → addr: 67 | <NewObject>: <Reg8: 9>
    r9 = {  };
    // CODE → addr: 69 | <LoadConstNull>: <Reg8: 1>
    // USED → r1 = null;
    // CODE → addr: 71 | <NewObjectWithBufferAndParent>: <Reg8: 7, Reg8: 1, UInt32: 938, UInt32: 17918>
    r7 = Object.setPrototypeOf({  }, null);
    // CODE → addr: 82 | <Mov>: <Reg8: 8, Reg8: 5>
    r8 = r5;
    // CODE → addr: 85 | <CallBuiltin>: <Reg8: 5, UInt8: 46, UInt8: 4>  # Built-in function: [#46 copyDataProperties]
    r5 = copyDataProperties(r9, r8, r7);
    // CODE → addr: 89 | <TryGetById>: <Reg8: 4, Reg8: 2, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr: 95 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:100 | <Call3>: <Reg8: 3, Reg8: 3, Reg8: 4, Reg8: 6, Reg8: 5>
    console.log(r6, r5);
    // CODE → addr:106 | <TryGetById>: <Reg8: 4, Reg8: 2, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:112 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:117 | <LoadConstString>: <Reg8: 2, string_id: 5896>  # String: '__BC:Arrays/SpreadTests/spreadObjectTest/end' (String)
    // USED → r2 = "__BC:Arrays/SpreadTests/spreadObjectTest/end";
    // CODE → addr:121 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Arrays/SpreadTests/spreadObjectTest/end");
    // CODE → addr:126 | <LoadConstUndefined>: <Reg8: 1>
    r1 = undefined;
    // CODE → addr:128 | <Ret>: <Reg8: 1>
    return r1;
}