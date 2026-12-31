"""Small valid fixtures for boundary values and literal-driven cases."""
import hashlib
from .db import ident
from .fixtures import _marker
from .sqlcoverage import hints, tokens

MAX_PROBES = 160
MAX_HINTS = 32

def affinity(declared):
    d=declared.upper()
    if "INT" in d: return "integer"
    if any(x in d for x in ("CHAR","CLOB","TEXT")): return "text"
    if "BLOB" in d or not d: return "blob"
    if any(x in d for x in ("REAL","FLOA","DOUB")): return "real"
    return "numeric"

def tag(v):
    if v is None: return "NULL"
    if isinstance(v,str):
        return repr(v) if len(v)<65 else repr(v[:48])+"… (length "+str(len(v))+", sha256 "+hashlib.sha256(v.encode()).hexdigest()[:12]+")"
    if isinstance(v,bytes): return "blob "+v.hex()[:64]
    return repr(v)

def distinct(seq):
    seen=set()
    result=[]
    for v in seq:
        k=(type(v),v)
        if k not in seen:
            seen.add(k); result.append(v)
    return result

def batches(values):
    for i in range(0,len(values),3):
        yield tuple(values[i:i+3])

def plan(exp):
    strs,nums=hints(exp.migration)
    strs,nums=strs[:MAX_HINTS],nums[:MAX_HINTS]
    lengths=["L"*int(n) for n in nums if type(n) is int and 0<=n<=4096]
    # Field names appearing in the migration get priority. Quoted names count.
    words={ident(t[0].strip('"`[]')) for st in exp.migration for t in tokens(st.text)}
    fields=[(key,f,c) for key,t in exp.tables.items() for f,c in t.columns.items() if not c.generated]
    fields.sort(key=lambda x:(x[1] not in words,x[0] not in words,x[0],x[1]))
    queues=[]
    for key,f,col in fields:
        domain=exp.values.get((key,f))
        if domain is not None:
            vals=distinct(domain)
        else:
            a=affinity(col.declared)
            vals=[]
            if not col.required:
                vals.append(None)
            # Put the case-equivalent pair in the SAME fixture (dedupe).
            if a=="blob": vals.extend([b"",b"\x00\xff",b"x"*1024])
            if a in ("text","blob"):
                vals.extend(["RwCase","rwcase","  RowWitness  "])
                vals.extend(["", "A"*1024, "A"*4096, "é𝄞", " "])
                vals.extend(strs)
                # Numeric length hints produce bounded text lengths too.
                vals.extend(lengths)
            if a in ("integer","real","numeric","blob"):
                vals.extend([0,-1,2147483648, -(2**31)-1, 2**53+1, -2**63, 2**63-1])
                if a in ("real","numeric","blob"):
                    vals.extend([-0.25,0.125,1.5])
                vals.extend(v for v in nums if a!="integer" or type(v) is int)
                # Numeric-affinity SQLite columns may hold TEXT too.
                if a in ("numeric","blob"):
                    vals.extend(strs)
            vals=distinct(float(v) if a=="real" and type(v) is int else v for v in vals)
        # Key and UNIQUE fields cannot use repeated identical padding. Fill
        # short batches with distinct ordinary markers in the generator below.
        # Keep case variants together even when NULL precedes them.
        items=list(batches(vals))
        queues.append([(key,f,item) for item in items])
    # Round robin makes the global budget fair across columns and types.
    while any(queues):
        for q in queues:
            if q:
                yield q.pop(0)

def fill(exp, probe):
    key,f,batch=probe
    vals=list(batch)
    col=exp.tables[key].columns[f]
    domain=exp.values.get((key,f))
    while len(vals)<3:
        if domain is not None:
            other=next((x for x in domain if x not in vals),None)
            if other is None:
                other=vals[0]
        else:
            other=_marker(col.declared,876543+len(vals))
        vals.append(other)
    return key,f,tuple(vals)
