"""Propose multi-column assignments without trusting guesses as evidence."""
from __future__ import annotations

import itertools
import math
import re
from .db import ident
from .fixtures import _marker
from .probes import affinity, distinct
from .sqlcoverage import conditions, tokens, name

MAX_COMPOUND_PROBES = 192
MAX_FIELDS = 12
MAX_DOMAIN = 8
RESERVED = {"WHERE","SET","ON","JOIN","LEFT","RIGHT","FULL","INNER","OUTER",
            "CROSS","NATURAL","GROUP","HAVING","ORDER","LIMIT","RETURNING",
            "USING","AS","UNION","INTERSECT","EXCEPT","VALUES","SELECT","FROM"}

def _token_list(s):
    return [t[0] for t in tokens(s)]

def _aliases(sql,tables):
    ts=_token_list(sql)
    result={k:(k,0) for k in tables}
    occurrence={}
    for i,t in enumerate(ts[:-1]):
        if t.upper() not in ("FROM","JOIN","UPDATE","INTO"):
            continue
        j=i+1
        if ts[j].upper()=="OR" and j+2<len(ts):
            j+=2
        if j+2<len(ts) and ts[j+1]=="." and name(ts[j])=="main":
            j+=2
        key=name(ts[j])
        if key not in tables:
            continue
        role=occurrence.get(key,0)
        occurrence[key]=role+1
        j+=1
        if j<len(ts) and ts[j].upper()=="AS":
            j+=1
        if j<len(ts) and ts[j].upper() not in RESERVED and re.match(r'^[\w"\[\x60]',ts[j]):
            result[name(ts[j])]=(key,role)
    return result

def _references(atom,tables,aliases):
    ts=_token_list(atom)
    fields=set()
    for i,t in enumerate(ts):
        if t.startswith("'") or not re.match(r'^[\w"\[\x60]',t) or t[0].isdigit():
            continue
        if i+1<len(ts) and ts[i+1] in (".","("):
            continue
        f=name(t)
        if i>=2 and ts[i-1]==".":
            item=aliases.get(name(ts[i-2]))
            if item is not None:
                key,role=item
                if f in tables[key].columns and role<3:
                    fields.add((key,role,f))
        else:
            fields.update((k,0,f) for k,tab in tables.items() if f in tab.columns)
    return sorted(fields)

def _values(atom):
    ts=_token_list(atom)
    strings=[]; numbers=[]
    for i,t in enumerate(ts):
        if t.startswith("'") and t.endswith("'"):
            s=t[1:-1].replace("''","'")
            if len(s)<=4096:
                if any(x.upper() in ("LIKE","GLOB") for x in ts):
                    strings.extend([re.sub(r"[%_*?]","X",s),
                                    re.sub(r"[%*]","",s).replace("_","X").replace("?","X")])
                strings.append(s)
        elif re.fullmatch(r"0[xX][0-9a-fA-F]+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",t):
            try:
                v=(int(t,16) if t.lower().startswith("0x") else
                   float(t) if any(c in t.lower() for c in (".","e")) else int(t))
                if t.lower().startswith("0x") and v>=2**63:
                    v-=2**64
                if i and ts[i-1]=="-": v=-v
                if not (-2**63<=v<2**63): continue
                numbers.append(v)
            except (OverflowError,ValueError):
                pass
    return distinct(strings),distinct(numbers)

