# -*- coding: utf-8 -*-
"""
auto_common.py — ส่วนกลางของสคริปต์อัปเดต dashboard อัตโนมัติ (GitHub Actions)

- ดึงรายชื่อและดาวน์โหลด PDF จาก Google Drive ด้วยบัญชีบริการ (secret GDRIVE_SA_KEY)
- อ่าน PDF หน้าแรกเป็นคำพร้อมพิกัด (pdftotext -bbox-layout จาก poppler-utils)
- เปิด Issue บน GitHub เมื่อเจอเรื่องที่สคริปต์ตัดสินเองไม่ได้ (ไม่ push อะไรเลยในรอบนั้น)

ใช้ร่วมกันทั้ง repo rtp186-dashboard และ PID-903-R1--Dashboard (ไฟล์เดียวกันทั้งสองที่)
"""
import html, json, os, re, subprocess, sys, tempfile, urllib.parse, urllib.request

ISSUE_LABEL = "needs-claude"


class NeedsHuman(Exception):
    """เรื่องที่สคริปต์ตัดสินเองไม่ได้ → รอบนี้ไม่ push และเปิด Issue"""

    def __init__(self, title, body):
        super().__init__(title)
        self.title, self.body = title, body


# ------------------------------------------------------------------ Drive
class Drive:
    API = "https://www.googleapis.com/drive/v3/files"

    def __init__(self, key_json):
        from google.oauth2 import service_account
        from google.auth.transport.requests import Request
        info = json.loads(key_json)
        cred = service_account.Credentials.from_service_account_info(
            info, scopes=["https://www.googleapis.com/auth/drive.readonly"])
        cred.refresh(Request())
        self.token = cred.token

    def _get(self, url):
        req = urllib.request.Request(url, headers={"Authorization": "Bearer " + self.token})
        with urllib.request.urlopen(req, timeout=60) as r:
            return r.read()

    def list_folder(self, folder_id):
        out, page = [], None
        while True:
            q = {"q": f"'{folder_id}' in parents and trashed=false",
                 "fields": "nextPageToken,files(id,name,mimeType,modifiedTime)",
                 "pageSize": "1000", "supportsAllDrives": "true",
                 "includeItemsFromAllDrives": "true"}
            if page:
                q["pageToken"] = page
            d = json.loads(self._get(self.API + "?" + urllib.parse.urlencode(q)))
            out += d.get("files", [])
            page = d.get("nextPageToken")
            if not page:
                return out

    def download(self, file_id, path):
        data = self._get(f"{self.API}/{file_id}?alt=media&supportsAllDrives=true")
        open(path, "wb").write(data)
        return path


class LocalDrive:
    """โหมดทดสอบ: อ่าน PDF จากโฟลเดอร์ในเครื่อง (ids.json = {ชื่อไฟล์: Drive id})"""

    def __init__(self, folder):
        self.folder = folder
        p = os.path.join(folder, "ids.json")
        self.ids = json.load(open(p, encoding="utf-8")) if os.path.exists(p) else {}

    def list_folder(self, _):
        return [{"id": self.ids.get(n, "LOCAL-" + n), "name": n}
                for n in sorted(os.listdir(self.folder)) if n.lower().endswith(".pdf")]

    def download(self, file_id, path):
        name = next(n for n, i in self.ids.items() if i == file_id) if not file_id.startswith("LOCAL-") else file_id[6:]
        import shutil
        shutil.copy(os.path.join(self.folder, name), path)
        return path


def open_drive(local_dir=None):
    if local_dir:
        return LocalDrive(local_dir)
    key = os.environ.get("GDRIVE_SA_KEY", "").strip()
    if not key:
        return None
    return Drive(key)


# ------------------------------------------------------------- PDF words
class Word:
    __slots__ = ("x0", "y0", "x1", "y1", "t")

    def __init__(self, x0, y0, x1, y1, t):
        self.x0, self.y0, self.x1, self.y1, self.t = x0, y0, x1, y1, t

    @property
    def xc(self):
        return (self.x0 + self.x1) / 2

    def __repr__(self):
        return f"{self.t}@({self.x0:.0f},{self.y0:.0f})"


