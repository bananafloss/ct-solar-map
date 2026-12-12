#!/usr/bin/env python3
"""Quarterly refresh for the "Solar Farms in Connecticut" map.

Usage:
  python3 update.py run        # fetch sources, update projects.json, write review.json and changes.txt
  python3 update.py apply F    # apply Claude's reviewed decisions in JSON file F to projects.json

Sources: Connecticut Siting Council petition and docket lists and pending-matters page;
EIA-860M monthly generator inventory (newest file that downloads).
Every status change is appended to the project's "hist" list, so projects.json keeps
the record of each project moving from pending to approved to built.
"""
import json, re, html, subprocess, sys, datetime, os, tempfile, collections

TODAY = datetime.date.today().isoformat()
HERE = os.path.dirname(os.path.abspath(__file__))
P_JSON, M_JSON = os.path.join(HERE, "projects.json"), os.path.join(HERE, "map.json")
REVIEW, CHANGES = os.path.join(HERE, "review.json"), os.path.join(HERE, "changes.txt")
CSC = {
    "petitions": "https://portal.ct.gov/csc/decisions/petition-lists/petition-list-1500-1999",
    "dockets": "https://portal.ct.gov/csc/decisions/docketlists/docket-list-nos500-999",
    "pending": "https://portal.ct.gov/csc/1_applications-and-other-pending-matters/pending-matters",
}
EIA_INDEX = "https://www.eia.gov/electricity/data/eia860m/"
MIN_PETITION, MIN_DOCKET = 1601, 500          # the map tracks outcomes from these numbers on
MONTHS = "Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec".split()
APPROVED_CATS = {"appr_win", "appr_old", "constr"}


def fetch(url, binary=False):
    r = subprocess.run(["curl", "-sL", "-m", "180", "-A", "Mozilla/5.0", url], capture_output=True)
    if r.returncode:
        raise RuntimeError(f"download failed: {url}")
    return r.stdout if binary else r.stdout.decode("utf-8", "ignore")


def plain(s):
    s = html.unescape(re.sub(r"<[^>]+>", " ", s))
    return re.sub(r"\s+", " ", s)


def key_of(dk):
    """'Petition 1708' -> '1708', 'Docket 492A' -> 'D492A'."""
    m = re.match(r"(Petition|Docket)\s+(\d+[A-Z]?)", dk or "")
    if not m:
        return None
    return ("D" if m.group(1) == "Docket" else "") + m.group(2)


def base(k):
    return re.sub(r"[A-Z]$", "", k)


def iso_date(mmddyy):
    m, d, y = mmddyy.split("/")
    y = int(y) + (2000 if len(y) == 2 else 0)
    return f"{y}-{int(m):02d}-{int(d):02d}"


def month_str(mmddyy):
    m, d, y = mmddyy.split("/")
    y = int(y) + (2000 if len(y) == 2 else 0)
    return f"{MONTHS[int(m)-1]} {y}", f"{y}-{int(m):02d}"


# ---------------------------------------------------------------- Siting Council
OUTCOME = re.compile(r"(Approved|Denied(?: with(?:out)? Prejudice)?|Withdrawn|Dismissed|"
                     r"Rejected as Incomplete|Rejected|Not Required)\s*(?:on\s*)?(\d{1,2}/\d{1,2}/\d{2,4})", re.I)
MARK = re.compile(r"(PETITION NO\.?\s*\d{3,4}[A-Z]?|DOCKET NO\.?\s*\d{3}[A-Z]?)", re.I)


def csc_entries(text):
    parts = MARK.split(text)
    out = []
    for i in range(1, len(parts), 2):
        mark, body = parts[i], parts[i + 1]
        num = re.search(r"\d+[A-Z]?", mark.upper()).group(0)
        key = ("D" if mark.upper().startswith("DOCKET") else "") + num
        if len(body.strip()) < 60 and out:      # "(Link to PETITION NO. 1395A ) Approved ..." belongs to the previous entry
            out[-1]["body"] += " " + mark + body
            continue
        out.append({"key": key, "body": body})
    return out


