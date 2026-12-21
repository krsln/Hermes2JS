"""Rough definite-assignment check on decompiled output.

Reports registers read where they are not definitely assigned on every path
(structured if/else only; for-of / for-in heads and switch arms give false
positives, so compare two runs instead of trusting absolute numbers).

usage: python3 scripts/audit/definite_assignment.py <file.js | directory> [...]
"""
import re,sys
REG=re.compile(r'\br(\d+)\b')
ASSIGN=re.compile(r'^(r\d+)\s*=[^=>]')
# `[r1, { a: r2 }, __environment__[3], r4 = d] = rhs;`: every register that is not read (not after `= `) is assigned
PATTERN=re.compile(r'^\[(.*?)\]\s*=\s+(.*)$')
def check(text):
    lines=[l.strip() for l in text.split('\n') if l.strip() and not l.strip().startswith('//')]
    # stack frames: (kind, assigned_in_branch_sets)
    cur=set(); stack=[]; bad=[]
    # frame: dict(kind, base(set at entry), branches(list of sets finished), terminated flag per branch)
    term=False
    def reads(expr):
        return {f"r{m}" for m in REG.findall(expr)}
    for ln in lines:
        if re.match(r'^(async )?function',ln): continue
        if ln.startswith('}') :
            # closing; maybe "} else {" / "} else if (...) {" / "} while (...);"
            if not stack: continue
            fr=stack[-1]
            fr['branches'].append((cur,term))
            if fr.get('update') and not re.match(r'^\}\s*else',ln):
                # the update clause runs after the body: it reads what the body assigned
                for r in reads(fr['update'])-cur: bad.append((r,fr['header']))
            if re.match(r'^\}\s*else',ln):
                cur=set(fr['base']); term=False
                # reads in else-if condition
                m=re.match(r'^\}\s*else if \((.*)\)\s*\{',ln)
                if m:
                    for r in reads(m.group(1))-cur: bad.append((r,ln))
                fr['has_else']=True if not m else fr.get('has_else',False)
                if m: fr['has_else']=False
                continue
            stack.pop()
            live=[b for b,t in fr['branches'] if not t]
            if fr['kind']=='if':
                if fr.get('has_else'):
                    cur=set.intersection(*live) if live else set(fr['base'])
                    term=(not live)
                else:
                    cur=set(fr['base']) if not fr['branches'][0][1] or True else cur
                    # no else: assigned-after = base (conservative)
                    term=False
            else:
                cur=set(fr['base'])|(set.intersection(*live) if live and fr['kind']=='do' else set())
                term=False
            m=re.match(r'^\}\s*while \((.*)\);',ln)
            if m:
                for r in reads(m.group(1))-cur: bad.append((r,ln))
            continue
        m=re.match(r'^(if|while|for|switch|do)\b(.*)\{$',ln)
        if m or ln=='do {':
            kind=m.group(1) if m else 'do'
            expr=m.group(2) if m else ''
            update=None
            fm=re.match(r'^\s*\((.*?);(.*?);(.*)\)\s*$',expr.rstrip('{ ').rstrip()) if kind=='for' else None
            if fm:
                expr=fm.group(1)+';'+fm.group(2)
                update=fm.group(3)
            for r in reads(expr)-cur: bad.append((r,ln))
            stack.append({'kind':'if' if kind=='if' else kind,'base':set(cur),'branches':[],'has_else':False,
                          'update':update,'header':ln})
            if kind=='if': pass
            continue
        if re.match(r'^(case .*|default):$',ln): cur=set(stack[-1]['base']) if stack else cur; continue
        if term: continue
        mm=ASSIGN.match(ln)
        pm=None if mm else PATTERN.match(ln)
        if pm:
            targets=set(re.findall(r'(?<!= )\b(r\d+)\b', re.sub(r'__environment__\[\d+\]', '', pm.group(1))))
            for r in reads(pm.group(2))-cur: bad.append((r,ln))
            cur|=targets
            if ln.startswith(('return','throw')): term=True
            continue
        rhs=ln.split('=',1)[1] if mm else ln
        for r in reads(rhs)-cur: bad.append((r,ln))
        if mm: cur.add(mm.group(1))
        if ln.startswith(('return','throw')): term=True
    return bad
def main(argv=None):
    import argparse
    from pathlib import Path

    parser = argparse.ArgumentParser(
        description="Rough definite-assignment check on decompiled .js output "
                    "(prints register reads that are not assigned on every path).")
    parser.add_argument("paths", nargs="+", help="decompiled .js files, or directories of them")
    args = parser.parse_args(argv)

    total = 0
    for given in args.paths:
        path = Path(given)
        files = sorted(path.glob("*.js")) if path.is_dir() else [path]
        for file in files:
            bad = check(file.read_text(encoding="utf-8"))
            total += len(bad)
            for register, line in bad:
                print(f"{file.name}: {register}  {line}" if len(files) > 1 else f"{register}  {line}")
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main())
