import os
import math
import hmac
import requests
import sqlite3
import threading
import time
from urllib.parse import urlsplit
from collections import Counter

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from flask import Flask, render_template_string
from flask import request, Response

app = Flask(__name__)

ENGINES = [
    {
        "id": "V1",
        "name": "Baseline Engine",
        "prefix": "V1"
    },
    {
        "id": "V2",
        "name": "Multi-Strategy Engine",
        "prefix": "V2"
    },
    {
        "id": "V3",
        "name": "Intelligence Engine",
        "prefix": "V3"
    }
]

@app.before_request
def require_login():
    user = os.getenv("DASHBOARD_USER", "admin")
    password = os.getenv("DASHBOARD_PASSWORD", "")
    auth = request.authorization

    if (
        password and auth
        and hmac.compare_digest(
            (auth.username or "").encode(),
            user.encode()
        )
        and hmac.compare_digest(
            (auth.password or "").encode(),
            password.encode()
        )
    ):
        return None

    return Response(
        "Authentication required",
        401,
        {
            "WWW-Authenticate":
            'Basic realm="CLN Quant Master"'
        }
    )


def fetch_engine(engine):
    prefix = engine["prefix"]

    url = os.getenv(
        prefix + "_URL", ""
    ).rstrip("/")

    token = os.getenv(
        prefix + "_TOKEN", ""
    )

    result = {
        "id": engine["id"],
        "name": engine["name"],
        "url": url,
        "status": "Not linked",
        "equity": None,
        "cash": None,
        "pnl": None,
        "positions": 0,
        "trades": 0,
        "wins": 0,
        "halted": None,
        "updated": None,
        "signals": [],
        "error": ""
    }

    if not url or not token:
        return result

    if not url.startswith("https://"):
        result["status"] = "Configuration error"
        return result

    try:
        response = requests.get(
            url + "/api/status",
            headers={
                "Authorization": "Bearer " + token
            },
            timeout=8,
            allow_redirects=False
        )

        if response.status_code != 200:
            result["error"] = "HTTP " + str(response.status_code)
            result["status"] = "Unavailable"
            return result

        data = response.json()

        equity = float(data["equity"])
        cash = float(data["cash"])

        if not all(
            math.isfinite(v)
            for v in [equity, cash]
        ):
            raise ValueError("Invalid balance")

        result.update({
            "status": "Connected",
            "equity": equity,
            "cash": cash,
            "pnl": equity - 100,
            "positions": int(
                data.get("positions", 0)
            ),
            "trades": int(
                data.get("trades", 0)
            ),
            "wins": int(
                data.get("wins", 0)
            ),
            "halted": data.get("halted"),
            "updated": data.get("updated"),
            "signals": data.get("signals", [])
        })

    except Exception as error:
        result["status"] = "Unavailable"
        result["error"] = type(error).__name__

    if result['status'] == 'Connected':
        try:
            stamp = datetime.fromisoformat(str(result['updated']).replace(' UTC', '+00:00').replace('Z', '+00:00'))
            if stamp.tzinfo is None:
                stamp = stamp.replace(tzinfo=timezone.utc)
            age = (datetime.now(timezone.utc)-stamp).total_seconds()
            if age > 900 or age < -120:
                result.update(status='Stale', error='Engine scan timestamp outside freshness window')
        except (ValueError, TypeError):
            result.update(status='Stale', error='Missing or invalid scan timestamp')
    return result


