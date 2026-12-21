"""Count element paths and attributes in an XML file: xmlpaths.py FILE MAX_DEPTH."""
import sys
import collections
import xml.etree.ElementTree as ET
root = ET.parse(sys.argv[1]).getroot()
depth = int(sys.argv[2])
print(root.tag, root.attrib)
paths = collections.Counter()
attrs = {}
def walk(e, p):
    p = f"{p}/{e.tag}"
    paths[p] += 1
    attrs.setdefault(p, set()).update(e.attrib)
    for c in e:
        walk(c, p)


walk(root, "")
for p, n in paths.items():
    if p.count("/") <= depth:
        print(f"{n:5} {p}  {sorted(attrs[p])[:12]}")