def _field_domain(col, atom, strings,numbers):
    kind=affinity(col.declared)
    exact=[]
    neighbors=[]
    up={t.upper() for t in _token_list(atom)}
    if kind in ("text","blob","numeric"):
        exact.extend(strings)
        if "LENGTH" in up:
            exact.extend("L"*int(n) for n in numbers if 0<=n<=4096 and n==int(n))
        if "LOWER" in up or "UPPER" in up:
            neighbors.extend(s.swapcase() for s in strings)
        if "TRIM" in up:
            neighbors.extend(" "+s+" " for s in strings)
        neighbors.extend(s+"!" for s in strings if len(s)<4096)
    if kind in ("integer","real","numeric","blob"):
        nums=[n for n in numbers if kind!="integer" or n==int(n)]
        exact.extend(int(n) if kind=="integer" else n for n in nums)
        for n in nums:
            neighbors.extend(x for x in (n-1,n+1) if -2**63<=x<2**63)
            if type(n) is float:
                neighbors.extend(x for x in (math.nextafter(n,-math.inf),math.nextafter(n,math.inf))
                                 if math.isfinite(x))
    if "NULL" in up and not col.required:
        exact.append(None)
    # For a comparison containing two columns and no literal, matching values
    # on both sides are useful; primary/foreign key joins are handled by graphs.
    if not exact and not strings and not numbers and up.intersection({"=","==","!=","<>",">","<",">=","<="}):
        exact.append("rw_match" if kind=="text" else 0)
    fallback = _marker(col.declared, 8401)
    # Exact values first; a far-away fallback is a valuable opposite case.
    vals=distinct([*exact,fallback,*neighbors])
    if not col.required:
        vals=distinct([*vals,None])
    return vals if exact else []

def domains_for_statement(exp,st,ordinal):
    aliases=_aliases(st.text,exp.tables)
    domains={}
    # The column's literal values come from atomic terms, not every token in
    # the statement. Nested SELECTs have their own conditions.
    atoms=list(dict.fromkeys(a for c in conditions(st,ordinal) for a in c.atoms))
    for atom in atoms:
        ts=_token_list(atom)
        if any(t.upper()=="SELECT" for t in ts):
            continue
        refs=_references(atom,exp.tables,aliases)
        strings,numbers=_values(atom)
        if len(refs)>1 and not strings and not numbers and "NULL" not in {t.upper() for t in ts}:
            # Skip key-to-key join overrides; linked seed graphs exercise them.
            refs=[(k,role,f) for k,role,f in refs if f not in exp.tables[k].unique and
                  not any(f in e.source for e in exp.tables[k].edges)]
        for k,role,f in refs:
            col=exp.tables[k].columns[f]
            if k in exp.derived or col.generated:
                continue
            vals=_field_domain(col,atom,strings,numbers)
            if not vals:
                continue
            if (k,f) in exp.values:
                vals=exp.values[k,f]
            domains.setdefault((k,role,f),[]).extend(vals)
    return {key:distinct(v)[:MAX_DOMAIN] for key,v in domains.items() if v}

def combinations(domains):
    """First all leading candidates, then single and pair deviations, then a
    bounded product. The coverage oracle, rather than guesses, decides whether
    the sampled conditions were exercised.
    """
    keys=list(domains)[:MAX_FIELDS]
    if not keys: return
    options=[domains[k] for k in keys]
    emitted=set()
    def emit(index):
        key=tuple(index)
        if key not in emitted:
            emitted.add(key)
            return {key:options[i][j] for i,(key,j) in enumerate(zip(keys,index))}
    base=[0]*len(keys)
    for ix in (base,[min(1,len(x)-1) for x in options],[len(x)-1 for x in options]):
        v=emit(ix)
        if v: yield v
    for i,opts in enumerate(options):
        for j in range(1,len(opts)):
            ix=base[:];ix[i]=j
            v=emit(ix)
            if v:yield v
    for i,j in itertools.combinations(range(len(keys)),2):
        for a,b in itertools.product(range(1,min(3,len(options[i]))),range(1,min(3,len(options[j])))):
            ix=base[:];ix[i]=a;ix[j]=b
            v=emit(ix)
            if v:yield v
    for ix in itertools.product(*(range(len(x)) for x in options)):
        v=emit(ix)
        if v:yield v


def focus_variants(focus):
    """Aliases in separate correlated subqueries may refer to the same parent;
    aliases within a self-join may need different rows. Try both arrangements.
    """
    yield focus
    aligned={}
    for (table,row,field),value in focus.items():
        key=(table,0,field)
        if key in aligned and (type(aligned[key]),aligned[key])!=(type(value),value):
            return
        aligned[key]=value
    if aligned!=focus:
        yield aligned