def collect():
    with ThreadPoolExecutor(
        max_workers=3
    ) as pool:
        engines = list(
            pool.map(fetch_engine, ENGINES)
        )

    hosts = Counter(urlsplit(e['url']).hostname for e in engines if e['url'])
    for e in engines:
        if e['url'] and hosts[urlsplit(e['url']).hostname] > 1:
            e.update(status='Duplicate URL', error='Shared engine hostname; excluded from totals', equity=None, cash=None, pnl=None)
    connected = [
        e for e in engines
        if e["status"] == "Connected"
    ]

    count = len(connected)

    equity = sum(
        e["equity"] for e in connected
    )

    cash = sum(
        e["cash"] for e in connected
    )

    trades = sum(
        e["trades"] for e in connected
    )

    wins = sum(
        e["wins"] for e in connected
    )

    positions = sum(
        e["positions"] for e in connected
    )

    baseline = count * 100

    best = max(
        connected,
        key=lambda e: e["pnl"]
    ) if connected else None

    consensus = {}

    for e in connected:
        for signal in e["signals"]:

            if not isinstance(signal, dict):
                continue

            coin = signal.get("coin")
            strategy = signal.get("strategy")

            if (
                coin and strategy
                and strategy not in [
                    "Watching", "Hold", "None"
                ]
            ):
                consensus.setdefault(
                    coin, set()
                ).add(e["id"])

    agreements = [
        {
            "coin": coin,
            "engines": ", ".join(sorted(ids)),
            "count": len(ids)
        }
        for coin, ids in consensus.items()
        if len(ids) >= 2
    ]

    return {
        "engines": engines,
        "connected": count,
        "equity": equity,
        "cash": cash,
        "baseline": baseline,
        "pnl": equity - baseline,
        "positions": positions,
        "trades": trades,
        "win_rate": (
            round(wins / trades * 100, 1)
            if trades else None
        ),
        "best": best,
        "consensus": agreements,
        "exposure": (
            round(
                (equity-cash)/equity*100, 2
            ) if equity > 0 else None
        ),
        "updated": datetime.now(
            timezone.utc
        ).strftime("%Y-%m-%d %H:%M UTC")
    }


