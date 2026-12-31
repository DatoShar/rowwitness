"""Conservative predicate extraction. SQLite evaluates every observation.

This is intentionally a bounded SQL subset. Unrecognized scopes and expressions
are emitted with query=None. No string rewriting is used for actual migrations.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache
from .db import Statement, execute, Rejected, Unsupported

VOLATILE = {"RANDOM", "RANDOMBLOB", "CURRENT_TIMESTAMP", "CURRENT_TIME",
            "CURRENT_DATE", "CHANGES", "TOTAL_CHANGES", "LAST_INSERT_ROWID",
            "DATE", "TIME", "DATETIME", "STRFTIME", "JULIANDAY", "UNIXEPOCH"}
CLAUSE = {"WHERE", "GROUP", "HAVING", "WINDOW", "ORDER", "LIMIT", "RETURNING",
          "UNION", "INTERSECT", "EXCEPT", ";"}
JOIN_MODIFIERS = {"LEFT","RIGHT","FULL","INNER","OUTER","CROSS","NATURAL"}
MAX_CONDITIONS = 96


@dataclass(frozen=True)
class Condition:
    key: str
    line: int
    expression: str
    query: str | None
    # Expressions and lexical context used only to propose candidate values.
    atoms: tuple[str, ...] = ()


@dataclass
class Scope:
    start: int
    end: int
    level: int
    source: str
    parent: Scope | None
    where: str = ""
    where_pos: int = -1
    supported: bool = True
    prefix: str = ""


def _lex(text):
    from .sqlcoverage import tokens
    return [m[0] for m in tokens(text)]


def _levels(ts):
    out, d = [], 0
    for t in ts:
        if t == ")":
            d -= 1
        out.append(d)
        if t == "(":
            d += 1
    return out


def _sql(ts):
    # Tokenization preserves quoting. Separate tokens by spaces; no SQL is
    # modified except the diagnostic SELECT. SQLite validates the result.
    return " ".join(ts)


def _strip_parens(ts):
    while len(ts) >= 2 and ts[0] == "(" and ts[-1] == ")" and all(
            d > 0 for d in _levels(ts)[1:-1]):
        ts = ts[1:-1]
    return ts


def boolean_tree(expr):
    """Split only Boolean operators at this expression's outer level.

    BETWEEN's first AND belongs to BETWEEN. Ignore operators inside CASE and
    parentheses (including subqueries). NOT binds after comparisons in SQLite.
    """
    ts = _strip_parens(_lex(expr))
    levels = _levels(ts)
    between = False
    case_depth = 0
    ors, ands = [], []
    for i, t in enumerate(ts):
        if levels[i] != 0:
            continue
        word = t.upper()
        if word == "CASE":
            case_depth += 1
        elif word == "END" and case_depth:
            case_depth -= 1
        elif case_depth:
            continue
        elif word == "BETWEEN":
            between = True
        elif word == "AND":
            if between:
                between = False
            else:
                ands.append(i)
        elif word == "OR":
            ors.append(i)
    for op, positions in (("OR", ors), ("AND", ands)):
        if positions:
            bounds = [-1, *positions, len(ts)]
            return op, [boolean_tree(_sql(ts[a+1:b])) for a,b in zip(bounds,bounds[1:])]
    if ts and ts[0].upper() == "NOT":
        return "NOT", [boolean_tree(_sql(ts[1:]))]
    return "atom", _sql(ts)


def tree_sql(tree):
    op, children = tree
    if op == "atom":
        return children
    if op == "NOT":
        return f"NOT ({tree_sql(children[0])})"
    return f" {op} ".join(f"({tree_sql(c)})" for c in children)


def leaves(tree):
    op, children = tree
    if op == "atom":
        yield children
    else:
        for child in children:
            yield from leaves(child)


def _guard(parts):
    return " AND ".join(f"({p})" for p in parts if p)


def _query(scope, expr, guard):
    if not scope or not scope.supported or not expr:
        return None
    context = []
    p = scope
    while p:
        if not p.supported:
            return None
        context.append(p.source)
        p = p.parent
    if set(t.upper() for t in _lex(" ".join([scope.prefix,expr,guard,*context]))) & VOLATILE:
        return None
    if any(t in ("?",":","@","$") for t in _lex(expr)):
        return None
    def count(suffix):
        condition = _guard([guard, f"({expr}) IS {suffix}"])
        sql = "SELECT count(*)" + (" FROM "+scope.source if scope.source else "") + " WHERE "+condition
        for parent in context[1:]:
            sql = f"SELECT coalesce(sum(({sql})),0)" + (" FROM "+parent if parent else "")
        return "("+sql+")"
    return (scope.prefix+" " if scope.prefix else "")+"SELECT "+", ".join(count(t) for t in ("TRUE","FALSE","NULL"))


@lru_cache(maxsize=192)
def conditions(st, ordinal=0):
    ts = _lex(st.text)
    if not ts:
        return ()
    levels = _levels(ts)
    up = [t.upper() for t in ts]
    found = []
    recognized = set()
    scopes = []
    # Root INSERT .. SELECT and nested SELECT are distinct scopes.
    start_tokens = [i for i,w in enumerate(up) if w=="SELECT" or
                    (i==0 and w in ("UPDATE","DELETE"))]
    prefix=""
    if up[0]=="WITH":
        root=next((i for i,w in enumerate(up) if levels[i]==0 and w in ("SELECT","UPDATE","DELETE","INSERT") and i>0),None)
        if root is None or up[1:2]==["RECURSIVE"]:
            start_tokens=[]
        else:
            prefix=_sql(ts[:root])
            if up[root] in ("UPDATE","DELETE"):
                start_tokens.append(root)
                start_tokens.sort()
    is_definition = up[0]=="CREATE" and not ("TABLE" in up[:4] and "SELECT" in up)
    def same(start, end, level, words):
        return next((j for j in range(start,end) if levels[j]==level and up[j] in words),end)
    def enclosing(i):
        return min((s for s in scopes if s.start<=i<s.end),key=lambda s:s.end-s.start,default=None)
    def add(expr, guard, scope, label, atoms=()):
        if len(found)>=MAX_CONDITIONS:
            return
        query=_query(scope,expr,guard)
        if is_definition:
            query=None
        found.append(Condition(f"{ordinal}:{len(found)}",st.line,label,query,tuple(atoms)))
    def add_tree(expr, guard, scope, label, prefix):
        tree=boolean_tree(expr)
        atoms=tuple(leaves(tree))
        add(expr,guard,scope,label,atoms)
        def walk(node, context):
            op,kids=node
            if op=="atom":
                return
            if op=="NOT":
                walk(kids[0],context)
                return
            # For each operand the remaining operands are neutral. This is a
            # decision-oriented narrow-failure observation, not proof of MC/DC.
            neutral="TRUE" if op=="AND" else "FALSE"
            for i,child in enumerate(kids):
                others=[f"({tree_sql(x)}) IS {neutral}" for j,x in enumerate(kids) if i!=j]
                g=_guard([context,*others])
                term=tree_sql(child)
                add(term,g,scope,f"{prefix} narrow {op} operand ({term}) with siblings {neutral}",atoms)
                walk(child,g)
        walk(tree,guard)
    for i in start_tokens:
        level=levels[i]
        end=next((j for j in range(i+1,len(ts)) if levels[j]<level or
                  (levels[j]==level and up[j] in (";","UNION","INTERSECT","EXCEPT"))),len(ts))
        if end<=i+1:
            continue
        parent=enclosing(i)
        # Do not make later SELECTs in the same outer statement children of
        # unrelated scopes (e.g. INSERT SELECT is its own root).
        if parent and parent.level==level:
            parent=None
        where=same(i+1,end,level,{"WHERE"})
        where_end=same(where+1,end,level,CLAUSE-{"WHERE"}) if where<end else end
        f=same(i+1,end,level,{"FROM"})
        f_end=same(f+1,end,level,CLAUSE) if f<end else end
        source=""
        source_range=None
        supported=True
        if up[i]=="SELECT":
            if f<end:
                source=_sql(ts[f+1:f_end])
                source_range=(f+1,f_end)
        elif up[i]=="DELETE":
            if f==end:
                supported=False
            else:
                source=_sql(ts[f+1:f_end])
                source_range=(f+1,f_end)
        else:
            setpos=same(i+1,end,level,{"SET"})
            begin=i+3 if up[i+1:i+2]==["OR"] else i+1
            if setpos==end:
                supported=False
            else:
                source=_sql(ts[begin:setpos])
                if f<end:
                    source+=" CROSS JOIN "+_sql(ts[f+1:f_end])
                    source_range=(f+1,f_end)
        if source and any(x in up for x in ("USING","NATURAL")) and source_range:
            # Explicit join constraints not extracted from USING/NATURAL.
            add("", "", None, "implicit USING/NATURAL join condition")
        sc=Scope(i,end,level,source,parent,
                 _sql(ts[where+1:where_end]) if where<end else "",where,supported,prefix)
        scopes.append(sc)
        if where<end:
            recognized.add(where)
            add_tree(sc.where,"",sc,"WHERE "+sc.where,"WHERE")
        # JOIN ON is evaluated with each joined pair visible independently of
        # its own filter. Strip explicit ON clauses from simple FROM lists.
        if source_range:
            lo,hi=source_range
            ons=[]
            for j in range(lo,hi):
                if levels[j]==level and up[j]=="ON":
                    stop=same(j+1,hi,level,{"JOIN"}|JOIN_MODIFIERS)
                    ons.append((j,stop))
                    recognized.add(j)
            if ons:
                drop={k for a,b in ons for k in range(a,b)}
                cross=[ts[j] for j in range(lo,hi)
                       if j not in drop and not(levels[j]==level and up[j] in JOIN_MODIFIERS)]
                # Bare JOIN is an unrestricted join without ON in SQLite.
                cross_src=_sql(cross)
                if up[i]=="UPDATE":
                    cross_src=source.split(" CROSS JOIN ",1)[0]+" CROSS JOIN "+cross_src
                jsc=Scope(i,end,level,cross_src,parent,supported=supported,prefix=prefix)
                for a,b in ons:
                    expr=_sql(ts[a+1:b])
                    add_tree(expr,"",jsc,"JOIN ON "+expr,"JOIN ON")
        # Non-SELECT scopes in CTEs or compound SELECT grouping are handled
        # conservatively if their WHERE/HAVING cannot be extracted.
    # Track searched and simple CASE branches, including first-match guards.
    for i, word in enumerate(up):
        if word!="CASE":
            continue
        depth=0
        markers=[]
        for j in range(i+1,len(ts)):
            if up[j]=="CASE":
                depth+=1
            elif up[j]=="END":
                if depth==0:
                    markers.append(j)
                    break
                depth-=1
            elif depth==0 and up[j] in ("WHEN","THEN","ELSE"):
                markers.append(j)
        if not markers or up[markers[-1]]!="END":
            add("","",None,"unparsed CASE")
            continue
        first_when=next((j for j in markers if up[j]=="WHEN"),None)
        if first_when is None:
            add("","",None,"unparsed CASE")
            continue
        base=_sql(ts[i+1:first_when])
        sc=enclosing(i)
        if sc and any(levels[j]==sc.level and up[j]=="RETURNING" for j in range(sc.start,i)):
            sc=None
        previous=[]
        for m,nxt in zip(markers,markers[1:]):
            if up[m]!="WHEN":
                continue
            recognized.add(m)
            expr=_sql(ts[m+1:nxt])
            if base:
                expr=f"({base}) = ({expr})"
            where_guard=sc.where if sc and i<sc.where_pos else ""
            guard=_guard([where_guard,*[f"({p}) IS NOT TRUE" for p in previous]])
            add_tree(expr,guard,sc,"CASE WHEN "+expr,"CASE")
            previous.append(expr)
    # Unrecognized control predicates, definitions, CTEs, conditional builtins.
    for i,w in enumerate(up):
        if i in recognized:
            continue
        if w in ("WHERE","WHEN","HAVING","FILTER","IIF","IFNULL","NULLIF","COALESCE") or (w=="IF" and ts[i+1:i+2]==["("]):
            # CASE and other conditional functions: unknown reachability.
            tail=_sql(ts[i+1:min(len(ts),i+24)])
            add("", "", None, "unmeasured "+w+" "+tail, (tail,))
    if len(found)>=MAX_CONDITIONS:
        found.append(Condition(f"{ordinal}:limit",st.line,"condition analysis budget exceeded",None))
    return tuple(found)


def observe(db, conds):
    out={}
    for c in conds:
        if c.query is None:
            continue
        box=[]
        try:
            execute(db,Statement(c.query,c.line),"coverage",observe_first=box.append)
            yes,no,null=box[0]
            if all(type(v) is int and v>=0 for v in (yes,no,null)):
                out[c.key]={"true":yes,"false":no,"null":null}
        except (Rejected,Unsupported,ValueError,TypeError):
            pass
    return out
