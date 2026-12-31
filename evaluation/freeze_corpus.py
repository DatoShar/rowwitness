"""Authored evaluation corpus, frozen before changes to RowWitness 1.1."""
import json, hashlib
from pathlib import Path
ROOT=Path(__file__).parent
BASE="""CREATE TABLE items(id INTEGER PRIMARY KEY, label TEXT NOT NULL, quantity INTEGER NOT NULL, note TEXT, rate REAL);
CREATE TABLE groups(id INTEGER PRIMARY KEY, name TEXT NOT NULL, active INTEGER NOT NULL);
CREATE TABLE links(id INTEGER PRIMARY KEY, item INTEGER NOT NULL REFERENCES items(id), grp INTEGER REFERENCES groups(id), weight INTEGER NOT NULL);"""
ROWS="""INSERT INTO items VALUES(1,'alpha',0,NULL,0.5),(2,'alpha',1,' AbC ',1.5),(3,'beta',0,'x',-1.5),(4,'beta',2,'xx',3.0),(5,'cancelled',0,NULL,0.0),(6,'ARCHIVED',-4,'  X  ',4.5),(7,'old-7',5,'tag',8.0),(8,'active',10,'',2.0);
INSERT INTO groups VALUES(1,'staff',1),(2,'guest',0),(3,'staff',0);
INSERT INTO links VALUES(1,1,1,0),(2,2,2,1),(3,3,1,2),(4,4,3,3),(5,5,NULL,0),(6,6,2,9),(7,7,3,5),(8,8,1,10);"""
# SQL is authored independently of the solver. The reference is populated native SQLite.
entries=[
"DELETE FROM items WHERE label='alpha' AND quantity=0",
"DELETE FROM items WHERE quantity=0 AND note IS NULL",
"DELETE FROM items WHERE (label='beta' OR label='alpha') AND quantity=2",
"UPDATE items SET note='lost' WHERE NOT (label='beta' OR quantity=1)",
"DELETE FROM items WHERE quantity BETWEEN -4 AND 0 AND label IN ('ARCHIVED','cancelled')",
"UPDATE items SET quantity=9 WHERE label LIKE 'old-%' AND quantity=5",
"DELETE FROM items WHERE note IS NOT NULL AND quantity IN (0,2,5)",
"UPDATE items SET note=CASE WHEN label='alpha' AND quantity=0 THEN 'changed' ELSE note END",
"UPDATE items SET note=CASE WHEN quantity BETWEEN 1 AND 2 THEN 'changed' WHEN label='cancelled' THEN 'lost' ELSE note END",
"UPDATE items SET note=CASE label WHEN 'alpha' THEN 'changed' WHEN 'beta' THEN 'other' ELSE note END",
"DELETE FROM items WHERE NOT (label IN ('active','alpha')) AND quantity<=0",
"UPDATE items SET quantity=0 WHERE rate>1.25 AND label LIKE 'a%'",
"DELETE FROM links WHERE grp IS NULL AND weight=0",
"UPDATE groups SET active=0 WHERE name='staff' AND active=1",
"DELETE FROM links WHERE weight BETWEEN 1 AND 3 AND grp IS NOT NULL",
"DELETE FROM items WHERE id IN (SELECT item FROM links WHERE weight=0 AND grp IS NULL)",
"UPDATE items SET note='changed' WHERE EXISTS (SELECT 1 FROM links WHERE links.item=items.id AND weight=5)",
"UPDATE items SET note='changed' WHERE EXISTS (SELECT 1 FROM links l JOIN groups g ON l.grp=g.id WHERE l.item=items.id AND g.name='staff' AND l.weight=2)",
"UPDATE items SET note=CASE WHEN EXISTS(SELECT 1 FROM links WHERE item=items.id AND weight=0) THEN 'changed' ELSE note END",
"UPDATE items SET note='x' WHERE id IN (SELECT l.item FROM links l JOIN groups g ON l.grp=g.id WHERE g.active=0 AND l.weight=9)",
"UPDATE items AS i SET note='changed' FROM links l JOIN groups g ON l.grp=g.id WHERE l.item=i.id AND g.active=0 AND l.weight=3",
"UPDATE items SET note='lost' WHERE LOWER(label)='archived' AND quantity<0",
"UPDATE items SET note='lost' WHERE length(label)=5 AND quantity=1",
"DELETE FROM links WHERE (weight>0 AND weight<3) OR (grp IS NULL AND weight=0)",
"UPDATE items SET note='lost' WHERE label='alpha' AND (quantity=1 OR note IS NULL)",
"UPDATE items SET label=trim(label) WHERE label LIKE 'a%' AND quantity=0",
"ALTER TABLE items ADD COLUMN extra TEXT; UPDATE items SET extra='new' WHERE label='alpha' AND quantity=0",
"ALTER TABLE items ADD COLUMN extra INTEGER; UPDATE items SET extra=CASE WHEN note IS NULL AND quantity=0 THEN 1 ELSE 2 END",
"UPDATE items SET label=label WHERE label IN ('alpha','beta') AND quantity BETWEEN 0 AND 2",
"UPDATE items SET quantity=quantity WHERE NOT(label='cancelled' OR quantity=0)",
"ALTER TABLE items ADD COLUMN extra TEXT; UPDATE items SET extra=label WHERE label LIKE 'old-%' AND quantity=5",
"UPDATE items SET note=note WHERE EXISTS (SELECT 1 FROM links WHERE item=items.id AND weight=0)",
"UPDATE items SET note=note WHERE id IN (SELECT item FROM links WHERE grp IS NULL AND weight=0)",
"ALTER TABLE items ADD COLUMN extra TEXT; UPDATE items SET extra=CASE label WHEN 'alpha' THEN 'a' WHEN 'beta' THEN 'b' ELSE 'c' END",
"UPDATE links SET weight=weight WHERE grp IS NULL OR weight BETWEEN 1 AND 3",
"ALTER TABLE items ADD COLUMN extra INT; UPDATE items SET extra=7 WHERE label='beta' OR quantity=0",
"UPDATE items SET note=note WHERE LOWER(label)='archived' AND quantity<0",
"CREATE INDEX item_label ON items(label)",
"ALTER TABLE groups RENAME COLUMN name TO title",
"ALTER TABLE groups ADD COLUMN extra TEXT DEFAULT 'x'",
"UPDATE items SET note=CASE WHEN note IS NULL THEN note ELSE note END",
"UPDATE items SET note=note WHERE label='alpha' AND (quantity=0 OR quantity=1)",
"UPDATE items SET note=note WHERE label IS NOT NULL AND quantity>0",
"UPDATE items SET note=note WHERE rate BETWEEN 0.5 AND 1.5 OR label LIKE 'a%'",
"UPDATE items SET note=note WHERE id IN (SELECT l.item FROM links l JOIN groups g ON l.grp=g.id WHERE g.active=1)",
"UPDATE items SET note='x' WHERE quantity=17 AND quantity=18",
"UPDATE items SET note=note WHERE random()=3",
"UPDATE items SET note=note WHERE label='only-impossible' AND label='another-impossible'",
"UPDATE items SET note=note WHERE abs(quantity)=9223372036854775807 AND label='only'",
"UPDATE items SET note=note WHERE id IS NULL",
"UPDATE items SET note=note WHERE quantity IN (SELECT weight FROM links WHERE weight<0 AND weight>0)",
"WITH target AS (SELECT id FROM items WHERE label='alpha' AND quantity=0) UPDATE items SET note='lost' WHERE id IN (SELECT id FROM target)",
"UPDATE items SET note='lost' WHERE id NOT IN (SELECT item FROM links WHERE weight=0)",
"UPDATE items SET note=note WHERE (quantity=0 AND label='alpha') OR (quantity=2 AND label='beta')",
"UPDATE items SET note='lost' WHERE label GLOB 'old-*' AND quantity=5",
"UPDATE items SET note='lost' WHERE note IS NULL AND label='cancelled' AND quantity=0",
"UPDATE items SET note='lost' WHERE label='active' AND quantity=10 AND rate=2",
"UPDATE items SET note=note WHERE quantity=0 AND note IS NULL AND label='cancelled'",
"UPDATE items SET note=CASE WHEN label='beta' AND quantity=0 THEN 'lost' WHEN label='alpha' AND quantity=1 THEN 'changed' ELSE note END",
"UPDATE items SET note=note WHERE NOT EXISTS(SELECT 1 FROM links l WHERE l.item=items.id AND l.grp IS NULL)"
]
# Rows for a broad fixture including relationships; DELETE of parent may be
# rejected by referential integrity, which the native oracle reports separately.
out=[{"id":f"F{i+1:03}","schema":BASE,"seed":ROWS,"migration":m+";"} for i,m in enumerate(entries)]
data=(json.dumps(out,indent=2)+"\n").encode()
(ROOT/"frozen.json").write_bytes(data)
(ROOT/"frozen.sha256").write_text(hashlib.sha256(data).hexdigest()+"  frozen.json\n")
print(len(out),hashlib.sha256(data).hexdigest())
