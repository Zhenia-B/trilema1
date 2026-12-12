#!/usr/bin/env python3
"""Trilema regiónu: Google tabuľky -> SQLite -> trilema.html (iba štandardný Python 3.9+).

python trilema.py             aktualizuje trilema.html každú minútu
python trilema.py --watch 0   spustí sa len raz
python trilema.py --demo      ukážka s vymyslenými dátami
"""
import argparse, csv, io, json, random, re, sqlite3, time, unicodedata, urllib.request
from datetime import date
from pathlib import Path

SOURCES = {
    "eco": ("Ekonomika", "1JJ-nMefw2NK2kT6dfSaaw8WrFPX-R4N6HMcHW7RY6Z8"),
    "env": ("Životné prostredie", "1vL0tD1Cx4cZl0bL_Sx_NqbhQE99DveimvmZx562UxE0"),
    "soc": ("Spoločnosť", "15sLjLwuWZz0UOR34BJdxbg3hWZcpC6NB3eTqOZbZTjc"),
}
SMALL_N = 3  # pod týmto počtom sa zobrazí upozornenie
DEMOGRAPHY = {"Vek": re.compile(r"vek$", re.I), "Postavenie": re.compile(r"postavenie", re.I),
              "Ako dlho žije v regióne": re.compile(r"ako dlho", re.I)}
PLACE = re.compile(r"v ktorej obci", re.I)
IGNORE = re.compile(r"отметка времени|timestamp|časová pečiatka|v ktorej obci|vek$|postavenie|ako dlho|"
                    r"uveďte|najväč|najviac|prioritou|navrhnúť|navštevujete|nasledujúcich|nižšie uvedených", re.I)
# body 0-5: "určite áno" = 5, "určite nie" = 0
RULES = [(r"neviem|nedokážem|nemám|nie som si ist|nechcem", None),
         (r"^(rozhodne|určite|úplne) áno", 5), (r"^(rozhodne|určite|vôbec) nie", 0),
         (r"^skôr áno", 4), (r"^skôr nie", 1),
         (r"^(čiastočne|ani |priemern|neutráln|niekedy|občas)", 2.5),
         (r"^(veľmi dobr|výborn|veľmi spokoj|veľmi vysok)", 5),
         (r"^(veľmi zl|veľmi slab|veľmi nespokoj|veľmi nízk)", 0),
         (r"^(skôr dobr|dobr|skôr spokoj|spokoj)", 4),
         (r"^(skôr zl|zl[áýé]|slab|skôr nespokoj|nespokoj)", 1),
         (r"^áno", 5), (r"^nie($|[ ,.])", 0)]

def suggest(answer):
    a = answer.lower().strip()
    if re.fullmatch("[1-5]", a):
        return (int(a) - 1) * 1.25
    return next((pts for rx, pts in RULES if re.search(rx, a)), None)