def parse_case(e, towns):
    b = e["body"]
    e["solar"] = bool(re.search(r"solar", b, re.I))
    m = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(megawatt|MW)", b, re.I)
    k = re.search(r"(\d+(?:\.\d+)?)\s*-?\s*(kilowatt|kW)", b, re.I)
    e["mw"] = float(m.group(1)) if m else (round(float(k.group(1)) / 1000, 3) if k else None)
    found = []
    head = b.split(", Connecticut")[0] if ", Connecticut" in b else b[:400]
    tail = head.split(",")[-1] if "," in head else head
    for seg in re.split(r"\band\b|/|&", tail):
        seg = seg.strip().lower()
        hit = [t for t in towns if seg.endswith(t.lower())]
        if hit:
            found.append(max(hit, key=len))
    e["towns"] = found
    outs = OUTCOME.findall(b)
    e["outcome"] = outs[-1] if outs else None
    return e


def csc_scan(towns):
    entries = {}
    for src in ("petitions", "dockets"):
        for e in csc_entries(plain(fetch(CSC[src]))):
            entries[e["key"]] = parse_case(e, towns)
    pe = csc_entries(plain(fetch(CSC["pending"])))
    pend = {e["key"] for e in pe}
    for e in pe:
        if e["key"] not in entries:
            entries[e["key"]] = parse_case(e, towns)
    return entries, pend


def case_url(key):
    if key.startswith("D"):
        return "https://portal.ct.gov/csc/decisions/docketlists/docket-list-nos500-999"
    n = int(re.sub(r"\D", "", key))
    lo = (n - 1) // 100 * 100 + 1
    return f"https://portal.ct.gov/csc/3_petitions/petition-nos-{lo}-{lo+99}/pe{key.lower()}"


def decision_excerpt(key, list_html_cache={}):
    """Find the case's Decision and Order (or decision letter) PDF and return (url, excerpt)."""
    try:
        if key.startswith("D"):
            src = list_html_cache.setdefault("d", fetch(CSC["dockets"]))
            i = src.find("DOCKET NO. " + key[1:])
            links = re.findall(r'href="([^"]+\.pdf[^"]*)"', src[i:i + 4000]) if i >= 0 else []
            links = [l for l in links if "do" + key[1:].lower() in l.lower()]
            pdfs = [l for l in links if re.search(r"_do|decision", l, re.I) and "fof" not in l.lower() and "opn" not in l.lower()]
        else:
            page = fetch(case_url(key))
            links = re.findall(r'href="([^"]+\.pdf[^"]*)"', page)
            pdfs = [l for l in links if re.search(r"decision|_dr|ruling", l, re.I)]
        if not pdfs:
            return None, ""
        url = html.unescape(pdfs[-1])
        url = "https://portal.ct.gov" + url if url.startswith("/") else url
        tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False); tmp.write(fetch(url, binary=True)); tmp.close()
        txt = subprocess.run(["pdftotext", "-layout", tmp.name, "-"], capture_output=True, text=True).stdout
        os.unlink(tmp.name)
        txt = re.sub(r"\s+", " ", txt)
        m = (re.search(r"At a (regular|special|public) meeting", txt) or
             re.search(r"(Pursuant to|the Council (hereby )?(finds|approves|denies|grants|issues))", txt))
        verdict = ("Denied" if re.search(r"\b(denies|is denied|hereby deny)\b", txt) else
                   "Approved" if re.search(r"(would not have a substantial adverse|issued a Declaratory Ruling|"
                                           r"hereby (grants|issues|approves)|approves? the (petition|application))", txt) else None)
        decision_excerpt.verdict = verdict
        return url, txt[m.start() if m else 0:][:1400]
    except Exception as ex:
        decision_excerpt.verdict = None
        return None, f"(could not read decision: {ex})"


def cat_of_outcome(o):
    w = o.lower()
    if w.startswith("approved"):
        return "appr_win"
    if w.startswith("denied"):
        return "denied"
    return "withdrawn"


