# Master 7.0 - Production Deployment
# Master 7.0 - Market Regime Intelligence
import os
import json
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

        if data.get("engine") and data["engine"] != engine["id"]:
            raise ValueError("Engine identity mismatch")
        result["details"] = data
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
    if result['status']=='Connected' and ('ERROR' in str(result.get('details',{}).get('status','')).upper() or 'STALE' in str(result.get('details',{}).get('status','')).upper()):
        result.update(status='Degraded',error='Engine reports scan problems')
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


def intelligence(d):
    out=dict(strategies=[],positions=[],trades=[],coins={},research=[],markets=[],signals=[],coverage=[],realized=0,unrealized=0)
    for e in d['engines']:
        p=e.get('details',{})
        if e['status']!='Connected' or p.get('api_version')!=2: continue
        out['coverage'].append(e['id'])
        stats=p.get('strategies',p.get('strategy_stats',{}))
        if isinstance(stats,dict): stats=[dict(v,name=k) for k,v in stats.items()]
        for v in stats:
            r=v.get('realized_pnl',0); u=v.get('unrealized_pnl',0)
            out['realized']+=r; out['unrealized']+=u
            out['strategies'].append(dict(engine=e['id'],name=v['name'],realized=r,unrealized=u,total=r+u,return_pct=v.get('return_pct'),trades=v.get('trades',v.get('closed_trades',0)),win_rate=v.get('win_rate'),factor=v.get('profit_factor')))
        for v in p.get('position_details',[]):
            value=v.get('value',v.get('estimated_exit_value'))
            out['positions'].append(dict(engine=e['id'],coin=v['coin'],strategy=v['strategy'],entry=v['entry'],price=v.get('price',v.get('mark_price')),value=value,pnl=v['unrealized_pnl']))
            if value is not None: out['coins'][v['coin']]=out['coins'].get(v['coin'],0)+value
        for v in p.get('trade_history',p.get('recent_trades',[])): out['trades'].append(dict(v,engine=e['id']))
        for v in p.get('research',[]): out['research'].append(v)
        for coin,v in p.get('market_intelligence',{}).items(): out['markets'].append(dict(coin=coin,engine=e['id'],**v))
        for v in p.get('signals',[]): out['signals'].append(dict(v,engine=e['id']))
    out['strategies'].sort(key=lambda v:v['total'],reverse=True)
    out['trades'].sort(key=lambda v:str(v.get('time','')).replace('T',' '),reverse=True)
    return out



# Separate research service; never included in portfolio balances.
LAB_LOCK = threading.Lock()
LAB = dict(status='Waiting', rows=[], errors={}, progress=0, updated=None, url='', note='Awaiting first synchronization')

def lab_snapshot():
    with LAB_LOCK:
        return dict(LAB)

def parse_lab(p, url):
    if not isinstance(p, dict) or p.get('status') not in ('Waiting','Running','Complete','Partial','Failed') or not isinstance(p.get('results'),dict):
        raise ValueError('Unexpected research schema')
    rows=[]
    for coin, folds in p['results'].items():
        for f in folds:
            t=f.get('test') or {}; b=f.get('bootstrap') or {}
            rows.append(dict(window=f.get('window','Legacy'), regimes=t.get('regimes',{}), exposure=t.get('exposure_pct'), scaled=t.get('exposure_scaled_benchmark_pct'), candidate_count=f.get('candidate_count'), coin=coin,candidate=f.get('candidate','—'),status=f.get('status'),start=f.get('start'),end=f.get('end'),ret=t.get('return_pct'),benchmark=t.get('benchmark_pct'),dd=t.get('drawdown_pct'),trades=t.get('trades'),wins=t.get('wins'),p05=b.get('return_p05'),dd95=b.get('drawdown_p95')))
    rows.sort(key=lambda r: r['ret'] if isinstance(r['ret'],(int,float)) else -math.inf,reverse=True)
    fresh=False
    try:
        age=(datetime.now(timezone.utc)-datetime.fromisoformat(p['updated'].replace('Z','+00:00'))).total_seconds()
        fresh=-120<=age<=108000
    except (KeyError,TypeError,ValueError,AttributeError): pass
    return dict(version=p.get('version',6),status=p['status'],rows=rows,errors=p.get('errors',{}),progress=p.get('progress',0),updated=p.get('updated'),url=url,note='Latest completed batch; may be from previous cycle' if fresh else 'No fresh completed batch',fresh=fresh)

