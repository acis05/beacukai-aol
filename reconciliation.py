def stale_details(existing, current):
    current=set(current)
    parents={r.rsplit(':',1)[0] for r in current}
    return sorted(r for r in existing if r not in current and r.rsplit(':',1)[0] in parents)
