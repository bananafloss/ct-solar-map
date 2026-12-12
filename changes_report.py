"""Compare two versions of a map's project list and write a dated change report.

  python3 changes_report.py OLD.json NEW.json [report.md]

Works for both maps:
  - CT map: projects.json  ({"projects": [...]}, keyed by "dk", place in "town")
  - Midwest map: data.json ({"states": {"OH": {"projects": [...]}}}, keyed by EIA plant id or state case)
The grouped report is also stored in NEW.json under meta.reports (newest last), so the page can show it.
"""
import json, sys, datetime

LABEL = {"oper": "operating", "constr": "under construction", "appr": "approved, not built",
         "appr_win": "approved, not built", "appr_old": "approved, not built", "pending": "under review",
         "denied": "denied", "withdrawn": "withdrawn", "lapsed": "approval lapsed"}
GROUPS = [("new", "New applications and proposals"), ("decided", "Decisions on pending cases"),
          ("constr", "Moved to construction"), ("oper", "Now operating"),
          ("other", "Other status changes"), ("gone", "No longer listed")]


def items(doc):
    if "states" in doc:
        for st, S in doc["states"].items():
            for p in S["projects"]:
                k = f"{st}:EIA{p['eia']}:{p['tech']}" if p.get("eia") else f"{st}:{p.get('case')}"
                yield k, p, f"{p.get('county', '')} County, {st}"
    else:
        for p in doc["projects"]:
            yield p["dk"], p, p.get("town", "")


def norm(c):
    return "appr" if c in ("appr_win", "appr_old") else c


def describe(p, place):
    name = p.get("name") or p.get("dk")
    extra = p.get("dk") if p.get("name") and p.get("dk") else p.get("case")
    mw = f", {p['mw']} MW" if p.get("mw") else ""
    return f"{name} ({place}{mw})" + (f" [{extra}]" if extra and extra != name else "")


def compare(old, new):
    O = {k: (p, pl) for k, p, pl in items(old)}
    N = {k: (p, pl) for k, p, pl in items(new)}
    out = {g: [] for g, _ in GROUPS}
    for k, (p, pl) in N.items():
        c = norm(p["cat"])
        if k not in O:
            grp = "new" if c == "pending" else ("oper" if c == "oper" else "constr" if c == "constr" else "other")
            out[grp].append(f"{describe(p, pl)}: newly listed, {LABEL.get(c, c)}")
            continue
        c0 = norm(O[k][0]["cat"])
        if c0 == c:
            continue
        line = f"{describe(p, pl)}: {LABEL.get(c0, c0)} → {LABEL.get(c, c)}"
        if p.get("when") or p.get("decision"):
            line += f" ({p.get('when') or p.get('decision')})"
        if c0 == "pending" and c in ("appr", "denied", "withdrawn"):
            out["decided"].append(line)
        elif c == "constr":
            out["constr"].append(line)
        elif c == "oper":
            out["oper"].append(line)
        else:
            out["other"].append(line)
    for k, (p, pl) in O.items():
        if k not in N:
            out["gone"].append(describe(p, pl))
    return out


def render(out, title, date):
    lines = [f"# {title}: changes as of {date}", ""]
    if not any(out.values()):
        return "\n".join(lines + ["No changes since the last update."]) + "\n"
    for g, head in GROUPS:
        if out[g]:
            lines += [f"## {head} ({len(out[g])})", ""] + [f"- {x}" for x in sorted(out[g])] + [""]
    return "\n".join(lines)


if __name__ == "__main__":
    old, new = json.load(open(sys.argv[1])), json.load(open(sys.argv[2]))
    date = datetime.date.today().isoformat()
    out = compare(old, new)
    title = "Wind and solar in four Midwest states" if "states" in new else "Solar farms in Connecticut"
    md = render(out, title, date)
    path = sys.argv[3] if len(sys.argv) > 3 else "report.md"
    open(path, "w").write(md)
    new.setdefault("meta", {}).setdefault("reports", []).append(
        {"date": date, "groups": {g: out[g] for g, _ in GROUPS if out[g]}})
    new["meta"]["reports"] = new["meta"]["reports"][-8:]
    json.dump(new, open(sys.argv[2], "w"), separators=(",", ":"))
    print(md)
