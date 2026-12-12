"""Read-only OANDA practice paper simulator. No broker order methods."""
import os, json, time, math, datetime as dt, urllib.request, urllib.parse, threading, secrets, base64, copy
from pathlib import Path
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from paper_indicators import calc
UTC=dt.timezone.utc; AEST=dt.timezone(dt.timedelta(hours=10)); PIP=.0001
WINDOWS=((4,8),(12,16),(20,22)); RISK=.02; CAPITAL=3000.; MAX_SPREAD=3.; MAX_AGE=60
HOST='https://api-fxpractice.oanda.com'; LOCK=threading.RLock()
def timestamp(s): return dt.datetime.fromisoformat(s.replace('Z','+00:00')).timestamp()
def day(t): return dt.datetime.fromtimestamp(t,AEST).date().isoformat()
def allowed(t): return any(a<=dt.datetime.fromtimestamp(t,AEST).hour<b for a,b in WINDOWS)
def fresh_state(): return dict(balance=CAPITAL,position=None,trades=[],last_signal=0,day='',day_start=CAPITAL,paused=False,last_quote=0,gaps=0)
def get(path,params=None):
    if not (path=='/v3/instruments/AUD_USD/candles' or path==f'/v3/accounts/{ACCOUNT}/pricing'): raise ValueError('Read-only path restriction')
    req=urllib.request.Request(HOST+path+('?'+urllib.parse.urlencode(params) if params else ''),headers={'Authorization':'Bearer '+TOKEN},method='GET')
    with urllib.request.urlopen(req,timeout=12) as r: return json.load(r)
def signal(now):
    data=get('/v3/instruments/AUD_USD/candles',dict(price='M',granularity='M30',count=500))
    cs=[dict(t=int(timestamp(x['time'])*1000),complete=True,**{k:float(v) for k,v in x['mid'].items()}) for x in data['candles'] if x['complete']]
    if len(cs)<100: raise ValueError('Insufficient warm-up')
    a=calc(cs,30)[0][-1]; return a['t']/1000+1800,a['new']
def quote():
    p=get(f'/v3/accounts/{ACCOUNT}/pricing',dict(instruments='AUD_USD'))['prices'][0]
    if p['instrument']!='AUD_USD' or not p.get('tradeable',False): raise ValueError('Market not tradeable')
    t=timestamp(p['time']); b=float(p['bids'][0]['price']); a=float(p['asks'][0]['price'])
    if not (0<b<=a and math.isfinite(a) and -5<=time.time()-t<=MAX_AGE): raise ValueError('Stale or invalid quote')
    return t,b,a
def step(s,t,b,a,sig=None):
    """Single quote transition; bid/ask fills, no additional fixed spread."""
    if t<=s['last_quote']: return
    if s['last_quote'] and t-s['last_quote']>120: s['gaps']+=1
    s['last_quote']=t
    if day(t)!=s['day']: s['day']=day(t); s['day_start']=s['balance']
    p=s['position']
    if p:
        side=p['side']; px=b if side==1 else a; gain=side*(px-p['entry'])/PIP
        reason='stop' if side*(px-p['stop'])<=0 else 'target' if gain>=70 else 'timeout' if t-p['time']>=48*3600 else None
        if reason:
            pnl=side*(px-p['entry'])*p['units']/((a+b)/2); s['balance']+=pnl
            s['trades'].append(dict(**p,exit=px,exit_time=t,pnl=pnl,balance=s['balance'],reason=reason)); s['position']=None
        else:
            p['best']=max(p['best'],gain)
            if p['best']>=35: p['stop']=p['entry']+side*max(side*(p['stop']-p['entry'])/PIP,p['best']-17.5)*PIP
        # Never reenter on same quote. Consume any signal while occupied.
        if sig: s['last_signal']=max(s['last_signal'],sig[0])
        return
    if not sig or sig[0]<=s['last_signal']: return
    close,flags=sig; s['last_signal']=close
    if s['paused'] or not 0<=t-close<=90 or not allowed(t) or sum(flags)!=1 or (a-b)/PIP>MAX_SPREAD or s['balance']<=0 or s['balance']<=.96*s['day_start']: return
    side=1 if flags[0] else -1; entry=a if side==1 else b
    units=math.floor(min(s['balance']*30,s['balance']*RISK*((a+b)/2)/(35*PIP))/1000)*1000
    if units<1000:return
    s['position']=dict(side=side,entry=entry,units=units,time=t,stop=entry-side*35*PIP,best=0,signal=close)
def save(s):
    tmp=STATE.with_suffix('.tmp'); tmp.write_text(json.dumps(s,allow_nan=False)); os.chmod(tmp,0o600); tmp.replace(STATE)
def run():
    global STATUS
    next_signal=0; sig=None
    while True:
        try:
            t,b,a=quote(); now=time.time()
            if now>=next_signal:
                try: sig=signal(now); next_signal=now+15
                except Exception: sig=None; next_signal=now+15
            with LOCK:
                candidate=copy.deepcopy(S); step(candidate,t,b,a,sig); save(candidate); S.update(candidate); STATUS='Quote received; simulation only'
        except Exception as e:
            with LOCK: STATUS='Paused: '+type(e).__name__+' (feed or storage unavailable)'
        time.sleep(15)
class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args): pass
    def do_GET(self):
        if self.path=='/health': self.send_response(200); self.end_headers(); self.wfile.write(b'paper-only service'); return
        if self.path!='/paper': self.send_error(404); return
        expected='Basic '+base64.b64encode(('fx:'+PASSWORD).encode()).decode()
        if not secrets.compare_digest(self.headers.get('Authorization',''),expected):
            self.send_response(401); self.send_header('WWW-Authenticate','Basic realm="Paper simulator"'); self.end_headers(); return
        with LOCK: data=dict(mode='paper',status=STATUS,**S)
        self.send_response(200); self.send_header('Content-Type','application/json'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(json.dumps(data).encode())
if __name__=='__main__':
    TOKEN=os.environ['OANDA_TOKEN']; ACCOUNT=os.environ['OANDA_ACCOUNT_ID']; PASSWORD=os.environ['PAPER_PASSWORD']; STATE=Path(os.getenv('PAPER_STATE','paper_state.json'))
    if os.getenv('OANDA_ENV','practice')!='practice' or os.getenv('BOT_MODE','paper')!='paper': raise SystemExit('Only practice paper mode supported')
    if len(PASSWORD)<16 or not ACCOUNT.replace('-','').isdigit(): raise SystemExit('Check password length and account ID')
    STATE.parent.mkdir(parents=True,exist_ok=True)
    S=json.loads(STATE.read_text()) if STATE.exists() else fresh_state(); S['paused']=os.getenv('PAPER_PAUSED','0')=='1'; STATUS='Starting'; save(S)
    threading.Thread(target=run,daemon=True).start(); ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()
