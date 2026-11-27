"""Routing: minAgent's understanding, routing and fallback (PAF §1.2, §10).

Responsibility split, per the framework contract:

```
minAgent  ── understand ──▶ route ──▶ coordinate ──▶ fall back
   │                                                        
   └──▶ Code Engine: professional software engineering execution only
```

The engine never decides *whether* it should run.  This package does:

* :mod:`routing.intent` — signal extraction from an instruction (verbs, code
  nouns, identifiers, source paths, project markers, negation).
* :mod:`routing.task_router` — the three-band decision: general /
  simple_coding / software_engineering.
* :mod:`routing.dispatch` — coordination: warm the engine for engineering work,
  and **fall back to minAgent's own tools** when it is not engineering work, or
  when the engine is unavailable, fails to start, or fails mid-task.

Keeping these out of :mod:`engines` is the point: an engine that routes
itself can also decide it is never at fault.
"""

from __future__ import annotations

__all__ = ["dispatch", "intent", "task_router"]
