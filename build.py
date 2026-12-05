#!/usr/bin/env python3
"""Static search index of Thailand's VAT registrants — juristic persons only.

Source: the Revenue Department's open data "รายชื่อผู้ประกอบการจดทะเบียนภาษีมูลค่าเพิ่ม"
(https://data.rd.go.th/dataset/vat_taxpayeraddress_10_01 — licence Open Data Common, updated monthly):
    https://data.rd.go.th/datafiles/vat/VAT_TaxpayerAddress_01.csv   Bangkok
    https://data.rd.go.th/datafiles/vat/VAT_TaxpayerAddress_02.csv   every other province

    python3 build.py VAT_TaxpayerAddress_01.csv VAT_TaxpayerAddress_02.csv --out site --check

What is written (plain JSON, read by a browser straight from static hosting — no server):
    meta.json            when it was built, the counts, the keys of the shards below, the words the name index leaves out
                         (stop = legal words; common = words too many registrants have — a key only for a registrant
                         whose name has no other word)
    t/<digits>.json      by tax ID: { tin: [name, branches_total, [branch, …]] } — the shard of a tax ID is the longest key
                         of meta.t that its 13 digits start with; at most INLINE branches are in the shard (head office
                         first), a registrant with more has them all in b/<tin>.json
    b/<tin>.json         every branch of a registrant with more than INLINE branches
    n/<hex>.json         by name: [[name, tin, province, branches_total], …] of the registrants one of whose name words
                         starts with the key (hex = the key's UTF-16 code units, 4 hex digits each). A key ending in "$"
                         holds the words that ARE the key (shorter than its sibling keys)
    A branch = [branch_no, establishment_name ("" = the registrant's name), address_line, tambon, amphur, province,
                postcode, approved (Buddhist-era date as published)]

Who is left out (this index is public, so natural persons are not in it):
    - a tax ID that does not start with 0 — a citizen ID (a natural person)
    - 0991… (persons without a citizen ID, estates), a name that starts with a personal title, married couples, estates
    - ordinary partnerships / groups of persons that are not juristic persons (ห้างหุ้นส่วนสามัญ / คณะบุคคล under 0992…)
    - "… โดยนาย…" (the person acting for an entity) is cut from a name
"""
import argparse
import codecs
import collections
import csv
import json
import os
import re
import shutil
import sys
import time
import unicodedata

MAX_BYTES = 400_000  # a shard is split while it is larger than this (and can be)
INLINE = 50  # branches of a registrant kept in its t/ shard
MIN_KEY = 2  # the shortest key of the name index
MAX_KEY = 8
COMMON = 3000  # a word in the names of more registrants than this is not a key of the name index
COLUMNS = 18

TITLE = r"(นาย|นางสาว|นาง|น\.ส\.|ด\.ช\.|ด\.ญ\.|เด็กชาย|เด็กหญิง|mr\b\.?|mrs\b\.?|miss\b|ms\b\.?)"
TITLE_START = re.compile(r"^\W*" + TITLE, re.I)
PERSON_KIND = re.compile(r"^\W*(คู่สมรส|กองมรดก|ห้างหุ้นส่วนสามัญ(?!นิติบุคคล)|คณะบุคคล)")
AGENT_TAIL = re.compile(r"\s*\(?\s*(กระทำการแทน|กระทำแทน|ทำการแทน)?\s*โดย\s*" + TITLE + r".*$", re.I)

# the name index: words are what is between these; the words below are not indexed (a search leaves them out too)
SPLIT = r"[\s.,;:()\[\]{}\-_/\\&+'\"“”‘’!?@#*|<>=~`^%$]+"
STOP = [
    "บริษัท", "จำกัด", "มหาชน", "ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญนิติบุคคล", "ห้างหุ้นส่วนสามัญ", "ห้างหุ้นส่วน", "หจก", "บจก", "บมจ",
    "ประเทศไทย", "ไทยแลนด์", "และ", "แอนด์",
    "co", "ltd", "limited", "company", "inc", "corp", "corporation", "plc", "pcl", "public", "thailand", "the", "and", "of",
]
GLUED_FRONT = ["ห้างหุ้นส่วนสามัญนิติบุคคล", "ห้างหุ้นส่วนจำกัด", "ห้างหุ้นส่วนสามัญ", "บริษัท", "หจก", "บจก", "บมจ"]
GLUED_BACK = ["จำกัด", "มหาชน"]
SPLIT_RE = re.compile(SPLIT)
STOP_SET = set(STOP)