PAGE = """
<!DOCTYPE html>
<html>
<head>
<meta name="viewport"
content="width=device-width,initial-scale=1">
<meta http-equiv="refresh" content="60">
<title>CLN Quant Master</title>

<style>
*{box-sizing:border-box}

body{
background:#080e19;
color:#e5edf8;
font-family:Arial,sans-serif;
margin:0;
padding:18px;
}

main{
max-width:1200px;
margin:auto;
}

.card{
background:#101b2b;
border:1px solid #23354b;
border-radius:16px;
padding:18px;
margin:12px 0;
}

.grid{
display:grid;
grid-template-columns:repeat(2,1fr);
gap:10px;
}

.tag{
color:#4ee5ff;
font-size:11px;
letter-spacing:2px;
}

.big{
font-size:40px;
font-weight:bold;
margin:12px 0;
}

small{color:#8295ad}
h1{font-size:28px}
h2{margin:10px 0}
.green{color:#39e6a3}
.red{color:#ff687c}
.yellow{color:#fbbf24}
a{color:#4ee5ff}

.flex{
display:flex;
justify-content:space-between;
align-items:center;
gap:10px;
}

.network{
position:relative;
height:300px;
}

.node,.core{
position:absolute;
background:#102b3d;
border:1px solid #247c94;
border-radius:12px;
padding:14px;
text-align:center;
font-size:12px;
}

.core{
left:50%;
top:48%;
transform:translate(-50%,-50%);
color:#4ee5ff;
font-size:16px;
}

.n1{left:2%;top:8%}
.n2{right:2%;top:8%}
.n3{
left:50%;
bottom:3%;
transform:translateX(-50%);
}

.active{
border-color:#39e6a3;
box-shadow:0 0 12px #39e6a333;
}

.flow{
stroke-dasharray:6 8;
animation:flow 3s linear infinite;
}

@keyframes flow{
to{stroke-dashoffset:-28}
}

@media(prefers-reduced-motion:reduce){
*{animation:none!important}
}

@media(min-width:800px){
.engines{
display:grid;
grid-template-columns:repeat(3,1fr);
gap:12px;
}
}

svg{
width:100%;
height:100%;
}

</style>
</head>

<body>
<main>

<div class="tag">
CLN SYSTEMS / MASTER CONTROL
</div>

<h1>QUANT MASTER 2.0</h1>

<small>
Central Trading Intelligence
</small>

<div class="card">

<div class="flex">
<div class="tag">{{ "COMBINED PORTFOLIO" if d.connected == 3 else "PARTIAL PORTFOLIO" }}</div>
<small>{{d.connected}} / 3 linked</small>
</div>

<div class="big">
{% if d.connected %}
${{"%.2f"|format(d.equity)}}
{% else %}
—
{% endif %}
</div>

{% if d.connected %}
<div class="{{'green' if d.pnl>=0 else 'red'}}">
Net P/L: ${{"%+.2f"|format(d.pnl)}}
</div>
{% else %}
<small>Awaiting engine connections</small>
{% endif %}

<p>
<small>
Connected starting capital:
${{"%.2f"|format(d.baseline)}}
<br>
Dashboard refresh: {{d.updated}}
</small>
</p>

</div>

<div class="grid">

<div class="card">
<small>Available cash</small>
<h2>
{{"$%.2f"|format(d.cash) if d.connected else "—"}}
</h2>
</div>

<div class="card">
<small>Open positions</small>
<h2>{{d.positions if d.connected else "—"}}</h2>
</div>

<div class="card">
<small>Closed trades</small>
<h2>{{d.trades if d.connected else "—"}}</h2>
</div>

<div class="card">
<small>Combined win rate</small>
<h2>
{{d.win_rate|string+"%" if d.win_rate is not none else "—"}}
</h2>
</div>

</div>

<div class="card">

<div class="tag">HISTORICAL MEMORY / UTC</div>
<h3>Portfolio equity history</h3>
{% if history.points %}
<svg viewBox="0 0 600 160" style="height:200px" role="img" aria-label="Combined equity history">
<polyline points="{{history.points}}" fill="none" stroke="#39e6a3" stroke-width="2"/>
</svg>
<small>Range: ${{'%.2f'|format(history.low)}} – ${{'%.2f'|format(history.high)}} · {{history.count}} complete samples · last 24 hours</small>
{% else %}<p>Waiting for at least two complete samples.</p>{% endif %}
<p>Observed portfolio drawdown: {{history.drawdown if history.drawdown is not none else '—'}}{% if history.drawdown is not none %}%{% endif %}</p>
<h3>Individual engine performance · last 24 hours</h3>
{% for e in history.lines %}<p>{{e.id}} · {{e.count}} samples{% if e.low is not none %} · ${{'%.2f'|format(e.low)}} – ${{'%.2f'|format(e.high)}}{% endif %}</p><svg viewBox="0 0 600 160" style="height:90px"><polyline points="{{e.points}}" fill="none" stroke="#4ee5ff" stroke-width="2"/></svg>{% endfor %}
<h3>Daily summary</h3>
{% for day in history.days %}<p>{{day.day}} UTC · ${{'%.2f'|format(day.first)}} → ${{'%.2f'|format(day.last)}} · change {{'%+.2f'|format(day.last-day.first)}} USD</p>{% else %}<p>No complete daily observations yet.</p>{% endfor %}
<small>Observed samples only; not midnight-to-midnight returns. Chart lines connect available observations across gaps. History starts at installation. Resets can distort performance.</small>
<p class="yellow">{{collector_error}}</p>
</div><div class="card"><div class="tag">ENGINE NETWORK</div>

<div class="network">

<svg viewBox="0 0 300 300"
preserveAspectRatio="none">

{% for e in d.engines %}

<path
d="{{['M150 145L45 45','M150 145L255 45','M150 145L150 265'][loop.index0]}}"
stroke="{{'#39e6a3' if e.status=='Connected' else '#34465c'}}"
stroke-width="2"
class="{{'flow' if e.status=='Connected' else ''}}"
fill="none"/>

{% endfor %}

</svg>

<div class="core">CLN MASTER</div>

{% for e in d.engines %}

<div class="node n{{loop.index}}
{{'active' if e.status=='Connected' else ''}}">

<strong>{{e.id}}</strong>
<br>
<small>{{e.status}}</small>

</div>

{% endfor %}

</div>

<small>
Network animation indicates a successful
API response, not independent AI activity.
</small>

</div>

<div class="tag">TRADING ENGINES</div>

<div class="engines">

{% for e in d.engines %}

<div class="card">

<div class="flex">

<h2>{{e.id}}</h2>

<span class="{{'green' if e.status=='Connected' else 'yellow'}}">
{{e.status}}
</span>

</div>

<small>{{e.name}}</small>

<div class="big">
{{"$%.2f"|format(e.equity) if e.equity is not none else "—"}}
</div>

{% if e.equity is not none %}

<div class="{{'green' if e.pnl>=0 else 'red'}}">
${{"%+.2f"|format(e.pnl)}}
</div>

<div class="grid">

<div>
<small>Cash</small>
<h3>${{"%.2f"|format(e.cash)}}</h3>
</div>

<div>
<small>Positions</small>
<h3>{{e.positions}}</h3>
</div>

<div>
<small>Closed trades</small>
<h3>{{e.trades}}</h3>
</div>

<div>
<small>Risk gate</small>
<h3>
{% if e.halted is none %}
Unknown
{% elif e.halted %}
HALTED
{% else %}
ON
{% endif %}
</h3>
</div>

</div>

<small>
Engine update: {{e.updated or "Unknown"}}
</small>

{% else %}

<p><small>Awaiting secure API data</small></p>

{% endif %}

{% if e.error %}
<p class="red">{{e.error}}</p>
{% endif %}

{% if e.url and e.url.startswith("https://") %}
<p><a href="{{e.url}}">Open engine</a></p>
{% endif %}

</div>

{% endfor %}

</div>

<div class="card">

<div class="tag">PERFORMANCE INTELLIGENCE</div>

<h3>Leading Engine</h3>

{% if d.best %}

<h2>{{d.best.id}} — {{d.best.name}}</h2>

<p class="{{'green' if d.best.pnl>=0 else 'red'}}">
${{"%+.2f"|format(d.best.pnl)}}
</p>

{% else %}

<small>Awaiting performance data</small>

{% endif %}

<p><small>
Ranked by cumulative simulated profit.
Different start dates may affect comparisons.
</small></p>

</div>

<div class="card">

<div class="tag">CONSENSUS INTELLIGENCE</div>

<h3>Cross-Engine Signals</h3>

{% for c in d.consensus %}

<p>
<strong>{{c.coin}}</strong>
— {{c.count}} engines
<br>
<small>{{c.engines}}</small>
</p>

{% else %}

<small>No matching reported signals</small>

{% endfor %}

<p><small>
Signals may use different timeframes.
Agreement does not establish profitability.
</small></p>

</div>

<div class="card">

<div class="tag">CENTRAL RISK MONITOR</div>

<h3>Combined Exposure</h3>

<h2>
{{d.exposure|string+"%" if d.exposure is not none else "—"}}
</h2>

<small>
Read-only monitoring.
Not a centralized trading halt.
</small>

</div>

<div class="card">

<div class="tag">QUANTITATIVE RESEARCH</div>

<h3>Historical Research Lab</h3>

{% if research_url %}
<a href="{{research_url}}">Open V3 Research Lab</a>
{% else %}
<small>Awaiting V3 configuration</small>
{% endif %}

<p><small>
365-day historical strategy research.
</small></p>

</div>

<div class="card">

<div class="tag">SYSTEM HEALTH</div>

<p>Connected engines: {{d.connected}} / 3</p>
<p>Dashboard mode: Read-only</p>
<p>Refresh interval: 60 seconds</p>
<p>Trading mode: Paper trading</p>

</div>

<small>
CLN Quant Master V2.0.
Combined values include fresh, uniquely configured engines only.
Scan freshness does not verify underlying candle freshness.
Independent simulated accounts.
No real orders or proven profitability.
</small>

</main>
</body>
</html>
"""


