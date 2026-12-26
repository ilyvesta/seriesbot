"""Pure validation and aggregate reporting for an external digest preview."""
def preview_digest(draft,render):
    """Validate an automatic ranking, but preserve intentionally curated order."""
    order=draft["order"]
    if len(order)!=len(set(order)) or len(order)>draft["cap"] or any(sid not in draft["entries"] for sid in order):
        raise RuntimeError("Digest selection is invalid")
    entries=[draft["entries"][sid] for sid in order]
    if not draft.get("manual_order") and not all(float(entries[i].get("popularity",0))>=float(entries[i+1].get("popularity",0)) for i in range(len(entries)-1)):
        raise RuntimeError("Automatic digest ranking is not sorted")
    return {"selected":len(entries),"scored":sum(bool(x.get("popularity")) for x in entries),
            "message_chars":len(render(entries)) if entries else 0,
            "titles":[e["title"] for e in entries],"manual_order":bool(draft.get("manual_order")),
            "selection":draft.get("selection_diagnostics",{})}

