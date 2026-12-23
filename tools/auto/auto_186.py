#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
auto_186.py — อัปเดต data.js ของ รทป.186 จากใบรายงานประจำวันใน Google Drive (รันโดย GitHub Actions)

ใบรายงานวันที่ D = แผนงานวันที่ D + ผลงานยืนยันของวันก่อนหน้า
ทำเองได้ : ยืนยันผลงาน (แทนแถวแผน), เพิ่มแผนวันล่าสุด, ยอดดันท่อสะสม, segmentStatus, curated ของบ่อที่มีอยู่แล้ว
ไม่แตะ   : wellStatus, scurve, network, wells
หยุดและเปิด Issue : อ่าน PDF ไม่ได้, วันที่ข้าม/ซ้ำ, ยอดสะสมไม่ต่อเนื่อง, ท่อขนาดใหม่มีผลงาน,
                    งานที่จัดหมวดไม่ได้, ดันท่อเกินความยาวช่วง
"""
import argparse, datetime, json, os, re, subprocess, sys, tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from auto_common import (NeedsHuman, open_drive, page1_words, rows, join, find_word, num,
                         open_issue, step_summary, set_output, ISSUE_FOOTER)

ROOT = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
CFG = json.load(open(os.path.join(os.path.dirname(__file__), "config_186.json"), encoding="utf-8"))
TH_MON = ["", "ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]
TH_FULL = ["", "มกราคม", "กุมภาพันธ์", "มีนาคม", "เมษายน", "พฤษภาคม", "มิถุนายน", "กรกฎาคม", "สิงหาคม",
           "กันยายน", "ตุลาคม", "พฤศจิกายน", "ธันวาคม"]
RCP = "1000 (RCP.)ST."


# ---------------------------------------------------------------- data.js
def load(path):
    s = open(path, encoding="utf-8").read()
    i = s.index("const DATA = {")
    j = s.rfind("};")
    return json.loads(s[i + len("const DATA = "):j + 1])


def dump(d, gen, note):
    n = len(d["daily"])
    hdr = ("/* ============================================================\n"
           "   รทป.186 — data.js\n"
           f"   Generated : {gen}\n"
           f"   Records   : {n}  (last entry: {d['meta']['lastDataDate']})\n"
           f"   Confirmed : {d['meta']['lastConfirmed']}\n"
           f"   reportUrl : {sum(1 for r in d['daily'] if r.get('reportUrl'))}/{n}\n"
           f"   wellStatus overrides: {len(d.get('wellStatus', {}))}\n"
           f"   Note      : {note}\n"
           "   ============================================================ */\n")
    body = "const DATA = " + json.dumps(d, ensure_ascii=False) + ";\n"
    tail = (f'console.log("[รทป.186] data.js build: {gen} '
            f'| records: {n} | lastDataDate: {d["meta"]["lastDataDate"]}");\n')
    return hdr + body + tail


def iso(t):
    return f"{t[0]}-{t[1]:02d}-{t[2]:02d}"


def from_full(s):
    m = re.match(r"(\d{1,2}) (\S+) (\d{4})", s)
    return (int(m.group(3)), TH_FULL.index(m.group(2)), int(m.group(1)))


def add_days(t, n):
    g = datetime.date(t[0] - 543, t[1], t[2]) + datetime.timedelta(days=n)
    return (g.year + 543, g.month, g.day)


def f(x):
    return f"{x:.2f}".rstrip("0").rstrip(".")


# ------------------------------------------------------------ parse report
WELL_RX = re.compile(r"MH\.?\s*(\d+(?:/\d+)?)(?:\s*-\s*(?:MH\.?\s*)?(\d+(?:/\d+)?))?")


def norm_wells(text):
    text = WELL_RX.sub(lambda m: f"MH.{m.group(1)}" + (f"-MH.{m.group(2)}" if m.group(2) else ""), text)
    wells = []
    for m in WELL_RX.finditer(text):
        for g in (m.group(1), m.group(2)):
            if g and "MH." + g not in wells:
                wells.append("MH." + g)
    return text, wells


def parse_dmy(s):
    m = re.search(r"(\d{1,2})\s*/\s*(\d{1,2})\s*/\s*(\d{4})", s)
    return (int(m.group(3)), int(m.group(2)), int(m.group(1))) if m else None


def parse_report(pdf, name):
    W = page1_words(pdf)
    res = find_word(W, r"^ผลงานวันที่")
    end = find_word(W, r"^\(รายละเอียด")
    km = find_word(W, r"^\(กม\.")
    if not res or not end or not km:
        raise NeedsHuman("อ่านแบบฟอร์มไม่ได้", f"`{name}` ไม่พบหัวตาราง 'ผลงานวันที่' / '(รายละเอียด' / '(กม.'")
    res_date = parse_dmy(join([w for w in W if abs(w.y0 - res.y0) < 4 and w.x0 < 215]))
    plan_date = None
    for w in sorted(W, key=lambda w: w.y0):
        if w.y0 < km.y0 - 10 and parse_dmy(w.t):
            plan_date = parse_dmy(w.t)
    if not res_date or not plan_date:
        raise NeedsHuman("อ่านวันที่ไม่ได้", f"`{name}` วันที่แผน {plan_date} วันที่ผลงาน {res_date}")

    def items(ws, x_text, cols):
        out = []
        for y, r in rows(ws):
            no = [w for w in r if w.x1 < 72 and re.match(r"^\d+\.?$", w.t)]
            txt = join([w for w in r if 70 <= w.x0 and w.x1 <= x_text])
            extra = {k: join([w for w in r if lo <= w.x0 < hi]) for k, (lo, hi) in cols.items()}
            if not txt and not any(extra.values()):
                continue
            if no or not out:
                out.append({"text": txt, **extra})
            else:
                out[-1]["text"] = (out[-1]["text"] + " " + txt).strip()
                for k, v in extra.items():
                    if v:
                        out[-1][k] = (out[-1].get(k, "") + " " + v).strip()
        return out

    plan_ws = [w for w in W if km.y0 + 8 < w.y0 < res.y0 - 4]
    plan = items(plan_ws, 312, {"loc": (352, 425)})
    hdr_lab = [w for w in W if w.t.startswith("ลักษณะงาน") and res.y0 < w.y0 < res.y0 + 60]
    y0 = hdr_lab[0].y1 - 3 if hdr_lab else res.y0 + 45
    body = [w for w in W if y0 <= w.y0 < end.y0 - 1]
    result = items([w for w in body if w.x0 < 405], 216, {"qty": (216, 262), "pcs": (262, 300)})

    table = {}
    for y, r in rows([w for w in body if w.x0 >= 405]):
        label = join([w for w in r if w.x1 <= 498])
        key = next((k for k in CFG["table_rows"] if re.sub(r"\s", "", k) == re.sub(r"\s", "", label)), None)
        if key is None:
            continue
        t = [num(w.t) for w in r if 495 <= w.x0 < 530 and num(w.t) is not None]
        c = [num(w.t) for w in r if w.x0 >= 530 and not w.t.startswith("/") and num(w.t) is not None]
        table[key] = (t[0] if t else 0.0, c[0] if c else None)
    if RCP not in table:
        raise NeedsHuman("อ่านตารางผลงานสะสมไม่ได้", f"`{name}` ไม่พบแถว {RCP}")
    return {"plan_date": plan_date, "res_date": res_date, "plan": plan, "result": result, "table": table}


def stage_for(text):
    for rx, st in CFG["stages"]:
        if re.search(rx, text, re.I):
            return st
    return None


# -------------------------------------------------------------------- main
def run(args):
    path = os.path.join(ROOT, "data.js")
    d = load(path)
    meta = d["meta"]
    last_conf = from_full(meta["lastConfirmed"])
    auto = meta.setdefault("autoState", {"cum": {}})
    cum = auto.setdefault("cum", {})

    drive = open_drive(args.local_dir)
    if drive is None:
        step_summary("ยังไม่ได้ตั้ง secret `GDRIVE_SA_KEY` จึงยังไม่ทำอะไร (ดู tools/auto/README.md)")
        return 0
    files = []
    listing = drive.list_folder(CFG["drive_folder_id"])
    seen = 0
    for fi in listing:
        m = re.match(CFG["file_pattern"], fi["name"], re.I)
        if m:
            seen += 1
            dd, mm, yy = (int(x) for x in m.groups())
            t = (yy, mm, dd)
            if t > add_days(last_conf, 1):
                files.append((t, fi))
    files.sort(key=lambda x: x[0])
    print(f"Drive: เห็นไฟล์ในโฟลเดอร์ {len(listing)} ไฟล์ เป็นใบรายงาน {seen} ไฟล์ ใหม่ {len(files)} ไฟล์")
    if seen == 0:
        raise NeedsHuman("มองไม่เห็นใบรายงานใน Drive", "โฟลเดอร์ 01_Reports_Inbox ว่าง หรือยังไม่ได้แชร์ให้บัญชีบริการ (สิทธิ์ผู้มีสิทธิ์อ่าน) หรือชื่อไฟล์เปลี่ยนรูปแบบ")
    if not files:
        step_summary(f"รทป.186: ไม่มีรายงานใหม่หลังวันที่ยืนยันล่าสุด {meta['lastConfirmed']} — ไม่ push")
        return 0
    ds = [t for t, _ in files]
    if len(set(ds)) != len(ds):
        raise NeedsHuman("มีรายงานวันเดียวกันมากกว่า 1 ไฟล์", ", ".join(iso(t) for t in ds if ds.count(t) > 1))

    daily = {r["iso"]: r for r in d["daily"]}
    seg_by_pair = {frozenset((s["from"], s["to"])): k for k, s in d.get("segmentStatus", {}).items()}
    expect = add_days(last_conf, 1)
    notes, confirmed, plan_rec = [], [], None
    with tempfile.TemporaryDirectory() as td:
        for t, fi in files:
            rep = parse_report(drive.download(fi["id"], os.path.join(td, "r.pdf")), fi["name"])
            name = fi["name"]
            if rep["plan_date"] != t:
                # ผู้รับจ้างลืมแก้วันที่แผนบนหัวใบ แต่วันที่ผลงานถูกลำดับ (= วันตามชื่อไฟล์ − 1) → ยึดวันตามชื่อไฟล์
                if rep["res_date"] == add_days(t, -1) == expect:
                    notes.append(f"`{name}`: หัวใบเขียนวันที่แผน {iso(rep['plan_date'])} แต่ผลงานเป็นวันที่ {iso(rep['res_date'])} "
                                 "ตรงลำดับ จึงยึดวันตามชื่อไฟล์")
                    rep["plan_date"] = t
                else:
                    raise NeedsHuman("วันที่ในไฟล์ไม่ตรงกับชื่อไฟล์", f"`{name}` แต่วันที่แผนในใบคือ {iso(rep['plan_date'])}")
            R = rep["res_date"]
            if R != expect:
                raise NeedsHuman("วันที่ผลงานไม่ต่อเนื่อง",
                                 f"`{name}` รายงานผลงานวันที่ {iso(R)} แต่วันถัดจากที่ยืนยันล่าสุดคือ {iso(expect)} "
                                 "(อาจมีใบรายงานหายไป หรือมีวันหยุดที่ไม่มีใบ)")
            # --- ตารางผลงานสะสม
            moving = {k: v for k, v in rep["table"].items() if v[0] and k != RCP}
            if moving:
                raise NeedsHuman("มีผลงานท่อขนาดอื่น", f"`{name}`: " + ", ".join(f"{k} วันนี้ {f(v[0])}" for k, v in moving.items())
                                 + " — สคริปต์รู้จักแค่ดันท่อ 1000 (RCP.)")
            today, c = rep["table"][RCP]
            if c is None:
                raise NeedsHuman("อ่านยอดสะสมไม่ได้", f"`{name}` แถว {RCP} ไม่มียอดถึงวันนี้")
            prev = cum.get(RCP)
            fix = CFG.get("cum_accept", {}).get(name)
            if prev is not None and abs(prev + today - c) > 0.011 and fix:
                notes.append(f"`{name}`: ยอดเดิม {f(prev)} + วันนี้ {f(today)} ไม่เท่ายอดในใบ {f(c)} — ใช้ยอดในใบ ({fix})")
            elif prev is not None and abs(prev + today - c) > 0.011:
                raise NeedsHuman("ยอดดันท่อสะสมไม่ต่อเนื่อง",
                                 f"`{name}`: ยอดเดิม {f(prev)} + วันนี้ {f(today)} = {f(prev + today)} แต่ใบเขียน {f(c)}")
            # --- ผลงาน
            lines, wells, jack_done = [], [], False
            texts = [it for it in rep["result"] if it["text"]]
            holiday = bool(texts) and all(re.search(r"วันหยุด|หยุดงาน|หยุดทำงาน", it["text"]) for it in texts)
            if not texts:
                raise NeedsHuman("ไม่มีรายการผลงาน", f"`{name}` ไม่มีรายการในตารางผลงานวันที่ {iso(R)}")
            cur_items = []
            for it in texts:
                txt, ws = norm_wells(re.sub(r"^\d+\.\s*", "", it["text"]))
                if not holiday and not ws:
                    old = daily.get(iso(R))
                    if old and len(texts) == 1 and old.get("wells"):
                        ws = list(old["wells"])
                        txt = f"{txt} {'-'.join(ws) if len(ws) == 2 else ' '.join(ws)}"
                    else:
                        raise NeedsHuman("ไม่รู้ว่างานอยู่บ่อไหน", f"`{name}`: `{it['text']}` ไม่ระบุ MH")
                bad = [w for w in ws if w not in d["wells"]]
                if bad:
                    raise NeedsHuman("ชื่อบ่อไม่อยู่ในรายการ", f"`{name}`: `{it['text']}` → {bad}")
                q, p = num(it.get("qty", "") or "x"), num(it.get("pcs", "") or "x")
                if q is not None:
                    txt += f" ({f(q)} ม." + (f" {f(p)} ท่อน" if p is not None else "") + ")"
                is_jack = re.search(CFG["jack_rx"], txt) and not re.search(CFG["jack_exclude_rx"], txt)
                if is_jack:
                    if jack_done:
                        raise NeedsHuman("ดันท่อมากกว่า 1 ช่วงในวันเดียว", f"`{name}` ต้องแบ่งผลงานเอง")
                    jack_done = True
                    txt += f" ผลงานวันนี้ {f(today)} ม."
                    seg_key = seg_by_pair.get(frozenset(ws[:2])) if len(ws) >= 2 else None
                    if today:
                        pcs = today / CFG["piece_m"]
                        if abs(pcs - round(pcs)) > 1e-6:
                            raise NeedsHuman("ผลงานดันท่อไม่เป็นท่อนเต็ม", f"`{name}` วันนี้ {f(today)} ม. ไม่หารด้วย {CFG['piece_m']}")
                        if not seg_key:
                            raise NeedsHuman("ไม่พบช่วงดันท่อใน segmentStatus", f"`{name}`: {'-'.join(ws)} ยังไม่มีในแผนผังช่วงดันท่อ")
                        s = d["segmentStatus"][seg_key]
                        s["done"] = round(s["done"] + round(pcs) * CFG["piece_done_m"], 2)
                        if s["done"] > s["total"] + 0.01:
                            raise NeedsHuman("ดันท่อเกินความยาวช่วง", f"{seg_key}: {f(s['done'])} > {f(s['total'])}")
                        s["asOf"] = iso(R)
                        s["asOfLabel"] = f"{R[2]} {TH_MON[R[1]]} {R[0]}"
                elif today and not holiday:
                    pass
                cur_items.append((txt, ws))
                for w in ws:
                    if w not in wells:
                        wells.append(w)
            if today and not jack_done:
                raise NeedsHuman("มีผลงานดันท่อแต่ไม่มีรายการดันท่อ", f"`{name}` ตาราง {RCP} วันนี้ {f(today)} ม.")
            cum[RCP] = c
            url = CFG["report_url"].format(id=fi["id"])
            if holiday:
                rec_text, wells = "วันหยุด", []
            else:
                rec_text = "\n".join(f"{i + 1}. {txt}" for i, (txt, _) in enumerate(cur_items))
            confirmed.append((R, rec_text, wells, holiday, url, cur_items))
            # --- แผนของวันที่ในใบ (ใช้เฉพาะใบสุดท้าย)
            p_items = []
            for it in rep["plan"]:
                txt, ws = norm_wells(re.sub(r"^\d+\.\s*", "", it["text"]))
                if not ws and it.get("loc"):
                    _, ws = norm_wells(it["loc"])
                    if ws:
                        txt += " " + "-".join(ws)
                if txt:
                    p_items.append((txt, [w for w in ws if w in d["wells"]]))
            plan_rec = (rep["plan_date"], p_items, url)
            notes.append(f"{R[2]} {TH_MON[R[1]]}: " + rec_text.replace("\n", " · ")
                         + (f" (สะสม {f(c)} ม.)" if today else ""))
            expect = add_days(R, 1)

    # --------------------------------------------------- เขียนลง DATA
    def mk(t, text, wells, holiday, unconf, url):
        return {"date": f"{t[2]} {TH_MON[t[1]]} {t[0]}", "iso": iso(t), "day": t[2], "dayEnd": t[2], "month": t[1],
                "year": t[0], "text": text, "wells": wells, "holiday": holiday, "unconfirmed": unconf, "reportUrl": url}

    def dmy(t):
        return f"{t[2]}/{t[1]}/{t[0]}"

    curated = d["curated"]
    unknown = []
    for R, text, wells, holiday, url, items in confirmed:
        daily[iso(R)] = mk(R, text, wells, holiday, False, url)
        for k in curated:
            curated[k] = [e for e in curated[k] if e["date"] != f"{dmy(R)} (แผน ยังไม่ยืนยัน)"]
        for txt, ws in items:
            for w in ws:
                if w in curated:
                    st = stage_for(txt)
                    if st is None:
                        unknown.append(f"{dmy(R)} {w}: `{txt}`")
                    curated[w].insert(0, {"date": dmy(R), "text": txt, "stage": st})
    P, p_items, purl = plan_rec
    if p_items and iso(P) not in daily or (iso(P) in daily and daily[iso(P)].get("unconfirmed")):
        pw = []
        for _, ws in p_items:
            pw += [w for w in ws if w not in pw]
        daily[iso(P)] = mk(P, "\n".join(f"{i + 1}. {t}" for i, (t, _) in enumerate(p_items)), pw, False, True, purl)
        for txt, ws in p_items:
            for w in ws:
                if w in curated:
                    st = stage_for(txt)
                    if st is None:
                        unknown.append(f"{dmy(P)} {w} (แผน): `{txt}`")
                    curated[w].insert(0, {"date": f"{dmy(P)} (แผน ยังไม่ยืนยัน)", "text": txt, "stage": st})
    if unknown:
        raise NeedsHuman("จัดหมวดงานของบ่อไม่ได้",
                         "รายการเหล่านี้ไม่ตรงกับหมวดงานที่สคริปต์รู้จัก (ใช้ใน Timeline ของบ่อ):\n\n" +
                         "\n".join("- " + u for u in unknown) + "\n\nเพิ่มกฎใน `tools/auto/config_186.json` หรือให้ Claude อัปเดตรอบนี้")
    left = [r for k, r in daily.items() if r.get("unconfirmed") and k < iso(P)]
    if left:
        raise NeedsHuman("ยังมีแผนที่ไม่ได้ยืนยันค้างอยู่", ", ".join(r["date"] for r in left))
    d["daily"] = [daily[k] for k in sorted(daily, key=lambda s: tuple(int(x) for x in s.split("-")))]

    for k, fin in CFG.get("segment_final", {}).items():
        s = d.get("segmentStatus", {}).get(k)
        if s and confirmed and iso(confirmed[-1][0]) >= fin["asOf"]:
            s["done"] = s["total"] = fin["length"]
            y, mo, dd = (int(x) for x in fin["asOf"].split("-"))
            s["asOf"], s["asOfLabel"] = fin["asOf"], f"{dd} {TH_MON[mo]} {y}"

    lastC = confirmed[-1][0]
    lastD = from_iso(d["daily"][-1]["iso"])
    meta["lastConfirmed"] = f"{lastC[2]} {TH_FULL[lastC[1]]} {lastC[0]}"
    meta["lastDataDate"] = f"{lastD[2]} {TH_FULL[lastD[1]]} {lastD[0]}"
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    old_rev = int(re.search(r"rev(\d+)", meta.get("buildInfo", {}).get("generatedAt", "rev0")).group(1))
    gen = f"{now.year + 543}-{now.month:02d}-{now.day:02d} rev{old_rev + 1}"
    span = f"{confirmed[0][0][2]}–{lastC[2]} {TH_MON[lastC[1]]}" if len(confirmed) > 1 else f"{lastC[2]} {TH_MON[lastC[1]]}"
    note = (f"auto (GitHub Actions): confirm {span}; ดันท่อสะสม {f(cum[RCP])} ม.; "
            f"แผน {P[2]} {TH_MON[P[1]]} (unconfirmed)")
    n = len(d["daily"])
    meta["buildInfo"] = {"generatedAt": gen, "recordCount": n, "lastDataDate": meta["lastDataDate"],
                         "lastConfirmed": meta["lastConfirmed"],
                         "reportUrlCoverage": f"{sum(1 for r in d['daily'] if r.get('reportUrl'))}/{n}",
                         "wellStatusOverrides": len(d.get("wellStatus", {})), "note": note}
    out_js = dump(d, gen, note)
    check_js(out_js)
    open(args.out or path, "w", encoding="utf-8").write(out_js)
    msg = f"data.js: รทป.186 ถึง {P[2]} {TH_MON[P[1]]} {P[0]} ({gen.split()[1]}, auto) — ยืนยัน {span}, ดันท่อสะสม {f(cum[RCP])} ม."
    set_output("commit_message", msg)
    step_summary("### รทป.186 อัปเดตแล้ว\n" + msg + "\n\n" + "\n".join("- " + x for x in notes))
    return 0


def from_iso(s):
    return tuple(int(x) for x in s.split("-"))


def check_js(js):
    with tempfile.TemporaryDirectory() as td:
        p = os.path.join(td, "v.js")
        open(p, "w", encoding="utf-8").write(js.replace("const DATA =", "global.DATA =", 1))
        r = subprocess.run(["node", "-e", "require(%s);if(!DATA.daily.length||!DATA.meta.lastConfirmed)throw 'bad';"
                            "console.log('OK',DATA.daily.length)" % json.dumps(p)], capture_output=True, text=True)
    if r.returncode != 0:
        raise NeedsHuman("data.js ที่สร้างใหม่โหลดไม่ผ่าน", "```\n" + (r.stderr or r.stdout)[-1500:] + "\n```")
    print("check_js:", r.stdout.strip())


def monthly_check(d):
    now = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(hours=7)
    if now.day < 3:
        return
    asof = d["meta"].get("actualAsOf")
    pm = now.replace(day=1) - datetime.timedelta(days=1)
    want = f"{pm.year + 543}-{pm.month:02d}"
    if asof and asof[:7] < want:
        open_issue(f"[รทป.186] รายงานประจำเดือน {TH_MON[pm.month]} {pm.year + 543} ยังไม่ได้ใส่",
                   f"% ผลงานรายเดือน (scurve) ยังเป็นถึง {asof} เมื่อได้รายงานประจำเดือนแล้วส่งให้ Claude อัปเดต\n\n"
                   "Issue นี้เป็นแค่การแจ้งเตือน สคริปต์ยังอัปเดตรายงานประจำวันต่อตามปกติ")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--local-dir")
    ap.add_argument("--out")
    args = ap.parse_args()
    try:
        rc = run(args)
        if not args.local_dir:
            monthly_check(load(os.path.join(ROOT, "data.js")))
        return rc
    except NeedsHuman as e:
        set_output("blocked", "1")
        url = open_issue("[รทป.186] " + e.title, e.body + ISSUE_FOOTER)
        step_summary(f"### รทป.186 หยุดรอคนดู\n{e.title}\n\n{e.body}\n\nIssue: {url}")
        return 2


if __name__ == "__main__":
    sys.exit(main())