def clean(v):
    v = " ".join(str(v or "").split())
    return "" if v in ("-", "--", ".", "0") else v


def encoding_of(path):
    raw = open(path, "rb").read(400_000)
    try:
        codecs.getincrementaldecoder("utf-8")().decode(raw)
        return "utf-8-sig"
    except UnicodeDecodeError:
        return "cp874"


def rows_of(path):
    with open(path, encoding=encoding_of(path), errors="replace", newline="") as f:
        reader = csv.reader(line.replace("\0", "") for line in f)
        header = next(reader, None)
        if not header or "เลขผู้เสียภาษี" not in header[0]:
            raise SystemExit(f"{path}: not the Revenue Department's file (header {header!r})")
        for row in reader:
            yield row


def address_line(building, room, floor, village, house, moo, soi, yaek, road):
    out = []
    if house:
        out.append(house)
    if moo:
        out.append(f"หมู่ {moo}")
    if building:
        out.append(building if building.startswith("อาคาร") else f"อาคาร{building}")
    if room:
        out.append(f"ห้อง {room}")
    if floor:
        out.append(f"ชั้น {floor}")
    if village:
        out.append(village if village.startswith("หมู่บ้าน") else f"หมู่บ้าน{village}")
    if soi:
        out.append(soi if soi.startswith("ซอย") else f"ซอย{soi}")
    if yaek:
        out.append(yaek if yaek.startswith("แยก") else f"แยก{yaek}")
    if road:
        out.append(road if road.startswith("ถนน") else f"ถนน{road}")
    return " ".join(out)


def words_of(name):
    """The words of a name the index is keyed by (lower case, legal words left out)."""
    out = []
    for w in SPLIT_RE.split(unicodedata.normalize("NFC", name).lower()):
        changed = True
        while changed and w:
            changed = False
            for g in GLUED_FRONT:
                if w.startswith(g) and len(w) > len(g):
                    w, changed = w[len(g):], True
            for g in GLUED_BACK:
                if w.endswith(g) and len(w) > len(g):
                    w, changed = w[: -len(g)], True
        if len(w) >= MIN_KEY and w not in STOP_SET and w not in out:
            out.append(w)
    return out


def dump(obj):
    return json.dumps(obj, ensure_ascii=False, separators=(",", ":"))


def write(path, obj):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    data = obj if isinstance(obj, str) else dump(obj)
    with open(path, "w", encoding="utf-8") as f:
        f.write(data)
    return len(data.encode("utf-8"))


def hex_key(key):
    b = key.encode("utf-16-be")
    return "".join(f"{b[i]:02x}{b[i + 1]:02x}" for i in range(0, len(b), 2))