# ---------------------------------------------------------------- EIA-860M
def eia_scan():
    import openpyxl
    idx = fetch(EIA_INDEX)
    links = re.findall(r'href="([^"]*generator\d{4}\.xlsx)"', idx)
    for ln in links:
        url = "https://www.eia.gov" + ln if ln.startswith("/") else ln
        data = fetch(url, binary=True)
        if data[:2] != b"PK":
            continue
        tmp = tempfile.NamedTemporaryFile(suffix=".xlsx", delete=False)
        tmp.write(data); tmp.close()
        wb = openpyxl.load_workbook(tmp.name, read_only=True)
        label = re.search(r"/(\w+)_generator(\d{4})", url)
        label = f"EIA-860M {label.group(1).title()} {label.group(2)}"
        plants = {}
        for sheet in ("Operating", "Planned"):
            rows = wb[sheet].iter_rows(values_only=True)
            hdr = None
            for r in rows:
                if r and r[0] == "Entity ID":
                    hdr = [str(x) for x in r]
                    break
            ix = {h: i for i, h in enumerate(hdr)}
            for r in rows:
                if not r or r[ix["Plant State"]] != "CT" or "Solar" not in str(r[ix["Technology"]]):
                    continue
                pid = r[ix["Plant ID"]]
                p = plants.setdefault(pid, {"id": pid, "name": str(r[ix["Plant Name"]]).strip(),
                                            "county": str(r[ix["County"]]).strip(), "mw": 0.0,
                                            "sheet": sheet, "status": str(r[ix["Status"]]), "ym": None})
                p["mw"] += float(r[ix["Nameplate Capacity (MW)"]] or 0)
                mo = r[ix["Operating Month" if sheet == "Operating" else "Planned Operation Month"]]
                yr = r[ix["Operating Year" if sheet == "Operating" else "Planned Operation Year"]]
                if mo and yr:
                    ym = f"{int(yr)}-{int(mo):02d}"
                    p["ym"] = min(p["ym"], ym) if p["ym"] else ym
        os.unlink(tmp.name)
        for p in plants.values():
            p["mw"] = round(p["mw"], 3)
        return label, plants
    raise RuntimeError("no EIA-860M file could be downloaded")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


# ---------------------------------------------------------------- history
def ensure_hist(p):
    if "hist" in p:
        return
    h = []
    if p.get("yr") and p["cat"] not in ("pending",):
        h.append({"d": str(p["yr"]), "s": "approved", "src": "Siting Council"})
    if p.get("online"):
        h.append({"d": p["online"], "s": "oper", "src": "EIA-860M"})
    h.append({"d": "2026-12-12", "s": p["cat"], "src": "baseline"})
    p["hist"] = h


def set_cat(p, cat, src, changes, when=None, note=None, d=None):
    if p["cat"] == cat and not when:
        return
    old = p["cat"]
    p["cat"] = cat
    if when:
        p["when"] = when
    if note:
        p["note"] = note
    p["hist"].append({"d": d or TODAY, "s": cat, "src": src})
    changes.append(f"{p['dk']} ({p['town']}): {old} -> {cat} [{src}]")


