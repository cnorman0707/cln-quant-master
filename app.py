import os
import math
import hmac
import requests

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

        response.raise_for_status()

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

    return result


def collect():
    with ThreadPoolExecutor(
        max_workers=3
    ) as pool:
        engines = list(
            pool.map(fetch_engine, ENGINES)
        )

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

<h1>QUANT MASTER</h1>

<small>
Central Trading Intelligence
</small>

<div class="card">

<div class="flex">
<div class="tag">COMBINED PORTFOLIO</div>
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

<div class="tag">ENGINE NETWORK</div>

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
CLN Quant Master V1.0.
Combined values include connected engines only.
API connectivity does not verify price freshness.
Independent simulated accounts.
No real orders or proven profitability.
</small>

</main>
</body>
</html>
"""


@app.route("/")
def dashboard():

    data = collect()

    v3_url = os.getenv(
        "V3_URL", ""
    ).rstrip("/")

    research_url = (
        v3_url + "/research"
        if v3_url.startswith("https://")
        else ""
    )

    return render_template_string(
        PAGE,
        d=data,
        research_url=research_url
    )


if __name__ == "__main__":
    app.run(
        host="0.0.0.0",
        port=int(os.getenv("PORT", 8080)),
        use_reloader=False
    )
