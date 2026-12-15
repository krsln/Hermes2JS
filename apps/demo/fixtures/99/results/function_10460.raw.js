function describe() {
    // ──────────────── Block 0 ──────────────── 
    // CODE → addr:  0 | <LoadParam>: <Reg8: 2, UInt8: 0>
    // USED → r2 = this;
    // CODE → addr:  3 | <GetParentEnvironment>: <Reg8: 1, UInt8: 0>
    r1 = getParentEnvironment(0);
    // CODE → addr:  6 | <GetGlobalObject>: <Reg8: 0>
    // USED → r0 = globalThis;
    // CODE → addr:  8 | <TryGetById>: <Reg8: 5, Reg8: 0, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r5 = console;
    // CODE → addr: 14 | <GetByIdShort>: <Reg8: 4, Reg8: 5, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r4 = console.log;
    // CODE → addr: 19 | <LoadConstString>: <Reg8: 3, string_id: 1787>  # String: '__BC:Classes/PrivateStaticTests/Counter/describe' (String)
    // USED → r3 = "__BC:Classes/PrivateStaticTests/Counter/describe";
    // CODE → addr: 23 | <Call2>: <Reg8: 3, Reg8: 4, Reg8: 5, Reg8: 3>
    console.log("__BC:Classes/PrivateStaticTests/Counter/describe");
    // CODE → addr: 28 | <LoadFromEnvironment>: <Reg8: 3, Reg8: 1, UInt8: 5>
    // USED → r3 = r1[5];
    // CODE → addr: 32 | <PrivateIsIn>: <Reg8: 3, Reg8: 3, Reg8: 2, Reg8: 0>
    // USED → r3 = r1[5] in this;
    // CODE → addr: 37 | <JmpTrue>: <Addr8: 11, Reg8: 3>  # Address: 00000030
    if (r1[5] in this) goto label_48;
    // ──────────────── Block 1 ──────────────── 
    // CODE → addr: 40 | <LoadConstString>: <Reg8: 6, string_id: 5044>  # String: 'Private element not found' (String)
    // USED → r6 = "Private element not found";
    // CODE → addr: 44 | <CallBuiltin>: <Reg8: 3, UInt8: 44, UInt8: 2>  # Built-in function: [#44 throwTypeError]
    r3 = throwTypeError("Private element not found");
    // ──────────────── Block 2 ──────────────── 
    // CODE → addr: 48 | <LoadFromEnvironment>: <Reg8: 1, Reg8: 1, UInt8: 6>
    r1 = r1[6];
    // CODE → addr: 52 | <GetOwnPrivateBySym>: <Reg8: 2, Reg8: 2, UInt8: 1, Reg8: 1>
    r2 = this.#__private_1__;
    // CODE → addr: 57 | <TryGetById>: <Reg8: 0, Reg8: 0, UInt8: 2, string_id: 17>  # String: 'HermesInternal' (Identifier)
    // USED → r0 = HermesInternal;
    // CODE → addr: 63 | <GetByIdShort>: <Reg8: 1, Reg8: 0, UInt8: 3, string_id: 107>  # String: 'concat' (Identifier)
    // USED → r1 = HermesInternal.concat;
    // CODE → addr: 68 | <LoadConstString>: <Reg8: 0, string_id: 2258>  # String: 'count=' (String)
    // USED → r0 = "count=";
    // CODE → addr: 72 | <Call2>: <Reg8: 0, Reg8: 1, Reg8: 0, Reg8: 2>
    r0 = HermesInternal.concat.call("count=", r2);
    // CODE → addr: 77 | <Ret>: <Reg8: 0>
    return r0;
}