def page1_words(pdf_path):
    """คืนรายการคำบนหน้า 1 พร้อมพิกัด (หน่วย pt, หน้า A4 กว้าง ~595)"""
    with tempfile.TemporaryDirectory() as td:
        out = os.path.join(td, "b.html")
        subprocess.run(["pdftotext", "-f", "1", "-l", "1", "-bbox", pdf_path, out],
                       check=True, capture_output=True)
        s = open(out, encoding="utf-8").read()
    ws = []
    for m in re.finditer(r'<word xMin="([\d.]+)" yMin="([\d.]+)" xMax="([\d.]+)" yMax="([\d.]+)">(.*?)</word>', s):
        t = html.unescape(m.group(5)).strip()
        if t:
            ws.append(Word(float(m.group(1)), float(m.group(2)), float(m.group(3)), float(m.group(4)), t))
    if len(ws) < 30:
        raise NeedsHuman("อ่านตัวหนังสือจาก PDF ไม่ได้",
                         f"ไฟล์ `{os.path.basename(pdf_path)}` ดึงข้อความได้แค่ {len(ws)} คำ "
                         "อาจเป็นภาพสแกน ต้องให้ Claude อ่านเอง")
    return ws


def rows(words, tol=4.0):
    """จัดคำเป็นแถวตามแกน y แล้วเรียงจากซ้ายไปขวา"""
    out = []
    for w in sorted(words, key=lambda w: (w.y0, w.x0)):
        if out and abs(out[-1][0] - w.y0) <= tol:
            out[-1][1].append(w)
        else:
            out.append([w.y0, [w]])
    return [(y, sorted(ws, key=lambda w: w.x0)) for y, ws in out]


def join(ws):
    s = " ".join(w.t for w in ws)
    s = re.sub(r"[\ue000-\uf8ff]", "", s)          # สัญลักษณ์จากฟอนต์ เช่น Ø
    s = re.sub(r"\s+", " ", s).strip()
    # pdftotext แยกสระ/วรรณยุกต์ไทยบางตัวออกเป็นคำ ให้ต่อกลับ
    s = re.sub(r" ([ัิ-ฺ็-๎])", r"\1", s)
    return s


def find_word(words, pattern):
    rx = re.compile(pattern)
    for w in sorted(words, key=lambda w: (w.y0, w.x0)):
        if rx.search(w.t):
            return w
    return None


def num(s):
    s = s.replace(",", "").strip()
    try:
        return float(s)
    except ValueError:
        return None


# ---------------------------------------------------------------- GitHub
def _gh(method, path, body=None):
    tok = os.environ.get("GITHUB_TOKEN")
    repo = os.environ.get("GITHUB_REPOSITORY")
    if not tok or not repo:
        return None
    req = urllib.request.Request(
        f"https://api.github.com/repos/{repo}{path}", method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Authorization": "Bearer " + tok, "Accept": "application/vnd.github+json",
                 "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return json.loads(r.read() or b"null")
    except urllib.error.HTTPError as e:
        if e.code == 422:      # label มีอยู่แล้ว ฯลฯ
            return None
        raise


def open_issue(title, body):
    """เปิด Issue ถ้ายังไม่มี Issue เปิดอยู่ชื่อเดียวกัน คืน URL หรือ None (โหมดทดสอบ)"""
    if not (os.environ.get("GITHUB_TOKEN") and os.environ.get("GITHUB_REPOSITORY")):
        print(f"[issue (ทดสอบ ไม่ได้เปิดจริง)] {title}\n{body}\n")
        return None
    _gh("POST", "/labels", {"name": ISSUE_LABEL, "color": "d93f0b",
                            "description": "สคริปต์อัตโนมัติหยุดรอให้ Claude/ผู้ใช้ดู"})
    for it in _gh("GET", f"/issues?state=open&labels={ISSUE_LABEL}&per_page=100") or []:
        if it.get("title") == title:
            print(f"[issue มีอยู่แล้ว] {it['html_url']}")
            return it["html_url"]
    r = _gh("POST", "/issues", {"title": title, "body": body, "labels": [ISSUE_LABEL]})
    print(f"[issue เปิดใหม่] {r['html_url']}")
    return r["html_url"]


def step_summary(text):
    print(text)
    p = os.environ.get("GITHUB_STEP_SUMMARY")
    if p:
        open(p, "a", encoding="utf-8").write(text + "\n")


def set_output(k, v):
    p = os.environ.get("GITHUB_OUTPUT")
    if p:
        open(p, "a", encoding="utf-8").write(f"{k}={v}\n")


ISSUE_FOOTER = ("\n\n---\nรอบนี้สคริปต์ไม่ได้ push อะไร และจะหยุดที่รายงานฉบับนี้ทุกรอบจนกว่าจะมีคนอัปเดต data.js ผ่านจุดนี้ไป "
                "ส่งลิงก์ Issue นี้ให้ Claude ใน Claude Duet ได้เลย เมื่อแก้แล้วปิด Issue ได้ "
                "(ขั้นตอนเต็มอยู่ใน `tools/auto/README.md`)")
