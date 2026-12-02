function forInTest() {
    // ──────────────── Block 0 ──────────────── 
    // CODE → addr:  0 | <GetGlobalObject>: <Reg8: 3>
    // USED → r3 = globalThis;
    // CODE → addr:  2 | <TryGetById>: <Reg8: 6, Reg8: 3, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r6 = console;
    // CODE → addr:  8 | <GetByIdShort>: <Reg8: 5, Reg8: 6, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r5 = console.log;
    // CODE → addr: 13 | <LoadConstString>: <Reg8: 4, string_id: 6135>  # String: '__BC:Iterators/IteratorTests/forInTest/start' (String)
    // USED → r4 = "__BC:Iterators/IteratorTests/forInTest/start";
    // CODE → addr: 17 | <Call2>: <Reg8: 4, Reg8: 5, Reg8: 6, Reg8: 4>
    console.log("__BC:Iterators/IteratorTests/forInTest/start");
    // CODE → addr: 22 | <NewObjectWithBuffer>: <Reg8: 7, UInt16: 1763, UInt16: 19779>  # Object: <unresolved: object literal decoding is not supported for bytecode 99 - see hermes_disassembler.format.ObjectLiteral's module docstring>
    // Warning: No valid object parsed from comment: Object: <unresolved: object literal decoding is not supported for bytecode 99 - see hermes_disassembler.format.ObjectLiteral's module docstring>
    // CODE → addr: 28 | <Mov>: <Reg8: 5, Reg8: 7>
    r5 = r7_undefined;
    // LOOP → START (for_in)
    for (const r4 in r5) {
        // ──────────────── Block 2 ──────────────── 
        // CODE → addr: 48 | <Mov>: <Reg8: 11, Reg8: 4>
        r11 = r4;
        // CODE → addr: 51 | <TryGetById>: <Reg8: 10, Reg8: 3, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
        // USED → r10 = console;
        // CODE → addr: 57 | <GetByIdShort>: <Reg8: 9, Reg8: 10, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
        // USED → r9 = console.log;
        // CODE → addr: 62 | <GetByVal>: <Reg8: 8, Reg8: 7, Reg8: 11>
        r8 = r7_undefined[r11];
        // CODE → addr: 66 | <Call3>: <Reg8: 8, Reg8: 9, Reg8: 10, Reg8: 11, Reg8: 8>
        console.log(r11, r8);
    }
    // LOOP → END
    // ──────────────── Block 3 ──────────────── 
    // CODE → addr: 74 | <TryGetById>: <Reg8: 5, Reg8: 3, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r5 = console;
    // CODE → addr: 80 | <GetByIdShort>: <Reg8: 4, Reg8: 5, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r4 = console.log;
    // CODE → addr: 85 | <LoadConstString>: <Reg8: 3, string_id: 6134>  # String: '__BC:Iterators/IteratorTests/forInTest/end' (String)
    // USED → r3 = "__BC:Iterators/IteratorTests/forInTest/end";
    // CODE → addr: 89 | <Call2>: <Reg8: 3, Reg8: 4, Reg8: 5, Reg8: 3>
    console.log("__BC:Iterators/IteratorTests/forInTest/end");
    // CODE → addr: 94 | <LoadConstUndefined>: <Reg8: 2>
    // USED → r2 = undefined;
    // CODE → addr: 96 | <Ret>: <Reg8: 2>
}