DATA = os.getenv("DATA_DIR", "/data")
os.makedirs(DATA, exist_ok=True)
DB = os.path.join(DATA, "master_history.sqlite3")
LOCK = threading.Lock()
LATEST = None
COLLECTOR_ERROR = ""

def connect_db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c

with connect_db() as c:
    c.execute("CREATE TABLE IF NOT EXISTS samples (minute INTEGER, engine TEXT, equity REAL, PRIMARY KEY(minute,engine))")

def record(d):
    minute = int(time.time() // 60)
    with connect_db() as c:
        for e in d['engines']:
            if e['status'] == 'Connected':
                c.execute('INSERT OR REPLACE INTO samples VALUES(?,?,?)',(minute,e['id'],e['equity']))
        if d['connected'] == 3:
            c.execute('INSERT OR REPLACE INTO samples VALUES(?,?,?)',(minute,'TOTAL',d['equity']))
        c.execute('DELETE FROM samples WHERE minute < ?', (minute-90*1440,))

def worker():
    global LATEST, COLLECTOR_ERROR
    while True:
        start = time.monotonic()
        try:
            d = collect()
            with LOCK:
                LATEST = d
            record(d)
            COLLECTOR_ERROR = ''
        except Exception as exc:
            COLLECTOR_ERROR = 'Collector error: ' + type(exc).__name__
        time.sleep(max(1,60-(time.monotonic()-start)))

def chart(rows):
    if not rows:
        return dict(points='',low=None,high=None,count=0)
    vals=[r['equity'] for r in rows]; lo=min(vals); hi=max(vals)
    span=max(1,rows[-1]['minute']-rows[0]['minute'])
    points=' '.join(f"{(r['minute']-rows[0]['minute'])*600/span:.1f},{145-(r['equity']-lo)*130/max(.01,hi-lo):.1f}" for r in rows) if len(rows)>1 else ''
    return dict(points=points,low=lo,high=hi,count=len(rows))

def history():
    with connect_db() as c:
        rows=c.execute('SELECT * FROM samples WHERE minute>=? ORDER BY minute',(int(time.time()//60)-1440,)).fetchall()
        total=c.execute("SELECT * FROM samples WHERE engine='TOTAL' ORDER BY minute").fetchall()
    h=chart([r for r in rows if r['engine']=='TOTAL'])
    h['lines']=[dict(id=e,**chart([r for r in rows if r['engine']==e])) for e in ('V1','V2','V3')]
    peak=None; dd=0; days={}
    for r in total:
        v=r['equity']; peak=v if peak is None else max(peak,v)
        if peak>0: dd=max(dd,100*(peak-v)/peak)
        day=datetime.fromtimestamp(r['minute']*60,timezone.utc).date().isoformat()
        days.setdefault(day,dict(day=day,first=v,last=v))['last']=v
    h['drawdown']=round(dd,2) if total else None
    h['days']=list(days.values())[-7:][::-1]
    return h

@app.route('/')
def dashboard():
    with LOCK:
        data=LATEST
    if data is None:
        return Response('Master collector starting. Refresh shortly.',503,{'Retry-After':'10'})
    v3_url=os.getenv('V3_URL','').rstrip('/')
    return render_template_string(PAGE,d=data,research_url=v3_url+'/research' if v3_url.startswith('https://') else '',history=history(),collector_error=COLLECTOR_ERROR)

# Existing Dockerfile uses one Gunicorn worker, without preload.
threading.Thread(target=worker,daemon=True,name='master-collector').start()

if __name__ == '__main__':
    app.run(host='0.0.0.0',port=int(os.getenv('PORT',8080)),use_reloader=False)