def read(paths):
    """tin → {"name", "rows": {branch_no: branch}} of the registrants kept, and the counts of what was left out."""
    kept = {}
    left = collections.Counter()
    sources = []
    for path in paths:
        n = 0
        for row in rows_of(path):
            n += 1
            if len(row) < COLUMNS:
                left["short row"] += 1
                continue
            tin = row[0].strip()
            name = clean(row[2])
            if not re.fullmatch(r"\d{13}", tin):
                left["not a 13-digit tax ID"] += 1
                continue
            if tin[0] != "0":
                left["citizen ID (natural person)"] += 1
                continue
            if tin.startswith("0991") or TITLE_START.match(name) or PERSON_KIND.match(name):
                left["person / couple / estate / non-juristic partnership"] += 1
                continue
            name = AGENT_TAIL.sub("", name).strip()
            if not name:
                left["no name"] += 1
                continue
            try:
                branch = int(row[1].strip() or 0)
            except ValueError:
                left["branch not a number"] += 1
                continue
            est = AGENT_TAIL.sub("", clean(row[3])).strip()
            if TITLE_START.match(est):
                est = ""
            line = address_line(*(clean(v) for v in row[4:13]))
            rec = [branch, "" if est == name else est, line, clean(row[13]), clean(row[14]), clean(row[15]), clean(row[16]), row[17].strip()]
            ent = kept.setdefault(tin, {"name": name, "rows": {}})
            if branch == 0:
                ent["name"] = name  # the head office's spelling of the name
            ent["rows"][branch] = rec
        sources.append({"file": os.path.basename(path), "rows": n, "modified": time.strftime("%Y-%m-%d", time.gmtime(os.path.getmtime(path)))})
    return kept, left, sources


def shard(items, key_of, size_of, depth, max_depth):
    """Split (key_text, payload) items by the first `depth` characters of key_text until each shard is small enough.
    Yields (key, exact, [payload…]); exact = the items whose key_text is exactly the key (they could not go deeper)."""
    groups = collections.defaultdict(list)
    for it in items:
        groups[key_of(it)[:depth]].append(it)
    for key, group in sorted(groups.items()):
        if depth < max_depth and sum(size_of(it) for it in group) > MAX_BYTES:
            short = [it for it in group if len(key_of(it)) <= depth]
            longer = [it for it in group if len(key_of(it)) > depth]
            if longer and (short or len({key_of(it)[: depth + 1] for it in longer}) > 1 or depth + 1 < max_depth):
                if short:
                    yield key, True, short
                yield from shard(longer, key_of, size_of, depth + 1, max_depth)
                continue
        yield key, False, group


