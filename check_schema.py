import sqlite3
c = sqlite3.connect("finance.db")
print([r[0] for r in c.execute("select name from sqlite_master where type='table'")])
print([r[1] for r in c.execute("pragma table_info(transactions)")])
