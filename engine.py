import os,json,time,urllib.request,datetime,math,statistics,threading
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
frames={'30m':'M30','1H':'H1','2H':'H2','4H':'H4'}
lock=threading.Lock(); snapshot=None; error='Waiting for provider'; history=[]; seen=set()
def candles(gran):
    host='api-fxpractice.oanda.com' if os.getenv('OANDA_ENV','practice')=='practice' else 'api-fxtrade.oanda.com'
    req=urllib.request.Request(f'https://{host}/v3/instruments/AUD_USD/candles?price=M&granularity={gran}&count=500',headers={'Authorization':'Bearer '+os.environ['OANDA_TOKEN']})
    with urllib.request.urlopen(req,timeout=12) as r: data=json.load(r)
    return [dict(t=int(datetime.datetime.fromisoformat(x['time'][:26]+'+00:00').timestamp()*1000),complete=x['complete'],**{k:float(v) for k,v in x['mid'].items()}) for x in data['candles']]
def calc(cs,minutes):
    closes=[]; rs=[]; raw=[]; ks=[]; mids=[]; fs=[]; ranges=[]; ag=al=atr=None; fi=f=0; e50=e200=None; last=[[None]*3 for _ in range(2)]; prev=[False,False]; stamps=[None,None]; out=[]; events=[]
    for i,c in enumerate(cs):
        p=c['c']; old=closes[-1] if closes else p; closes.append(p); mids.append((c['h']+c['l'])/2); tr=max(c['h']-c['l'],abs(c['h']-old),abs(c['l']-old)); ranges.append(tr)
        if i==13: atr=sum(ranges)/14
        elif i>13: atr=(atr*13+tr)/14
        e50=p if e50 is None else e50+(p-e50)*2/51; e200=p if e200 is None else e200+(p-e200)*2/201
        if i==14:
            ds=[b-a for a,b in zip(closes,closes[1:])]; ag=sum(max(d,0) for d in ds)/14; al=sum(max(-d,0) for d in ds)/14
        elif i>14: ag=(ag*13+max(p-old,0))/14; al=(al*13+max(old-p,0))/14
        if ag is not None: rs.append(100 if al==0 else 100-100/(1+ag/al))
        if len(rs)>=14:
            lo,hi=min(rs[-14:]),max(rs[-14:]); raw.append(100*(rs[-1]-lo)/(hi-lo) if hi!=lo else 0)
        if len(raw)>=3: ks.append(sum(raw[-3:])/3)
        k=ks[-1] if ks else None; d=sum(ks[-3:])/3 if len(ks)>=3 else None
        lo,hi=min(mids[-9:]),max(mids[-9:]); fi=max(-.999,min(.999,.33*(2*((mids[-1]-lo)/(hi-lo)-.5) if hi!=lo else 0)+.67*fi)); trigger=f; f=.5*math.log((1+fi)/(1-fi))+.5*f; fs.append(f)
        basis=statistics.mean(closes[-20:]) if i>=19 else None; sd=statistics.pstdev(closes[-20:]) if i>=19 else None; upper=basis+2*sd if basis is not None else None; lower=basis-2*sd if basis is not None else None
        hits=[[d is not None and k<=20 and d<=20,min(f,trigger)<=-1.5,lower is not None and c['l']<=lower],[d is not None and k>=80 and d>=80,max(f,trigger)>=1.5,upper is not None and c['h']>=upper]]
        setup=[]; new=[]
        for j in range(2):
            for z in range(3):
                if hits[j][z]: last[j][z]=i
            v=i>=40 and all(x is not None and i-x<=4 for x in last[j]); setup.append(v); new.append(v and not prev[j]); prev[j]=v
            if new[j] and c['complete']:
                stamps[j]=c['t']+minutes*60000; events.append(dict(time=stamps[j],side=['BUY','SELL'][j],price=p))
        out.append(dict(**c,k=k,d=d,fisher=f,trigger=trigger,upper=upper,lower=lower,basis=basis,setup=setup,new=new,lastBuy=stamps[0],lastSell=stamps[1],atrPips=atr*10000 if atr else None,trendUp=e50>e200,trendDown=e50<e200,reversalBuy=f>trigger and lower is not None and p>lower,reversalSell=f<trigger and upper is not None and p<upper))
    return out,events

def refresh():
    global snapshot,error
    while True:
        try:
            rows=[]; charts={}; alerts=[]
            for tf,gran in frames.items():
                minutes={'30m':30,'1H':60,'2H':120,'4H':240}[tf]; series,events=calc(candles(gran),minutes); closed=[c for c in series if c['complete']]; a=closed[-1]; b=series[-1]; live=not b['complete']; row=dict(tf=tf,earlyBuy=live and b['new'][0],earlySell=live and b['new'][1],confirmedBuy=a['setup'][0],confirmedSell=a['setup'][1],lastBuy=a['lastBuy'],lastSell=a['lastSell'],atrPips=a['atrPips'],trendUp=a['trendUp'],trendDown=a['trendDown'],reversalBuy=a['reversalBuy'],reversalSell=a['reversalSell'],entryBuy=False,entrySell=False,k=b['k'],d=b['d'],fisher=b['fisher']); rows.append(row); charts[tf]=series[-120:]; alerts.extend(dict(tf=tf,**e) for e in events)
            result=dict(updated=int(time.time()*1000),symbol='OANDA AUD/USD midpoint',rows=rows,charts=charts,alerts=sorted(alerts,key=lambda x:x['time'],reverse=True)[:100]);
            with lock: snapshot=result; error=''
        except Exception as e:
            with lock: error=type(e).__name__+' — provider unavailable or configuration missing'
        time.sleep(15)
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        if self.path.split('?')[0]!='/snapshot': self.send_error(404); return
        with lock: data=snapshot if not error else {'error':error}
        self.send_response(200 if 'rows' in data else 503); self.send_header('Content-Type','application/json'); self.send_header('Access-Control-Allow-Origin',os.getenv('DASHBOARD_ORIGIN','https://striker6rv.github.io')); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(json.dumps(data,allow_nan=False).encode())
if __name__=='__main__':
    threading.Thread(target=refresh,daemon=True).start(); ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()
