"""Bounded lexical hints and pre-statement observations, not a SQL solver."""
import re
import math
import hashlib
from dataclasses import dataclass
from .db import Statement, ident, execute, Rejected, Unsupported

# Quoted tokens and comments are consumed whole. SQLite still parses the SQL.
TOKEN = re.compile(r"""--[^\n]*|/\*.*?\*/|[xX]'(?:[0-9a-fA-F]{2})*'|'(?:[^']|'')*'|"(?:[^"]|"")*"|`[^`]*`|\[[^\]]*\]|0[xX][0-9a-fA-F]+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?|[\w\x80-\U0010ffff]+|->>|->|<<|>>|\|\||<=|>=|<>|!=|==|\S""", re.S)

def tokens(sql):
    return [m for m in TOKEN.finditer(sql) if not m[0].startswith(("--","/*"))]

def name(token):
    if token.startswith('"'):
        return ident(token[1:-1].replace('""','"'))
    if token.startswith(("`","[")):
        return ident(token[1:-1])
    return ident(token)

def rename(st):
    t = [m[0] for m in tokens(st.text)]
    if len(t) < 7 or [x.upper() for x in t[:2]] != ["ALTER","TABLE"]:
        return None
    i = 3
    table = name(t[2])
    if t[i] == "." and len(t) > i+1 and table == "main":
        table, i = name(t[i+1]), i+2
    if i >= len(t) or t[i].upper() != "RENAME":
        return None
    rest = t[i+1:]
    if rest and rest[0].upper() == "COLUMN":
        rest = rest[1:]
    if len(rest) == 4 and rest[1].upper() == "TO" and rest[3] == ";":
        return table, name(rest[0]), name(rest[2])
    return None

def update_mapping(mapping, st):
    change = rename(st)
    if change:
        table, old, new = change
        for original, current in mapping.get(table, {}).items():
            if current == old:
                mapping[table][original] = new

def mappings(tables):
    return {key: {col: col for col in t.columns} for key,t in tables.items()}

# Predicate analysis is implemented separately from SQL tokenization.
from .predicate import conditions, observe


def hints(stmts):
    """Gather literals inside conditions, with nearby arithmetic boundaries.
    Lexical only: candidates can be irrelevant; report actual observations.
    """
    strings, nums = [], []
    for st in stmts:
        exprs=[c.expression for c in conditions(st) if not c.key.endswith(":terms")]
        ts0=tokens(st.text)
        if ts0 and ts0[0][0].upper() not in ("PRAGMA","SELECT"):
            exprs.append(st.text)
        for expr in exprs:
            ts=tokens(expr)
            for i,m in enumerate(ts):
                t=m[0]
                if t.startswith("'"):
                    v=t[1:-1].replace("''","'")
                    if len(v)<=4096:
                        strings.append(v)
                        # Also exercise simple LIKE and GLOB wildcard examples.
                        if any(x[0].upper() in ("LIKE","GLOB") for x in ts):
                            strings.extend((re.sub(r"[%_*?]", "X", v),re.sub(r"[%*]", "", v).replace("_","X").replace("?","X")))
                elif re.fullmatch(r"0[xX][0-9a-fA-F]+|(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?",t):
                    try:
                        negative=i>0 and ts[i-1][0]=="-"
                        if t.lower().startswith("0x"):
                            v=int(t,16)
                            if v>=2**63: v-=2**64
                        else:
                            v=float(t) if any(x in t.lower() for x in (".","e")) else int(t)
                        if negative: v=-v
                        if isinstance(v,float) and not math.isfinite(v): continue
                        for candidate in ((v,math.nextafter(v,-math.inf),math.nextafter(v,math.inf),v-1,v+1) if type(v) is float else (v,v-1,v+1)):
                            if -(2**63)<=candidate<2**63: nums.append(candidate)
                    except (ValueError,OverflowError):
                        pass
    return list(dict.fromkeys(strings)), list(dict.fromkeys(nums))