# ---------------------------------------------------------------- run
def run():
    P = json.load(open(P_JSON))
    M = json.load(open(M_JSON))
    towns = [t["n"] for t in M["towns"]]
    county = {t["n"].lower(): t["county"] for t in M["towns"]}
    cen = {t["n"].lower(): (t["cx"], t["cy"]) for t in M["towns"]}
    projects = P["projects"]
    for p in projects:
        if not p.get("yr"):
            y = re.search(r"(20\d\d)", p.get("when", ""))
            if y:
                p["yr"] = int(y.group(1))
        ensure_hist(p)
    csc_seen = set(P["meta"].get("csc_seen", []))
    bykey = {key_of(p["dk"]): p for p in projects if key_of(p["dk"])}
    changes, review = [], []

    # Siting Council
    entries, pend = csc_scan(towns)
    for key, e in sorted(entries.items()):
        if not e["solar"]:
            continue
        n = int(re.sub(r"\D", "", key))
        if (key.startswith("D") and n < MIN_DOCKET) or (not key.startswith("D") and n < MIN_PETITION):
            continue
        p = bykey.get(key)
        dk = ("Docket " + key[1:]) if key.startswith("D") else ("Petition " + key)
        if p is None:
            sibling = [q for k, q in bykey.items() if base(k) == base(key)]
            town = " + ".join(e["towns"]) or "?"
            if sibling:
                if key not in csc_seen:
                    review.append({"type": "related_filing", "key": key, "of": sibling[0]["dk"],
                                   "outcome": " ".join(e["outcome"]) if e["outcome"] else None,
                                   "url": case_url(key), "text": e["body"][-400:]})
                csc_seen.add(key)
                continue
            if not e["outcome"] and key.startswith("D") and key not in pend and "Decision and Order" in e["body"]:
                u, ex = decision_excerpt(key)
                if decision_excerpt.verdict:
                    e["outcome"] = (decision_excerpt.verdict, None)
            if e["outcome"]:
                cat = cat_of_outcome(e["outcome"][0])
                when = e["outcome"][0].split()[0].lower() + (" " + month_str(e["outcome"][1])[0] if e["outcome"][1] else "")
            elif key in pend:
                cat, when = "pending", "filed, pending"
            else:
                review.append({"type": "new_case_no_outcome", "key": key, "url": case_url(key),
                               "text": e["body"][:500]})
                continue
            if sibling and cat == "appr_win":
                review.append({"type": "amendment", "key": key, "of": sibling[0]["dk"], "url": case_url(key),
                               "text": e["body"][:500]})
                continue
            if not e["towns"]:
                review.append({"type": "town_unknown", "key": key, "url": case_url(key), "text": e["body"][:500]})
                continue
            x, y = cen[e["towns"][0].lower()]
            p = {"dk": dk, "town": town, "mw": e["mw"], "cat": cat, "when": when, "x": x, "y": y,
                 "placed": "town center", "note": re.sub(r"\s+", " ", e["body"][:160]).strip(),
                 "hist": [{"d": month_str(e["outcome"][1])[1] if e["outcome"] and e["outcome"][1] else TODAY,
                           "s": cat, "src": "Siting Council list"}]}
            if cat == "appr_win" and e["outcome"] and e["outcome"][1]:
                p["ad"] = iso_date(e["outcome"][1])      # decision date; the 3-year build clock runs from here
            projects.append(p); bykey[key] = p
            changes.append(f"NEW {dk} ({town}, {e['mw']} MW): {cat}")
            if cat != "pending":
                u, ex = decision_excerpt(key)
                review.append({"type": "read_decision", "key": key, "dk": dk, "provisional": cat,
                               "decision_url": u, "excerpt": ex})
        elif p["cat"] == "pending":
            if not e["outcome"] and key not in pend and "Decision and Order" in e["body"]:
                u, ex = decision_excerpt(key)
                if decision_excerpt.verdict:
                    e["outcome"] = (decision_excerpt.verdict, None)
            if e["outcome"]:
                cat = cat_of_outcome(e["outcome"][0])
                when = e["outcome"][0].split()[0].lower() + (" " + month_str(e["outcome"][1])[0] if e["outcome"][1] else "")
                set_cat(p, cat, "Siting Council list", changes, when=when,
                        d=month_str(e["outcome"][1])[1] if e["outcome"][1] else None)
                if cat == "appr_win" and e["outcome"][1]:
                    p["ad"] = iso_date(e["outcome"][1])
                u, ex = decision_excerpt(key)
                review.append({"type": "read_decision", "key": key, "dk": dk, "provisional": cat,
                               "decision_url": u, "excerpt": ex})
            elif key not in pend and key not in csc_seen:
                review.append({"type": "pending_case_left_list", "key": key, "url": case_url(key),
                               "text": e["body"][-500:]})
                csc_seen.add(key)

    # EIA-860M
    label, plants = eia_scan()
    seen = set(P["meta"].get("eia_seen", []))
    byname = {norm(pl["name"]): pl for pl in plants.values()}
    linked = {norm(p["name"]) for p in projects if p.get("name")}
    for p in projects:
        if p["cat"] not in APPROVED_CATS and not (p["cat"] == "oper" and p.get("name")):
            continue
        pl = byname.get(norm(p.get("name"))) if p.get("name") else None
        if pl is None and p["cat"] in APPROVED_CATS:
            cty = {county.get(t.strip().lower()) for t in p["town"].split("+")}
            cands = [q for q in plants.values()
                     if q["county"] in cty and p.get("mw") and abs(q["mw"] - p["mw"]) <= 0.06
                     and norm(q["name"]) not in linked
                     and (q["sheet"] == "Operating" or q["status"].startswith(("(U)", "(V)")))
                     and (not p.get("yr") or not q["ym"] or int(q["ym"][:4]) >= int(p["yr"]))]
            if len(cands) == 1 and any(norm(t) in norm(cands[0]["name"]) for t in p["town"].split("+")):
                pl = cands[0]
                p["name"] = pl["name"]; linked.add(norm(pl["name"]))
                changes.append(f"{p['dk']}: linked to EIA plant '{pl['name']}'")
            elif cands and any(str(q["id"]) not in seen for q in cands):
                review.append({"type": "eia_candidates", "dk": p["dk"], "town": p["town"], "mw": p["mw"],
                               "candidates": [{k: q[k] for k in ("id", "name", "county", "mw", "sheet", "status", "ym")}
                                              for q in cands]})
                seen.update(str(q["id"]) for q in cands)
        if pl is None:
            continue
        if pl["sheet"] == "Operating" and p["cat"] != "oper":
            p["online"] = pl["ym"]
            p["verified"] = f"{label}: '{pl['name']}' operating since {pl['ym']}"
            p["when"] = re.sub(r" · online.*", "", p.get("when", "")) + f" · online {pl['ym']}"
            set_cat(p, "oper", label, changes, d=pl["ym"])
        elif pl["sheet"] == "Planned" and pl["status"].startswith(("(U)", "(V)")) and p["cat"] != "constr":
            p["verified"] = f"{label}: under construction, expected online {pl['ym']}"
            set_cat(p, "constr", label, changes)
    for pl in plants.values():
        if norm(pl["name"]) in linked or pl["mw"] < 1 or str(pl["id"]) in seen:
            continue
        recent = pl["sheet"] == "Planned" or (pl["ym"] and pl["ym"] >= "2025-01")
        if recent:
            review.append({"type": "eia_plant_unlinked", **{k: pl[k] for k in ("id", "name", "county", "mw", "sheet", "status", "ym")}})
        seen.add(str(pl["id"]))

    P["meta"].update({"updated": TODAY, "eia_file": label, "csc_checked": TODAY,
                      "eia_seen": sorted(seen), "csc_seen": sorted(csc_seen)})
    P["meta"].setdefault("log", []).append({"date": TODAY, "changes": changes or ["No changes"]})
    json.dump(P, open(P_JSON, "w"), indent=0)
    json.dump(review, open(REVIEW, "w"), indent=1)
    with open(CHANGES, "w") as f:
        f.write(f"Update {TODAY} ({label})\n" + "\n".join(changes or ["No changes"]) +
                f"\n\nItems for review: {len(review)}\n" +
                "\n".join(f"- {r['type']}: {r.get('dk') or r.get('key') or r.get('name')}" for r in review) + "\n")
    print(open(CHANGES).read())
    return 0


