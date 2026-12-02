"""Find UI wiring that cannot fire.

The refresh button bug was exactly this shape: `bind("refresh-changes", ...)`
existed in app.js, no element carried that id, and `bind()` is null-safe, so
the handler died silently -- no error, no warning, just a control that did
nothing. Auditing every binding finds the rest of them in one pass.

`val("id")` and `text("id", ...)` take the id as a variable, so the literal
`$("id")` never appears in the source; those calls are extracted separately or
the audit reports false positives.
"""

import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
HTML = (ROOT / "frontend" / "index.html").read_text(encoding="utf-8")
JS = (ROOT / "frontend" / "app.js").read_text(encoding="utf-8")

html_ids = set(re.findall(r'id="([^"]+)"', HTML))

bound = set(re.findall(r'bind\("([^"]+)"', JS))
dollar = set(re.findall(r'\$\("([^"]+)"\)', JS))
getbyid = set(re.findall(r'getElementById\("([^"]+)"\)', JS))
queried = set(re.findall(r'querySelector(?:All)?\("#([a-zA-Z0-9_-]+)"', JS))
# helpers that take the id as a variable
valued = set(re.findall(r'\bval\("([^"]+)"\)', JS))
texted = set(re.findall(r'\btext\("([^"]+)"', JS))
numbered = set(re.findall(r'positiveInt\("([^"]+)"', JS))
referenced = bound | dollar | getbyid | queried | valued | texted | numbered

dead_bindings = sorted(b for b in bound if b not in html_ids)
# ids the JS reaches for but that exist nowhere: a control the user can never see
missing = sorted(r for r in referenced if r not in html_ids)

print(f"html ids: {len(html_ids)}")
print(f"bind() calls: {len(bound)}")
print(f"distinct ids the JS reaches for: {len(referenced)}")
print()
print(f"bind() with no element ({len(dead_bindings)}):")
for b in dead_bindings:
    print(f"  {b}")
print()
print(f"reached-for ids that exist nowhere ({len(missing)}):")
for m in missing:
    print(f"  {m}")

if dead_bindings or missing:
    print("\nRESULT: dead wiring found")
    sys.exit(1)
print("\nRESULT: every binding has an element")