def sync_lab():
    url=os.getenv('RESEARCH_URL','').rstrip('/'); token=os.getenv('RESEARCH_API_TOKEN','')
    try:
        if not url.startswith('https://') or not token: raise ValueError('Research configuration missing')
        r=requests.get(url+'/api/research',headers={'Authorization':'Bearer '+token},timeout=8,allow_redirects=False)
        if r.status_code!=200: raise ValueError('Research HTTP '+str(r.status_code))
        result=parse_lab(r.json(),url)
    except Exception as e:
        result=dict(status='Unavailable',rows=[],errors={},progress=0,updated=None,url=url if url.startswith('https://') else '',note=str(e) if isinstance(e,ValueError) else type(e).__name__,fresh=False)
    with LAB_LOCK:
        LAB.clear(); LAB.update(result)

def lab_worker():
    while True:
        sync_lab(); time.sleep(60)

def regime_review(l):
    rows=[r for r in l.get('rows',[]) if r.get('status')=='Complete' and isinstance(r.get('ret'),(int,float))]
    current=l.get('version')==7 and l.get('fresh') and l.get('status') in ('Complete','Running','Partial')
    valid=[r for r in rows if r.get('window') in ('Walk-forward','Reserved final window')] if current else []
    active=[r for r in valid if (r.get('trades') or 0)>0]
    groups={}
    for r in active:
        for regime,v in r.get('regimes',{}).items():
            if regime not in ('Bullish','Bearish','Sideways') or not isinstance(v,dict) or not v.get('trades'): continue
            key=(regime,r['candidate'])
            g=groups.setdefault(key,dict(regime=regime,candidate=r['candidate'],trades=0,pnl=0,windows=0))
            g['trades']+=v['trades']; g['pnl']+=v['pnl']; g['windows']+=1
    rankings=sorted(groups.values(),key=lambda g:(g['regime'],-g['pnl']))
    for g in rankings:
        g['assessment']='Limited sample' if g['trades']<30 or g['windows']<2 else 'Review only'
    holdouts=[r for r in valid if r['window']=='Reserved final window']
    return dict(ready=bool(valid),count=len(valid),active=len(active),cash=sum(r['candidate']=='Cash' for r in valid),positive=sum(r['ret']>0 for r in active),holdouts=len(holdouts),holdout_positive=sum(r['ret']>0 and (r.get('trades') or 0)>0 for r in holdouts),rankings=rankings,negative_tail=sum(isinstance(r.get('p05'),(int,float)) and r['p05']<0 for r in active))

def lab_finding():
    v=regime_review(lab_snapshot())
    if not v['ready']:
        return 'Research Lab: awaiting fresh version 7 results; hold allocations.'
    return f"Research Lab 7: {v['positive']}/{v['active']} active windows positive, {v['cash']} cash selections, {v['holdout_positive']}/{v['holdouts']} positive final windows. {v['negative_tail']} active windows have negative bootstrap P05. No validated edge; hold allocations."

# Read-only analytical agents. Each report is persisted in the existing volume.
AGENT_INTERVALS = {'Risk Analyst':60,'Market Analyst':300,'Strategy Analyst':3600,'Research Analyst':3600,'Trade Auditor':3600,'Portfolio Manager':21600,'Chief Intelligence':86400}

