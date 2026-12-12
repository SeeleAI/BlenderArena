"""World-space bounds used by the shared render audit; no feature rules."""
def bounds(tris):
    pts=[p for t in tris for p in t[:3]]
    lo=[min(p[k] for p in pts) for k in range(3)]
    hi=[max(p[k] for p in pts) for k in range(3)]
    return {"min":lo,"max":hi,"center":[(lo[k]+hi[k])/2 for k in range(3)],"dimensions":[hi[k]-lo[k] for k in range(3)]}