def place_key(name):
    """'Košice', 'kosice ' a 'KOŠICE' sú to isté miesto."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return " ".join(plain.casefold().split()).strip(" .,")

def download(sheet_id):
    url = f"https://docs.google.com/spreadsheets/d/{sheet_id}/export?format=csv"
    with urllib.request.urlopen(url, timeout=60) as r:
        text = r.read().decode("utf-8-sig")
    if text.lstrip().startswith("<"):
        raise SystemExit(f"Tabuľka {sheet_id} nie je prístupná. Zapnite zdieľanie 'Ktokoľvek s odkazom – čitateľ'.")
    return list(csv.reader(io.StringIO(text)))

def demo_rows(key):
    scale = ["Určite áno", "Skôr áno", "Čiastočne", "Skôr nie", "Určite nie"]
    weights = {"eco": [1, 2, 3, 4, 2], "env": [3, 4, 3, 1, 1], "soc": [2, 3, 4, 2, 1]}[key]
    place = key != "env"
    head = ["Отметка времени"] + (["V ktorej obci alebo meste bývate?"] if place else []) + ["Vek"]
    if place:
        head += ["Vaše hlavné postavenie", "Ako dlho žijete v regióne?"]
    head += ["Otázka A?", "Otázka B?", "Otázka C?"]
    rows = [head]
    for i in range(60):
        row = [str(i)] + ([random.choice(["Obec A", "Obec B", "Obec C"])] if place else [])
        row.append(random.choice(["do 18 rokov", "18 – 25 rokov", "26 – 40 rokov", "41 – 60 rokov", "nad 60 rokov"]))
        if place:
            row += [random.choice(["Zamestnanec", "Podnikateľ", "Študent", "Dôchodca"]),
                    random.choice(["Menej ako 3 roky", "3 – 10 rokov", "Celý život"])]
        rows.append(row + random.choices(scale, weights, k=3))
    return rows

def open_db(path):
    db = sqlite3.connect(path)
    db.executescript("""
    CREATE TABLE IF NOT EXISTS answers(source TEXT, resp INT, place TEXT, place_key TEXT, question TEXT, answer TEXT);
    CREATE TABLE IF NOT EXISTS people(source TEXT, resp INT, place TEXT, place_key TEXT);
    CREATE TABLE IF NOT EXISTS demography(source TEXT, resp INT, place_key TEXT, field TEXT, value TEXT);
    CREATE INDEX IF NOT EXISTS ix ON answers(source, question, answer);
    CREATE TABLE IF NOT EXISTS scores(source TEXT, question TEXT, answer TEXT, points REAL,
                                      PRIMARY KEY(source, question, answer));
    CREATE TABLE IF NOT EXISTS history(day TEXT, place TEXT, eco REAL, env REAL, soc REAL,
                                       n_eco INT, n_env INT, n_soc INT, PRIMARY KEY(day, place));
    """)
    return db

def load(db, key, rows):
    if not rows:
        return
    head = [" ".join(h.split()) for h in rows[0]]
    p = next((i for i, h in enumerate(head) if PLACE.search(h)), None)
    for table in ("answers", "people", "demography"):
        db.execute(f"DELETE FROM {table} WHERE source=?", (key,))
    for n, row in enumerate(rows[1:]):
        if not any(c.strip() for c in row):
            continue
        place = " ".join(row[p].split()) if p is not None and p < len(row) else ""
        pkey = place_key(place)
        db.execute("INSERT INTO people VALUES(?,?,?,?)", (key, n, place, pkey))
        for q, a in zip(head, row):
            a = a.strip()
            field = next((f for f, rx in DEMOGRAPHY.items() if rx.search(q)), None)
            if field:
                db.execute("INSERT INTO demography VALUES(?,?,?,?,?)", (key, n, pkey, field, a or "neuvedené"))
            elif q and a and not IGNORE.search(q):
                db.execute("INSERT INTO answers VALUES(?,?,?,?,?,?)", (key, n, place, pkey, q, a))

def sync_scores(db, path):
    """body.csv sa dá upraviť ručne (Excel); úpravy majú prednosť."""
    if path.exists():
        with path.open(encoding="utf-8-sig", newline="") as f:
            for r in list(csv.reader(f, delimiter=";"))[1:]:
                value = r[3].strip().replace(",", ".")
                db.execute("INSERT OR REPLACE INTO scores VALUES(?,?,?,?)", (*r[:3], float(value) if value else None))
    for row in db.execute("SELECT DISTINCT source, question, answer FROM answers").fetchall():
        db.execute("INSERT OR IGNORE INTO scores VALUES(?,?,?,?)", (*row, suggest(row[2])))
    with path.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f, delimiter=";")
        w.writerow(["oblast", "otazka", "odpoved", "body 0-5 (prazdne = nepocita sa)"])
        w.writerows(db.execute("SELECT * FROM scores ORDER BY 1,2,3"))

def calculate(db, today):
    # najprv priemer za respondenta, potom za územie
    db.executescript("""
    DROP TABLE IF EXISTS temp.resp;
    CREATE TEMP TABLE resp AS
      SELECT a.source, a.resp, a.place, a.place_key, AVG(s.points) score
      FROM answers a JOIN scores s USING(source, question, answer)
      WHERE s.points IS NOT NULL GROUP BY a.source, a.resp;
    """)
    def stats(k, pkey=None):
        extra, args = ("", (k,)) if pkey is None else (" AND place_key=?", (k, pkey))
        score = db.execute("SELECT AVG(score) FROM resp WHERE source=?" + extra, args).fetchone()[0]
        count = db.execute("SELECT COUNT(*) FROM people WHERE source=?" + extra, args).fetchone()[0]
        return score, count

    def demography(pkey=None):
        out = {}
        for field in DEMOGRAPHY:
            table = {}
            for i, k in enumerate(SOURCES):
                sql = "SELECT value, COUNT(*) FROM demography WHERE source=? AND field=?"
                args = [k, field]
                if pkey is not None:
                    sql += " AND place_key=?"
                    args.append(pkey)
                for value, count in db.execute(sql + " GROUP BY value", args):
                    table.setdefault(value, [0, 0, 0])[i] = count
            order = lambda v: (v == "neuvedené", not v.startswith(("do ", "Menej")), v.startswith(("nad ", "Viac", "Celý")), v)
            out[field] = [[v, *table[v]] for v in sorted(table, key=order)]
        return out

    has_place = {k: bool(db.execute("SELECT 1 FROM people WHERE source=? AND place_key<>'' LIMIT 1", (k,)).fetchone()) for k in SOURCES}
    areas = [("Celý región", None)]
    for (pkey,) in db.execute("SELECT DISTINCT place_key FROM people WHERE place_key<>'' ORDER BY 1").fetchall():
        names = [r[0] for r in db.execute("SELECT place FROM people WHERE place_key=?", (pkey,))]
        # najčastejší zápis, pri zhode ten s diakritikou
        areas.append((max(sorted(set(names)), key=lambda x: (names.count(x), not x.isascii())), pkey))
    db.execute("DELETE FROM history WHERE day=?", (today,))
    result = []
    for name, pkey in areas:
        regional = [] if pkey is None else [k for k in SOURCES if not has_place[k]]
        vals = {k: stats(k, None if k in regional else pkey) for k in SOURCES}
        v = [None if vals[k][0] is None else round(vals[k][0], 2) for k in SOURCES]
        n = [0 if k in regional else vals[k][1] for k in SOURCES]
        db.execute("INSERT OR REPLACE INTO history VALUES(?,?,?,?,?,?,?,?)", (today, name, *v, *n))
        hist = db.execute("SELECT day, eco, env, soc FROM history WHERE place=? ORDER BY day", (name,)).fetchall()
        result.append(dict(name=name, v=v, n=n, regional=[SOURCES[k][0] for k in regional], history=hist,
                           small=any(0 < c < SMALL_N for c in n), demo=demography(pkey)))
    return result

PAGE = """<!doctype html><html lang="sk"><head><meta charset="utf-8"><meta http-equiv="refresh" content="60">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Trilema regiónu</title><style>
:root{--bg:#f3f1ea;--card:#fff;--ink:#17231d;--mute:#66736b;--eco:#6b5bd2;--env:#3f8f55;--soc:#d07a2d}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:16px/1.5 system-ui,sans-serif}
main{max-width:960px;margin:auto;padding:32px 16px}h1{font-size:34px;margin:0}p{color:var(--mute)}
select{font:inherit;padding:10px 14px;border-radius:10px;border:1px solid #cfd3cc;background:var(--card)}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(200px,1fr));gap:14px;margin:18px 0}
.card{background:var(--card);border-radius:16px;padding:18px;box-shadow:0 4px 18px #0000000d}
.card b{display:block;font-size:38px}svg{width:100%;display:block}text{font:13px system-ui;fill:var(--ink)}
.scroll{overflow-x:auto}table{width:100%;border-collapse:collapse}td,th{padding:7px 8px;border-bottom:1px solid #e4e6e0;text-align:right}td:first-child,th:first-child{text-align:left}
</style></head><body><main><h1>Trilema regiónu</h1><p>Aktualizované: __DAY__ __NOTE__</p>
<select id="s" aria-label="Územie"></select><div class="grid" id="k"></div>
<div class="card"><svg id="t" viewBox="0 0 600 470"></svg><p id="info"></p></div>
<h2>Kto odpovedal</h2><div id="d"></div><h2>Všetky obce a mestá</h2><div class="card scroll" id="all"></div><h2>História</h2><div class="card"><svg id="h" viewBox="0 0 600 260"></svg></div></main><script>
const D=__DATA__,L=["Ekonomika","Životné prostredie","Spoločnosť"],K=["--eco","--env","--soc"].map(c=>"var("+c+")");
const $=i=>document.getElementById(i),s=$("s");
function el(p,n,a,t){const e=document.createElementNS("http://www.w3.org/2000/svg",n);for(const k in a)e.setAttribute(k,a[k]);if(t!==undefined)e.textContent=t;p.appendChild(e)}
const pt=(i,v)=>{const a=[-90,30,150][i]*Math.PI/180;return[300+Math.cos(a)*40*v,260+Math.sin(a)*40*v]};
const f=v=>v===null?"–":v.toFixed(2);
function table(p,head,rows){const t=document.createElement("table");[head,...rows].forEach((r,i)=>{const tr=t.insertRow();r.forEach(c=>{const x=document.createElement(i?"td":"th");x.textContent=c;tr.appendChild(x)})});p.appendChild(t)}
function draw(){const d=D[s.value],t=$("t"),h=$("h"),k=$("k"),dm=$("d");t.textContent=h.textContent=k.textContent=dm.textContent="";
const full=d.v.every(v=>v!==null),mean=full?d.v.reduce((a,b)=>a+b)/3:null,bal=full?5-(Math.max(...d.v)-Math.min(...d.v)):null;
[...L,"Celkový index"].forEach((n,i)=>{const c=document.createElement("div");c.className="card";c.textContent=n+" (0–5)";
const b=document.createElement("b");b.textContent=f(i<3?d.v[i]:mean);b.style.color=K[i]||"var(--ink)";c.appendChild(b);k.appendChild(c)});
[1,2,3,4,5].forEach(r=>el(t,"polygon",{points:[0,1,2].map(i=>pt(i,r)).join(" "),fill:"none",stroke:"#d9ddd6"}));
if(full)el(t,"polygon",{points:d.v.map((v,i)=>pt(i,v)).join(" "),fill:"#3f8f5540",stroke:"#2f6b45","stroke-width":3});
d.v.forEach((v,i)=>{const q=pt(i,5);el(t,"line",{x1:300,y1:260,x2:q[0],y2:q[1],stroke:"#d9ddd6"});
if(v!==null){const p=pt(i,v);el(t,"circle",{cx:p[0],cy:p[1],r:6,style:"fill:"+K[i]})}el(t,"text",{x:q[0],y:i?q[1]+26:q[1]-18,"text-anchor":"middle"},L[i]+" "+f(v))});
for(const name in d.demo){const c=document.createElement("div");c.className="card scroll";c.style.marginBottom="14px";const t=document.createElement("h3");t.textContent=name;c.appendChild(t);
if(d.demo[name].length)table(c,["Skupina",...L],d.demo[name]);else c.append("Žiadne údaje");dm.appendChild(c)}
$("info").textContent="Vyváženosť: "+f(bal)+" | Počet odpovedí: "+d.n.join(" / ")+(d.regional.length?" | Za celý región: "+d.regional.join(", "):"")+(d.small?" | Pozor: veľmi málo odpovedí":"");
[0,1,2,3,4,5].forEach(v=>{const y=210-v*36;el(h,"line",{x1:40,x2:580,y1:y,y2:y,stroke:"#d9ddd6"});el(h,"text",{x:8,y:y+4},v)});
const N=d.history.length,x=j=>N<2?310:40+540*j/(N-1);
[0,1,2].forEach(i=>{const p=d.history.map((r,j)=>r[i+1]===null?null:[x(j),210-r[i+1]*36]).filter(Boolean);
el(h,"polyline",{points:p.join(" "),fill:"none","stroke-width":3,style:"stroke:"+K[i]});
p.forEach(c=>el(h,"circle",{cx:c[0],cy:c[1],r:4,style:"fill:"+K[i]}));el(h,"text",{x:40+i*190,y:252,style:"fill:"+K[i]},"● "+L[i])});
el(h,"text",{x:40,y:230},d.history[0][0]);if(N>1)el(h,"text",{x:580,y:230,"text-anchor":"end"},d.history[N-1][0])}
D.forEach((d,i)=>s.add(new Option(d.name,i)));
table($("all"),["Obec / mesto",...L.map(l=>l+" (0–5)"),...L.map(l=>"Počet: "+l)],D.map(d=>[d.name,...d.v.map((v,i)=>f(v)+(d.regional.includes(L[i])?" *":"")),...d.n]));
$("all").append("* hodnota za celý región (formulár nemá otázku o obci)");try{const j=D.findIndex(d=>d.name===decodeURIComponent(location.hash.slice(1)));if(j>=0)s.value=j}catch(e){}
s.onchange=()=>{location.hash=encodeURIComponent(D[s.value].name);draw()};draw();
</script></body></html>"""

def run(demo):
    base = Path(__file__).resolve().parent
    prefix = "demo_" if demo else ""
    db = open_db(base / f"{prefix}trilema5.db")
    with db:
        for key, (_, sheet_id) in SOURCES.items():
            load(db, key, demo_rows(key) if demo else download(sheet_id))
        sync_scores(db, base / f"{prefix}body5.csv")
    with db:
        today = date.today().isoformat()
        data = calculate(db, today)
    db.close()
    html = (PAGE.replace("__DAY__", today).replace("__NOTE__", "· UKÁŽKA, vymyslené dáta" if demo else "")
            .replace("__DATA__", json.dumps(data, ensure_ascii=False).replace("<", "\\u003c")))
    out = base / f"{prefix}trilema.html"
    out.write_text(html, encoding="utf-8")
    print("Hotovo:", out)

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--demo", action="store_true")
    ap.add_argument("--watch", type=float, default=1, metavar="MINUTY", help="interval, 0 = spustiť len raz")
    args = ap.parse_args()
    while True:
        try:
            run(args.demo)
            if args.watch and not args.demo:
                print(time.strftime("%H:%M:%S"), "ďalšia aktualizácia o", args.watch, "min (Ctrl+C = koniec)", flush=True)
        except (Exception, SystemExit) as e:
            if not args.watch:
                raise
            print("Chyba:", e)
        if not args.watch or args.demo:
            break
        time.sleep(args.watch * 60)