def evaluate_agents(d, intel, h):
    complete = d['connected']==3 and len(intel['coverage'])==3 and len(intel['strategies'])==7
    eligible = [v for v in intel['strategies'] if v['trades']>=30]
    scores = []
    for v in intel['strategies']:
        # Evidence score, not a prediction or measure of trading skill.
        scores.append(dict(engine=v['engine'],name=v['name'],trades=v['trades'],realized=v['realized'],factor=v['factor'],evidence=min(100,round(v['trades']/30*100)),assessment='Insufficient sample' if v['trades']<30 else 'Review candidate' if v['realized']>0 else 'Investigate losses'))
    halted=[e['id'] for e in d['engines'] if e['halted'] is True]
    dd=h['drawdown']; exposure=d['exposure']
    risk='Review' if halted or (dd is not None and dd>=5) or (exposure is not None and exposure>=50) else 'Monitoring'
    if not complete: risk='Incomplete data'
    markets=Counter(str(v.get('regime','Unknown')) for v in intel['markets'])
    tests=intel['research']; positive=sum(1 for v in tests if isinstance(v.get('pnl'),(int,float)) and v['pnl']>0)
    losses=[v for v in intel['trades'] if isinstance(v.get('pnl'),(int,float)) and v['pnl']<0]
    reasons=Counter(str(v.get('reason','Unknown')) for v in losses)
    recommendation='Keep existing simulated allocations; collect more closed trades.' if complete else 'Restore complete engine coverage before evaluating allocations.'
    if complete and eligible: recommendation='Review eligible strategies against out-of-sample tests; keep allocations unchanged pending approval.'
    return {
      'Risk Analyst':(risk, f'Exposure {exposure}% | observed drawdown {dd}% | halted engines: {", ".join(halted) or "none"}. Read-only thresholds: 50% exposure, 5% drawdown.'),
      'Market Analyst':('Observed' if markets else 'Waiting', ', '.join(f'{k}: {v}' for k,v in markets.items()) or 'No V3 regime records available.'),
      'Strategy Analyst':('Review' if eligible and complete else 'Collecting evidence', f'{len(eligible)} of {len(scores)} strategies have at least 30 closed trades. This threshold does not establish statistical significance.'),
      'Research Analyst':('Observed' if tests else 'Waiting', f'{positive}/{len(tests)} V2 tests positive after modeled costs. Independent short-window tests. {lab_finding()}'),
      'Trade Auditor':('Observed' if intel['trades'] else 'Waiting', f'{len(losses)} losses among {len(intel["trades"])} recent trades. Exit reasons: '+(', '.join(f'{k}: {v}' for k,v in reasons.items()) or 'none')+'. Counts do not establish causes.'),
      'Portfolio Manager':('Hold allocations',recommendation),
      'Chief Intelligence':('Review' if risk!='Monitoring' else 'Monitoring', recommendation+f' {lab_finding()} Risk status: {risk}. No orders or configuration changes authorized.')
    }, scores

def run_agents(d):
    now=int(time.time()); intel=intelligence(d); h=history()
    reports,scores=evaluate_agents(d,intel,h)
    with connect_db() as c:
        for name,(status,message) in reports.items():
            last=c.execute('SELECT MAX(ts) FROM agent_reports WHERE agent=?',(name,)).fetchone()[0]
            if last is None or now-last>=AGENT_INTERVALS[name]:
                c.execute('INSERT OR IGNORE INTO agent_reports VALUES(?,?,?,?,?)',(name,now,status,message,json.dumps(scores if name=='Strategy Analyst' else [])))
        c.execute('DELETE FROM agent_reports WHERE ts<?',(now-90*86400,))

def agent_view():
    with connect_db() as c:
        latest=c.execute('SELECT a.* FROM agent_reports a JOIN (SELECT agent,MAX(ts) ts FROM agent_reports GROUP BY agent) b USING(agent,ts) ORDER BY agent').fetchall()
        logs=c.execute('SELECT * FROM agent_reports ORDER BY ts DESC,agent LIMIT 40').fetchall()
    def convert(r):
        v=dict(r); v['time']=datetime.fromtimestamp(v['ts'],timezone.utc).strftime('%Y-%m-%d %H:%M UTC'); v['age']=max(0,int(time.time()-v['ts'])); v['stale']=v['age']>AGENT_INTERVALS[v['agent']]+180; return v
    scores=next((json.loads(r['payload']) for r in latest if r['agent']=='Strategy Analyst'),[])
    return dict(latest=[convert(r) for r in latest],logs=[convert(r) for r in logs],scores=scores)