def build(paths, out):
    started = time.time()
    kept, left, sources = read(paths)
    if os.path.isdir(out):
        shutil.rmtree(out)
    os.makedirs(out)
    total_bytes = 0
    rows_total = sum(len(e["rows"]) for e in kept.values())

    # ---- by tax ID
    def entity(tin):
        e = kept[tin]
        branches = [e["rows"][b] for b in sorted(e["rows"])]
        return e["name"], branches

    t_items = []
    big = 0
    for tin in kept:
        name, branches = entity(tin)
        if len(branches) > INLINE:
            total_bytes += write(os.path.join(out, "b", f"{tin}.json"), [name, len(branches), branches])
            big += 1
        payload = dump([name, len(branches), branches[:INLINE]])
        t_items.append((tin, payload))
    t_keys = []
    for key, _exact, group in shard(t_items, lambda it: it[0], lambda it: len(it[1].encode("utf-8")) + 18, 3, 12):
        body = "{" + ",".join(f'"{tin}":{payload}' for tin, payload in sorted(group)) + "}"
        total_bytes += write(os.path.join(out, "t", f"{key}.json"), body)
        t_keys.append(key)
    del t_items

    # ---- by name
    # a word that very many registrants have ("เซอร์วิส", "เอ็นจิเนียริ่ง" …) finds nothing by itself: it is not a key —
    # except for a registrant whose name has no other word. meta.common tells a search which words these are
    words = {tin: words_of(e["name"]) for tin, e in kept.items()}
    df = collections.Counter(w for ws in words.values() for w in ws)
    common = {w for w, c in df.items() if c > COMMON}
    n_items = []
    for tin, e in kept.items():
        rows = e["rows"]
        head = rows.get(0) or rows[min(rows)]
        payload = dump([e["name"], tin, head[5], len(rows)])
        ws = words[tin]
        for w in [w for w in ws if w not in common] or ws:
            n_items.append((w, payload))
    del words
    n_keys = []
    for key, exact, group in shard(n_items, lambda it: it[0], lambda it: len(it[1].encode("utf-8")) + 1, MIN_KEY, MAX_KEY):
        seen = sorted({payload for _w, payload in group})
        name = key + ("$" if exact else "")
        total_bytes += write(os.path.join(out, "n", f"{hex_key(key)}{'_' if exact else ''}.json"), "[" + ",".join(seen) + "]")
        n_keys.append(name)
    words_total = len(n_items)
    del n_items

    meta = {
        "v": 1,
        "built": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
        "source": {"name": "กรมสรรพากร — รายชื่อผู้ประกอบการจดทะเบียนภาษีมูลค่าเพิ่ม", "url": "https://data.rd.go.th/dataset/vat_taxpayeraddress_10_01", "files": sources},
        "registrants": len(kept),
        "branches": rows_total,
        "left_out": dict(left),
        "inline": INLINE,
        "min_key": MIN_KEY,
        "split": SPLIT,
        "stop": STOP,
        "glued_front": GLUED_FRONT,
        "glued_back": GLUED_BACK,
        "common": sorted(common),
        "t": t_keys,
        "n": n_keys,
    }
    total_bytes += write(os.path.join(out, "meta.json"), meta)
    write(os.path.join(out, ".nojekyll"), "")
    write(
        os.path.join(out, "index.html"),
        "<!doctype html><meta charset=utf-8><title>Thailand VAT registrants — search index</title>"
        "<body style='font:16px/1.6 system-ui;max-width:720px;margin:40px auto;padding:0 16px'>"
        "<h1>Thailand VAT registrants — search index</h1>"
        f"<p>Juristic persons registered for VAT ({len(kept):,} registrants, {rows_total:,} establishments), re-arranged for "
        "search from the Revenue Department's open data "
        "<a href='https://data.rd.go.th/dataset/vat_taxpayeraddress_10_01'>รายชื่อผู้ประกอบการจดทะเบียนภาษีมูลค่าเพิ่ม</a> "
        f"(Open Data Common). Built {meta['built']}. Natural persons are not included. See <a href='meta.json'>meta.json</a>.</p>",
    )
    stats = {
        "registrants": len(kept),
        "branches": rows_total,
        "left_out": dict(left),
        "t_shards": len(t_keys),
        "n_shards": len(n_keys),
        "b_files": big,
        "name_words": words_total,
        "megabytes": round(total_bytes / 1e6, 1),
        "seconds": round(time.time() - started, 1),
    }
    return kept, meta, stats


def check(kept, meta, stats, out):
    """Stop a publish that would replace a good index with a broken one."""
    problems = []
    if stats["registrants"] < 600_000:
        problems.append(f"only {stats['registrants']} registrants")
    if stats["branches"] < 800_000:
        problems.append(f"only {stats['branches']} establishments")
    if any(tin[0] != "0" for tin in kept):
        problems.append("a tax ID that is not a juristic person's")
    sample = "0107542000011"  # a listed company with thousands of branches
    if sample not in kept or len(kept[sample]["rows"]) < 1000:
        problems.append(f"{sample} missing or without its branches")
    elif not os.path.exists(os.path.join(out, "b", f"{sample}.json")):
        problems.append("no b/ file of the sample")
    if stats["megabytes"] > 900:
        problems.append(f"{stats['megabytes']} MB — over what the hosting takes")
    largest = max((os.path.getsize(os.path.join(root, f)), os.path.join(root, f)) for root, _d, files in os.walk(out) for f in files)
    if largest[0] > 50_000_000:
        problems.append(f"{largest[1]} is {largest[0]} bytes")
    return problems


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("csv", nargs="+")
    ap.add_argument("--out", default="site")
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    kept, meta, stats = build(a.csv, a.out)
    print(json.dumps(stats, ensure_ascii=False, indent=1))
    if a.check:
        problems = check(kept, meta, stats, a.out)
        if problems:
            raise SystemExit("NOT PUBLISHED: " + "; ".join(problems))
        print("checks passed")


if __name__ == "__main__":
    main()
