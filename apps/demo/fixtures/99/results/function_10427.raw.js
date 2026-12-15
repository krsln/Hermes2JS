function callRegExpTests() {
    // ──────────────── Block 0 ──────────────── 
    // CODE → addr:  0 | <GetGlobalObject>: <Reg8: 1>
    // USED → r1 = globalThis;
    // CODE → addr:  2 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:  8 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr: 13 | <LoadConstString>: <Reg8: 2, string_id: 6166>  # String: '__BC:Strings/RegExpTests/callRegExpTests/start' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/callRegExpTests/start";
    // CODE → addr: 17 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/callRegExpTests/start");
    // CODE → addr: 22 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr: 28 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr: 33 | <LoadConstString>: <Reg8: 2, string_id: 6163>  # String: '__BC:Strings/RegExpTests/basicRegExpTest/start' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/basicRegExpTest/start";
    // CODE → addr: 37 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/basicRegExpTest/start");
    // CODE → addr: 42 | <CreateRegExp>: <Reg8: 5, string_id: 5876, string_id: 7750, UInt32: 151>  # String: '^\\d+$' (String)  # String: '' (Identifier)
    r5 = /^\d+$/;
    // CODE → addr: 56 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr: 62 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr: 67 | <GetByIdShort>: <Reg8: 2, Reg8: 5, UInt8: 2, string_id: 55>  # String: 'test' (Identifier)
    // USED → r2 = r5.test;
    // CODE → addr: 72 | <LoadConstString>: <Reg8: 6, string_id: 5959>  # String: 'abc123' (String)
    r6 = "abc123";
    // CODE → addr: 76 | <Call2>: <Reg8: 2, Reg8: 2, Reg8: 5, Reg8: 6>
    r2 = r5.test("abc123");
    // CODE → addr: 81 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr: 86 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr: 92 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr: 97 | <GetByIdShort>: <Reg8: 5, Reg8: 6, UInt8: 3, string_id: 176>  # String: 'match' (Identifier)
    // USED → r5 = r6.match;
    // CODE → addr:102 | <CreateRegExp>: <Reg8: 2, string_id: 7759, string_id: 7866, UInt32: 152>  # String: 'a' (Identifier)  # String: 'g' (Identifier)
    r2 = /a/g;
    // CODE → addr:116 | <Call2>: <Reg8: 2, Reg8: 5, Reg8: 6, Reg8: 2>
    r2 = r6.match(r2);
    // CODE → addr:121 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:126 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:132 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:137 | <LoadConstString>: <Reg8: 2, string_id: 6162>  # String: '__BC:Strings/RegExpTests/basicRegExpTest/end' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/basicRegExpTest/end";
    // CODE → addr:141 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/basicRegExpTest/end");
    // CODE → addr:146 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:152 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:157 | <LoadConstString>: <Reg8: 2, string_id: 6168>  # String: '__BC:Strings/RegExpTests/regExpFlagsTest/start' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpFlagsTest/start";
    // CODE → addr:161 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpFlagsTest/start");
    // CODE → addr:166 | <CreateRegExp>: <Reg8: 7, string_id: 1829, string_id: 282, UInt32: 153>  # String: 'hello' (String)  # String: 'i' (String)
    r7 = /hello/i;
    // CODE → addr:180 | <CreateRegExp>: <Reg8: 5, string_id: 5886, string_id: 7808, UInt32: 154>  # String: '^line' (String)  # String: 'm' (Identifier)
    r5 = /^line/m;
    // CODE → addr:194 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:200 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:205 | <GetByIdShort>: <Reg8: 2, Reg8: 7, UInt8: 2, string_id: 55>  # String: 'test' (Identifier)
    // USED → r2 = r7.test;
    // CODE → addr:210 | <LoadConstString>: <Reg8: 6, string_id: 4567>  # String: 'Hello\nline two' (String)
    r6 = "Hello\\nline two";
    // CODE → addr:214 | <Call2>: <Reg8: 2, Reg8: 2, Reg8: 7, Reg8: 6>
    r2 = r7.test("Hello\\nline two");
    // CODE → addr:219 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:224 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:230 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:235 | <GetByIdShort>: <Reg8: 2, Reg8: 5, UInt8: 2, string_id: 55>  # String: 'test' (Identifier)
    // USED → r2 = r5.test;
    // CODE → addr:240 | <Call2>: <Reg8: 2, Reg8: 2, Reg8: 5, Reg8: 6>
    r2 = r5.test("Hello\\nline two");
    // CODE → addr:245 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:250 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:256 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:261 | <GetByIdShort>: <Reg8: 5, Reg8: 6, UInt8: 3, string_id: 176>  # String: 'match' (Identifier)
    // USED → r5 = r6.match;
    // CODE → addr:266 | <CreateRegExp>: <Reg8: 2, string_id: 2175, string_id: 581, UInt32: 155>  # String: '\\w+' (String)  # String: 'gu' (String)
    r2 = /\w+/gu;
    // CODE → addr:280 | <Call2>: <Reg8: 2, Reg8: 5, Reg8: 6, Reg8: 2>
    r2 = r6.match(r2);
    // CODE → addr:285 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:290 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:296 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:301 | <LoadConstString>: <Reg8: 2, string_id: 6167>  # String: '__BC:Strings/RegExpTests/regExpFlagsTest/end' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpFlagsTest/end";
    // CODE → addr:305 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpFlagsTest/end");
    // CODE → addr:310 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:316 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:321 | <LoadConstString>: <Reg8: 2, string_id: 6174>  # String: '__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/start' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/start";
    // CODE → addr:325 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/start");
    // CODE → addr:330 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:336 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:341 | <LoadConstString>: <Reg8: 7, string_id: 5071>  # String: "it's a test - really" (String)
    r7 = "it's a test - really";
    // CODE → addr:345 | <GetByIdShort>: <Reg8: 6, Reg8: 7, UInt8: 4, string_id: 215>  # String: 'replace' (Identifier)
    // USED → r6 = r7.replace;
    // CODE → addr:350 | <LoadConstString>: <Reg8: 5, string_id: 7731>  # String: '’' (String)
    // USED → r5 = "\u2019";
    // CODE → addr:354 | <CreateRegExp>: <Reg8: 2, string_id: 1078, string_id: 7866, UInt32: 156>  # String: "'" (String)  # String: 'g' (Identifier)
    r2 = /'/g;
    // CODE → addr:368 | <Call3>: <Reg8: 2, Reg8: 6, Reg8: 7, Reg8: 2, Reg8: 5>
    r2 = r7.replace(r2, "\u2019");
    // CODE → addr:374 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:379 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:385 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:390 | <GetByIdShort>: <Reg8: 6, Reg8: 7, UInt8: 4, string_id: 215>  # String: 'replace' (Identifier)
    // USED → r6 = r7.replace;
    // CODE → addr:395 | <LoadConstString>: <Reg8: 5, string_id: 374>  # String: '_' (String)
    // USED → r5 = "_";
    // CODE → addr:399 | <CreateRegExp>: <Reg8: 2, string_id: 3600, string_id: 7866, UInt32: 157>  # String: "['-]" (String)  # String: 'g' (Identifier)
    r2 = /['-]/g;
    // CODE → addr:413 | <Call3>: <Reg8: 2, Reg8: 6, Reg8: 7, Reg8: 2, Reg8: 5>
    r2 = r7.replace(r2, "_");
    // CODE → addr:419 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log(r2);
    // CODE → addr:424 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:430 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:435 | <LoadConstString>: <Reg8: 2, string_id: 6173>  # String: '__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/end' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/end";
    // CODE → addr:439 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpSingleQuotePatternTest/end");
    // CODE → addr:444 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:450 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:455 | <LoadConstString>: <Reg8: 2, string_id: 6170>  # String: '__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/start' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/start";
    // CODE → addr:459 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/start");
    // CODE → addr:464 | <CreateRegExp>: <Reg8: 5, string_id: 2168, string_id: 7750, UInt32: 158>  # String: '(\\d{4})-(\\d{2})-(\\d{2})' (String)  # String: '' (Identifier)
    r5 = /(\d{4})-(\d{2})-(\d{2})/;
    // CODE → addr:478 | <LoadConstString>: <Reg8: 4, string_id: 3278>  # String: '2024-01-15' (String)
    r4 = "2024-01-15";
    // CODE → addr:482 | <GetByIdShort>: <Reg8: 2, Reg8: 4, UInt8: 3, string_id: 176>  # String: 'match' (Identifier)
    // USED → r2 = r4.match;
    // CODE → addr:487 | <Call2>: <Reg8: 6, Reg8: 2, Reg8: 4, Reg8: 5>
    r6 = r4.match(r5);
    // CODE → addr:492 | <TryGetById>: <Reg8: 3, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r3 = console;
    // CODE → addr:498 | <GetByIdShort>: <Reg8: 2, Reg8: 3, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r2 = console.log;
    // CODE → addr:503 | <Call2>: <Reg8: 2, Reg8: 2, Reg8: 3, Reg8: 6>
    console.log(r6);
    // CODE → addr:508 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 4, string_id: 215>  # String: 'replace' (Identifier)
    // USED → r3 = r4.replace;
    // CODE → addr:513 | <LoadConstString>: <Reg8: 2, string_id: 1845>  # String: '$3/$2/$1' (String)
    // USED → r2 = "$3/$2/$1";
    // CODE → addr:517 | <Call3>: <Reg8: 4, Reg8: 3, Reg8: 4, Reg8: 5, Reg8: 2>
    r4 = r4.replace(r5, "$3/$2/$1");
    // CODE → addr:523 | <TryGetById>: <Reg8: 3, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r3 = console;
    // CODE → addr:529 | <GetByIdShort>: <Reg8: 2, Reg8: 3, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r2 = console.log;
    // CODE → addr:534 | <Call2>: <Reg8: 2, Reg8: 2, Reg8: 3, Reg8: 4>
    console.log(r4);
    // CODE → addr:539 | <TryGetById>: <Reg8: 4, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r4 = console;
    // CODE → addr:545 | <GetByIdShort>: <Reg8: 3, Reg8: 4, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r3 = console.log;
    // CODE → addr:550 | <LoadConstString>: <Reg8: 2, string_id: 6169>  # String: '__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/end' (String)
    // USED → r2 = "__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/end";
    // CODE → addr:554 | <Call2>: <Reg8: 2, Reg8: 3, Reg8: 4, Reg8: 2>
    console.log("__BC:Strings/RegExpTests/regExpGroupsAndReplaceTest/end");
    // CODE → addr:559 | <TryGetById>: <Reg8: 3, Reg8: 1, UInt8: 0, string_id: 109>  # String: 'console' (Identifier)
    // USED → r3 = console;
    // CODE → addr:565 | <GetByIdShort>: <Reg8: 2, Reg8: 3, UInt8: 1, string_id: 146>  # String: 'log' (Identifier)
    // USED → r2 = console.log;
    // CODE → addr:570 | <LoadConstString>: <Reg8: 1, string_id: 6164>  # String: '__BC:Strings/RegExpTests/callRegExpTests/end' (String)
    // USED → r1 = "__BC:Strings/RegExpTests/callRegExpTests/end";
    // CODE → addr:574 | <Call2>: <Reg8: 1, Reg8: 2, Reg8: 3, Reg8: 1>
    console.log("__BC:Strings/RegExpTests/callRegExpTests/end");
    // CODE → addr:579 | <LoadConstUndefined>: <Reg8: 0>
    r0 = undefined;
    // CODE → addr:581 | <Ret>: <Reg8: 0>
    return r0;
}