PAGE = """
<!doctype html><html><head><meta name="viewport" content="width=device-width,initial-scale=1"><meta http-equiv="refresh" content="60"><title>CLN | Command Center 7.0</title><style>
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;background:#080d15;color:#e5edf8;font:14px system-ui,sans-serif}aside{position:fixed;width:210px;inset:0 auto 0 0;background:#0d1522;border-right:1px solid #233247;padding:24px 16px}aside a{display:block;padding:13px;color:#a6b9ce;text-decoration:none;border-radius:7px}aside a:hover{background:#203247;color:#fff}main{margin-left:210px;padding:25px;max-width:1700px}h1{font-size:28px;margin:5px 0}h2{font-size:17px;margin:0 0 15px}small,.muted{color:#91a4bc}.tag{font-size:11px;letter-spacing:2px;color:#57d9f4}.green{color:#36e5a0}.red{color:#ff7185}.yellow{color:#f5c76a}.panel{background:#101a29;border:1px solid #233247;border-radius:10px;padding:20px;min-width:0}section{margin:20px 0;scroll-margin-top:15px}.grid{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px}.split{display:grid;grid-template-columns:2fr 1fr;gap:12px}.metric{font-size:29px;font-weight:650;margin:9px 0;font-variant-numeric:tabular-nums}.hero{font-size:44px}.row{display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap}a{color:#57d9f4}button{background:#17283c;color:#dceaf7;border:1px solid #30475e;padding:8px 12px;border-radius:6px;cursor:pointer}button.active{border-color:#57d9f4;color:#57d9f4}table{width:100%;border-collapse:collapse;text-align:left}td,th{padding:12px 8px;border-bottom:1px solid #233247;white-space:nowrap}th{color:#91a4bc;font-size:11px;text-transform:uppercase}.scroll{overflow-x:auto}.network{height:220px;position:relative}.network svg{width:100%;height:100%}.node{position:absolute;background:#13283a;border:1px solid #376078;border-radius:8px;padding:10px;text-align:center;transform:translate(-50%,-50%)}.flow{stroke-dasharray:5 7;animation:flow 2s linear infinite}@keyframes flow{to{stroke-dashoffset:-24}}canvas{width:100%;height:260px;display:block}.bar{height:8px;background:#24354a;border-radius:5px;overflow:hidden}.bar i{display:block;height:100%;background:#57d9f4}.logo{font-weight:800;font-size:22px;margin-bottom:6px}@media(max-width:1000px){.grid{grid-template-columns:repeat(2,1fr)}.split{grid-template-columns:1fr}}@media(max-width:650px){aside{position:static;width:auto;padding:12px}aside nav{display:flex;overflow:auto}aside a{white-space:nowrap;padding:8px}main{margin:0;padding:12px}.panel{padding:13px}.metric{font-size:23px}.hero{font-size:35px}}@media(prefers-reduced-motion:reduce){*{animation:none!important;scroll-behavior:auto}}
</style></head><body><aside><div class="logo">CLN <span class="green">QUANT</span></div><div class="tag">COMMAND CENTER 7.0</div><nav><a href="#agents">00 / Intelligence</a><a href="#overview">01 / Overview</a><a href="#engines">02 / Engines</a><a href="#strategies">Strategies</a><a href="#positions">Positions</a><a href="#trades">Trades</a><a href="#risk">03 / Risk monitor</a><a href="#signals">04 / Signals</a><a href="#research">05 / Research</a><a href="#regimes">05B / Regime intelligence</a><a href="#reports">06 / Reports</a><a href="#health">07 / Diagnostics</a></nav><p class="muted">SIMULATION ONLY</p></aside><main>
<header class="row"><div><div class="tag">PORTFOLIO OPERATIONS / UTC</div><h1>Trading command center</h1></div><div><span class="{{'green' if d.connected==3 else 'yellow'}}">● {{d.connected}} / 3 engines connected</span><br><small>{{d.updated}}</small></div></header>
<section id="overview"><div class="grid">{% for label,value in [('Portfolio equity',('$%.2f'|format(d.equity)) if d.connected else '—'),('Available cash',('$%.2f'|format(d.cash)) if d.connected else '—'),('Open positions',d.positions if d.connected else '—'),('Closed trades',d.trades if d.connected else '—')] %}<div class="panel"><small>{{label}}</small><div class="metric">{{value}}</div>{% if loop.first and d.connected %}<span class="{{'green' if d.pnl>=0 else 'red'}}">{{'%+.2f'|format(d.pnl)}} USD P/L</span>{% endif %}</div>{% endfor %}</div>{% if d.connected!=3 %}<p class="yellow">Partial portfolio: only fresh, unique engines included.</p>{% endif %}</section>
<section class="split"><div class="panel"><div class="row"><h2>Equity performance</h2><div id="controls">{% for e in ['TOTAL','V1','V2','V3'] %}<button onclick="choose('{{e}}',this)" class="{{'active' if loop.first else ''}}">{{e}}</button>{% endfor %}</div></div><canvas id="chart" aria-label="Historical equity chart"></canvas><div id="chartinfo" class="muted"></div><small>Last 24 hours · hover for observed values · gaps are not interpolated.</small></div><div class="panel"><h2>Engine network</h2><div class="network"><svg viewBox="0 0 300 220" preserveAspectRatio="none">{% for e in d.engines %}<path d="{{['M150 110L48 35','M150 110L252 35','M150 110L150 190'][loop.index0]}}" stroke="{{'#36e5a0' if e.status=='Connected' else '#40536b'}}" fill="none" stroke-width="2" class="{{'flow' if e.status=='Connected' else ''}}"/>{% endfor %}</svg><div class="node" style="left:50%;top:50%">MASTER</div>{% for e in d.engines %}<div class="node" style="left:{{[16,84,50][loop.index0]}}%;top:{{[16,16,86][loop.index0]}}%">{{e.id}}<br><small>{{e.status}}</small></div>{% endfor %}</div><small>Animation represents API connectivity, not AI reasoning.</small></div></section>
<section id="engines" class="panel"><h2>Engine leaderboard</h2><div class="scroll"><table><tr><th>Engine</th><th>Status</th><th>Equity</th><th>P/L</th><th>Cash</th><th>Open</th><th>Closed</th><th>Risk gate</th></tr>{% for e in d.engines|sort(attribute='id') %}<tr><td>{% if e.url.startswith('https://') %}<a href="{{e.url}}">{{e.id}}</a>{% else %}{{e.id}}{% endif %} · {{e.name}}</td><td class="{{'green' if e.status=='Connected' else 'yellow'}}">{{e.status}}</td><td>{{'$%.2f'|format(e.equity) if e.equity is not none else '—'}}</td><td>{{'%+.2f'|format(e.pnl) if e.pnl is not none else '—'}}</td><td>{{'$%.2f'|format(e.cash) if e.cash is not none else '—'}}</td><td>{{e.positions if e.status=='Connected' else '—'}}</td><td>{{e.trades if e.status=='Connected' else '—'}}</td><td>{{'Unknown' if e.halted is none else ('HALTED' if e.halted else 'Not halted')}}</td></tr>{% endfor %}</table></div><p>Leading fresh engine: {{d.best.id if d.best else '—'}} · <small>Cumulative P/L; different start dates and resets limit comparability.</small></p></section>
{% macro num(v) %}{{'%.2f'|format(v) if v is not none else '—'}}{% endmacro %}
<section id="strategies" class="panel"><h2>Strategy intelligence · {{intel.strategies|length}} / 7</h2><p>Expanded API coverage: {{intel.coverage|join(', ') or 'None'}} · Realized ${{num(intel.realized)}} · Unrealized ${{num(intel.unrealized)}}</p><div class="scroll"><table><tr><th>Engine</th><th>Strategy</th><th>Net P/L $</th><th>Realized $</th><th>Unrealized $</th><th>Return %</th><th>Trades</th><th>Win %</th><th>Profit factor</th></tr>{% for v in intel.strategies %}<tr><td>{{v.engine}}</td><td>{{v.name}}</td><td class="{{'green' if v.total>=0 else 'red'}}">{{num(v.total)}}</td><td>{{num(v.realized)}}</td><td>{{num(v.unrealized)}}</td><td>{{num(v.return_pct)}}</td><td>{{v.trades}}</td><td>{{num(v.win_rate)}}</td><td>{{num(v.factor)}}</td></tr>{% else %}<tr><td colspan="9">Awaiting expanded APIs</td></tr>{% endfor %}</table></div><small>Ranked by dollar P/L, not risk-adjusted skill. V3 shares capital; individual returns unavailable. Small samples are not evidence of edge.</small></section>
<section id="positions" class="panel"><h2>Open positions & coin exposure</h2><div class="grid">{% for coin,value in intel.coins.items() %}<div><small>{{coin}}</small><div class="metric">${{num(value)}}</div></div>{% endfor %}</div><div class="scroll"><table><tr><th>Engine</th><th>Coin</th><th>Strategy</th><th>Entry</th><th>Mark</th><th>Exit value $</th><th>Unrealized $</th></tr>{% for v in intel.positions %}<tr><td>{{v.engine}}</td><td>{{v.coin}}</td><td>{{v.strategy}}</td><td>{{v.entry}}</td><td>{{v.price}}</td><td>{{num(v.value)}}</td><td>{{num(v.pnl)}}</td></tr>{% else %}<tr><td colspan="7">No reported positions</td></tr>{% endfor %}</table></div><small>Estimated liquidation values from completed candles; partial when API coverage is incomplete.</small></section>
<section id="trades" class="panel"><h2>Recent closed trades</h2><div class="scroll"><table><tr><th>UTC</th><th>Engine</th><th>Coin</th><th>Strategy</th><th>P/L $</th><th>Exit</th></tr>{% for v in intel.trades %}<tr><td>{{v.time}}</td><td>{{v.engine}}</td><td>{{v.coin}}</td><td>{{v.strategy}}</td><td>{{num(v.pnl)}}</td><td>{{v.reason}}</td></tr>{% else %}<tr><td colspan="6">No reported closed trades</td></tr>{% endfor %}</table></div><small>Up to 200 recent trades per engine.</small></section>
<section class="panel"><h2>Market regime · V3</h2><div class="scroll"><table><tr><th>Coin</th><th>Regime</th><th>Strength</th><th>Momentum %</th><th>Volatility %</th></tr>{% for v in intel.markets %}<tr><td>{{v.coin}}</td><td>{{v.regime}}</td><td>{{v.score}}</td><td>{{v.momentum}}</td><td>{{v.volatility}}</td></tr>{% endfor %}</table></div><small>Rule-based hourly analysis, not a forecast.</small></section>
<section class="panel"><h2>V2 historical research</h2><div class="scroll"><table><tr><th>Strategy</th><th>Coin</th><th>Test P/L $</th><th>Trades</th></tr>{% for v in intel.research %}<tr><td>{{v.bot}}</td><td>{{v.coin}}</td><td>{{num(v.pnl)}}</td><td>{{v.trades}}</td></tr>{% else %}<tr><td colspan="4">Awaiting research</td></tr>{% endfor %}</table></div><small>Independent $100 tests, up to 300 hourly candles; not portfolio returns.</small></section>
<section id="risk" class="panel"><h2>Portfolio risk monitor</h2><div class="grid"><div><small>Exposure estimate</small><div class="metric">{{d.exposure if d.exposure is not none else '—'}}%</div><div class="bar"><i style="width:{{[100,[0,d.exposure or 0]|max]|min}}%"></i></div></div><div><small>Observed max drawdown</small><div class="metric">{{history.drawdown if history.drawdown is not none else '—'}}%</div></div><div><small>Combined win rate</small><div class="metric">{{d.win_rate if d.win_rate is not none else '—'}}%</div></div><div><small>Complete samples / 24h</small><div class="metric">{{history.count}}</div></div></div><p class="muted">Drawdown uses retained complete observations, not intraperiod lows. Read-only; no central halt. Coin exposure is reported above for expanded APIs.</p></section>
<section id="signals" class="panel"><h2>Reported signal activity</h2>{% for e in d.engines %}<p>{{e.id}} · {{e.signals|length if e.status=='Connected' else '—'}} reported signal records</p>{% endfor %}<small>Directional consensus unavailable until engines supply comparable direction and timestamps. No trade recommendations generated.</small></section>
<section id="research" class="panel"><div class="row"><h2>Quantitative Research Lab {{lab.version|default("—")}}</h2><span class="tag">OUT-OF-SAMPLE / SIMULATION</span></div><p>{{lab.status}} · progress {{lab.progress}}/5 · completed batch {{lab.updated or 'Waiting'}}</p><p class="muted">{{lab.note}}</p>{% if lab.url %}<a href="{{lab.url}}">Open standalone Research Lab →</a>{% endif %} {% if research_url %}<a href="{{research_url}}">Open legacy V3 research →</a>{% endif %}<div class="scroll"><table><tr><th>Coin</th><th>Window</th><th>Selected parameters</th><th>Exposure %</th><th>Scaled benchmark %</th><th>Test return %</th><th>Benchmark %</th><th>Drawdown %</th><th>Trades</th><th>Win %</th><th>Bootstrap return p05 %</th><th>Bootstrap DD p95 %</th><th>Status</th></tr>{% for r in lab.rows %}<tr><td>{{r.coin}}</td><td>{{r.window}}</td><td>{{r.candidate}}</td><td>{{num(r.exposure)}}</td><td>{{num(r.scaled)}}</td><td>{{num(r.ret)}}</td><td>{{num(r.benchmark)}}</td><td>{{num(r.dd)}}</td><td>{{r.trades if r.trades is not none else '—'}}</td><td>{{num(100*r.wins/r.trades) if r.trades and r.wins is not none else '—'}}</td><td>{{num(r.p05)}}</td><td>{{num(r.dd95)}}</td><td>{{r.status}}</td></tr>{% else %}<tr><td colspan="13">Awaiting research results</td></tr>{% endfor %}</table></div>{% for coin,error in lab.errors.items() %}<p class="yellow">{{coin}}: {{error}}</p>{% endfor %}<p class="muted">Independent test windows, ranked by return, not combined portfolio performance. Bootstrap conditional on observed returns. Profit factor not supplied by Lab. No automatic promotion or allocation changes.</p></section>
<section id="regimes" class="panel"><div class="row"><h2>Market regime intelligence</h2><span class="tag">RESEARCH ONLY</span></div>{% if regime.ready %}<div class="grid">{% for label,value in [('Completed V7 windows',regime.count),('Active positive / active windows',regime.positive|string ~ ' / ' ~ regime.active|string),('Cash selections',regime.cash),('Positive final / final windows',regime.holdout_positive|string ~ ' / ' ~ regime.holdouts|string)] %}<div class="panel"><small>{{label}}</small><div class="metric">{{value}}</div></div>{% endfor %}</div><p>{{regime.negative_tail}} active windows have negative bootstrap fifth-percentile returns.</p><h2>Historical entry-regime rankings</h2><div class="scroll"><table><tr><th>Entry regime</th><th>Selected candidate</th><th>Trade P/L $ sum</th><th>Trades</th><th>Windows</th><th>Evidence</th></tr>{% for g in regime.rankings %}<tr><td>{{g.regime}}</td><td>{{g.candidate}}</td><td class="{{'green' if g.pnl>0 else 'red'}}">{{num(g.pnl)}}</td><td>{{g.trades}}</td><td>{{g.windows}}</td><td>{{g.assessment}}</td></tr>{% else %}<tr><td colspan="6">No active regime trades reported</td></tr>{% endfor %}</table></div>{% else %}<p class="yellow">Awaiting fresh completed V7 research. Legacy results are not used for regime rankings.</p>{% endif %}<p><strong>Capital preservation:</strong> Keep existing simulated allocations. No automatic promotion, orders or configuration changes.</p><small>Rankings sum realized trade P/L across independent selected test windows and coins; not portfolio returns or a head-to-head comparison of all 73 candidates. Entry regime is historical, not the current V3 classification. Sample thresholds are descriptive, not confidence probabilities. Final windows are not permanently untouched across daily cycles. Scaled benchmark is approximate.</small></section><section id="reports" class="panel"><h2>Daily performance / UTC</h2><div class="scroll"><table><tr><th>Date</th><th>First observation</th><th>Last observation</th><th>Change USD</th></tr>{% for day in history.days %}<tr><td>{{day.day}}</td><td>{{'%.2f'|format(day.first)}}</td><td>{{'%.2f'|format(day.last)}}</td><td>{{'%+.2f'|format(day.last-day.first)}}</td></tr>{% else %}<tr><td colspan="4">Awaiting complete observations</td></tr>{% endfor %}</table></div><small>Observed changes, not full-day returns.</small></section>
<section id="agents" class="panel"><div class="row"><h2>Autonomous intelligence center</h2><span class="tag">READ-ONLY / RULE-BASED</span></div><p class="muted">Seven scheduled analytical modules. No LLM calls, live orders or automatic allocation changes. Reports reflect their individual evaluation times.</p><div class="grid">{% for a in agents.latest %}<div class="panel"><small>{{a.agent}}</small><h3 class="{{'yellow' if a.stale or a.status in ['Review','Incomplete data'] else 'green'}}">{{a.status}}</h3><p>{{a.message}}</p><small>{{a.time}}{% if a.stale %} · OVERDUE{% endif %}</small></div>{% else %}<p>Waiting for first agent evaluation.</p>{% endfor %}</div><h2 style="margin-top:24px">Strategy evidence</h2><div class="scroll"><table><tr><th>Engine</th><th>Strategy</th><th>Closed trades</th><th>Realized $</th><th>Sample progress</th><th>Assessment</th></tr>{% for v in agents.scores %}<tr><td>{{v.engine}}</td><td>{{v.name}}</td><td>{{v.trades}}</td><td>{{'%.2f'|format(v.realized)}}</td><td>{{v.evidence}}%<div class="bar"><i style="width:{{v.evidence}}%"></i></div></td><td>{{v.assessment}}</td></tr>{% endfor %}</table></div><small>Progress toward 30 closed trades, not a profitability or confidence score.</small><h2 style="margin-top:24px">Decision history</h2><div class="scroll"><table><tr><th>UTC</th><th>Agent</th><th>Status</th><th>Finding</th></tr>{% for a in agents.logs %}<tr><td>{{a.time}}</td><td>{{a.agent}}</td><td>{{a.status}}</td><td style="white-space:normal">{{a.message}}</td></tr>{% endfor %}</table></div><small>Latest 40 evaluations · retained 90 days.</small><p class="yellow">{{agent_error}}</p></section><section id="health" class="panel"><h2>System diagnostics</h2>{% for e in d.engines %}<p>{{e.id}} · {{e.status}} · {{e.updated or 'Unknown timestamp'}} {{e.error}}</p>{% endfor %}<p class="yellow">{{collector_error}}</p><small>60-second collection · 90-day retention · scan timestamps do not verify candle freshness · paper trading only.</small></section></main>
<script>const series={{history.raw|tojson}};let selected='TOTAL',hover=null;const canvas=document.getElementById('chart');function choose(e,b){selected=e;hover=null;document.querySelectorAll('#controls button').forEach(x=>x.classList.toggle('active',x===b));draw()}function draw(){const w=canvas.clientWidth,h=260,r=devicePixelRatio||1;canvas.width=w*r;canvas.height=h*r;const c=canvas.getContext('2d');c.scale(r,r);const a=series[selected]||[];const info=document.getElementById('chartinfo');info.textContent=a.length+' observed samples';if(!a.length)return;const values=a.map(x=>x[1]),lo=Math.min(...values),hi=Math.max(...values),pad=Math.max(.01,(hi-lo)*.1),min=lo-pad,max=hi+pad;const left=65,right=w-15,top=15,bottom=h-30;const t0=a[0][0],span=Math.max(1,a[a.length-1][0]-t0);const X=t=>left+(t-t0)/span*(right-left),Y=v=>bottom-(v-min)/(max-min)*(bottom-top);c.font='11px system-ui';for(let i=0;i<5;i++){let v=min+(max-min)*i/4,y=Y(v);c.strokeStyle='#29394c';c.beginPath();c.moveTo(left,y);c.lineTo(right,y);c.stroke();c.fillStyle='#91a4bc';c.fillText('$'+v.toFixed(2),2,y+4)}c.strokeStyle='#36e5a0';c.lineWidth=2;c.beginPath();a.forEach((p,i)=>{if(!i||p[0]-a[i-1][0]>2)c.moveTo(X(p[0]),Y(p[1]));else c.lineTo(X(p[0]),Y(p[1]))});c.stroke();if(a.length===1){c.fillStyle='#36e5a0';c.beginPath();c.arc(X(t0),Y(a[0][1]),4,0,7);c.fill()}if(hover!==null){let target=t0+(hover-left)/(right-left)*span;let p=a.reduce((best,x)=>Math.abs(x[0]-target)<Math.abs(best[0]-target)?x:best,a[0]);c.strokeStyle='#91a4bc';c.beginPath();c.moveTo(X(p[0]),top);c.lineTo(X(p[0]),bottom);c.stroke();info.textContent=new Date(p[0]*60000).toISOString().slice(0,16).replace('T',' ')+' UTC · $'+p[1].toFixed(2)}}canvas.addEventListener('mousemove',e=>{hover=e.clientX-canvas.getBoundingClientRect().left;draw()});canvas.addEventListener('mouseleave',()=>{hover=null;draw()});window.addEventListener('resize',draw);draw();</script></body></html>
"""