def apply(path):
    """decisions: [{"dk": "Petition 1720", "cat": "denied", "when": "denied Nov 2026", "note": "...",
                    "name": optional EIA plant name, "mw": optional, "town": optional, "remove": optional bool}]"""
    P = json.load(open(P_JSON))
    M = json.load(open(M_JSON))
    cen = {t["n"].lower(): (t["cx"], t["cy"]) for t in M["towns"]}
    byd = {p["dk"]: p for p in P["projects"]}
    changes = []
    for d in json.load(open(path)):
        p = byd.get(d["dk"])
        if d.get("remove"):
            if p:
                P["projects"].remove(p); changes.append(f"{d['dk']}: removed ({d.get('note','')})")
            continue
        if p is None:
            town = d["town"]; x, y = cen[town.split(" + ")[0].lower()]
            p = {"dk": d["dk"], "town": town, "mw": d.get("mw"), "cat": d["cat"], "when": d.get("when", ""),
                 "x": x, "y": y, "placed": "town center", "hist": []}
            P["projects"].append(p); byd[d["dk"]] = p
            p["hist"].append({"d": TODAY, "s": d["cat"], "src": "Claude review of decision"})
            changes.append(f"NEW {d['dk']}: {d['cat']}")
        else:
            ensure_hist(p)
            if d.get("cat") and d["cat"] != p["cat"]:
                set_cat(p, d["cat"], "Claude review of decision", changes)
        for k in ("when", "note", "name", "mw", "town", "verified", "online", "ad"):
            if d.get(k) is not None:
                p[k] = d[k]
        if d.get("note"):
            changes.append(f"{d['dk']}: note updated")
    P["meta"]["log"][-1]["changes"] = [c for c in P["meta"]["log"][-1]["changes"] if c != "No changes"] + changes
    json.dump(P, open(P_JSON, "w"), indent=0)
    print("\n".join(changes) or "nothing applied")


if __name__ == "__main__":
    if len(sys.argv) > 2 and sys.argv[1] == "apply":
        apply(sys.argv[2])
    else:
        sys.exit(run())