DATA = os.getenv("DATA_DIR", "/data")
os.makedirs(DATA, exist_ok=True)
DB = os.path.join(DATA, "master_history.sqlite3")
LOCK = threading.Lock()
LATEST = None
COLLECTOR_ERROR = ""
AGENT_ERROR = ""

def connect_db():
    c = sqlite3.connect(DB, timeout=10)
    c.row_factory = sqlite3.Row
    return c

with connect_db() as c:
    c.execute("CREATE TABLE IF NOT EXISTS samples (minute INTEGER, engine TEXT, equity REAL, PRIMARY KEY(minute,engine))")

with connect_db() as c:
    c.execute("CREATE TABLE IF NOT EXISTS agent_reports (agent TEXT, ts INTEGER, status TEXT, message TEXT, payload TEXT, PRIMARY KEY(agent,ts))")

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
    global LATEST, COLLECTOR_ERROR, AGENT_ERROR
    while True:
        start = time.monotonic()
        try:
            d = collect()
            with LOCK:
                LATEST = d
            record(d)
            COLLECTOR_ERROR = ''
            try:
                run_agents(d)
                AGENT_ERROR = ''
            except Exception as exc:
                AGENT_ERROR = 'Agent evaluation error: ' + type(exc).__name__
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
    h['raw']={e:[[r['minute'],r['equity']] for r in rows if r['engine']==e] for e in ('TOTAL','V1','V2','V3')}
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
    return render_template_string(PAGE,d=data,research_url=v3_url+'/research' if v3_url.startswith('https://') else '',history=history(),collector_error=COLLECTOR_ERROR,intel=intelligence(data),agents=agent_view(),agent_error=AGENT_ERROR,lab=lab_snapshot(),regime=regime_review(lab_snapshot()))

# Existing Dockerfile uses one Gunicorn worker, without preload.
if os.getenv('MASTER_DISABLE_COLLECTOR') != '1':
    threading.Thread(target=worker,daemon=True,name='master-collector').start()
    threading.Thread(target=lab_worker,daemon=True,name='research-sync').start()

if __name__ == '__main__':
    app.run(host='0.0.0.0',port=int(os.getenv('PORT',8080)),use_reloader=False)
