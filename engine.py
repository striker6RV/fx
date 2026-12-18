import ig_check
import re,html,email.utils,xml.etree.ElementTree as ET
import os,json,time,urllib.request,datetime,math,statistics,threading,csv,io,hmac,base64,calendar,urllib.parse
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
frames={'30m':'M30','1H':'H1','2H':'H2','4H':'H4'}
lock=threading.Lock(); snapshot=None; error='Waiting for provider'; history=[]; seen=set()
def candles(gran,count=500,bounds=None):
    host='api-fxpractice.oanda.com' if os.getenv('OANDA_ENV','practice')=='practice' else 'api-fxtrade.oanda.com'
    params=dict(price='M',granularity=gran)
    params.update(bounds if bounds else dict(count=count))
    req=urllib.request.Request(f'https://{host}/v3/instruments/AUD_USD/candles?'+urllib.parse.urlencode(params),headers={'Authorization':'Bearer '+os.environ['OANDA_TOKEN']})
    with urllib.request.urlopen(req,timeout=12) as r: data=json.load(r)
    return [dict(t=int(datetime.datetime.fromisoformat(x['time'][:26]+'+00:00').timestamp()*1000),complete=x['complete'],**{k:float(v) for k,v in x['mid'].items()}) for x in data['candles']]
def calc(cs,minutes,lookback=4):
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
            v=i>=40 and all(x is not None and i-x<=lookback for x in last[j]); setup.append(v); new.append(v and not prev[j]); prev[j]=v
            if new[j] and c['complete']:
                stamps[j]=c['t']+minutes*60000; events.append(dict(time=stamps[j],side=['BUY','SELL'][j],price=p))
        out.append(dict(**c,k=k,d=d,fisher=f,trigger=trigger,upper=upper,lower=lower,basis=basis,setup=setup,new=new,lastBuy=stamps[0],lastSell=stamps[1],atrPips=atr*10000 if atr else None,trendUp=e50>e200,trendDown=e50<e200,reversalBuy=f>trigger and lower is not None and p>lower,reversalSell=f<trigger and upper is not None and p<upper))
    return out,events

# Historical replay only; never sends orders. Rolling reference portfolio.
replay_cache=None; replay_at=0
def strategy_replay(events,bars,restrict_windows=True):
    balance=3000.; pos=None; rows=[]; i=0; day=None; day_start=balance; pip=.0001; half=pip
    events=sorted(events,key=lambda e:e['time']); bars=sorted((b for b in bars if b['complete']),key=lambda b:b['t'])
    def finish(px,t,reason):
        nonlocal balance,pos
        r=pos['row']; mid=px+pos['side']*half; pnl=pos['side']*(px-pos['entry'])*pos['units']/mid; balance+=pnl
        r.update(status='Closed',exit=px,exitTime=t,reason=reason,pnl=round(pnl,2),pips=round(pos['side']*(px-pos['entry'])/pip,1),balance=round(balance,2)); pos=None
    for b in bars:
        t=b['t']; local=datetime.datetime.fromtimestamp(t/1000,datetime.timezone(datetime.timedelta(hours=10))); d=local.date()
        if d!=day: day=d; day_start=balance
        while i<len(events) and events[i]['time']<=t:
            e=events[i]; i+=1; r=dict(**e,status='Skipped'); rows.append(r)
            if t!=e['time']: r['reason']='No exact next candle'; continue
            if restrict_windows and not any(a<=local.hour<z for a,z in ((4,8),(12,16),(20,22))): r['reason']='Outside entry windows'; continue
            if pos: r['reason']='Position already open'; continue
            if balance<=.96*day_start: r['reason']='Daily loss limit'; continue
            if any(x['time']==e['time'] and x['side']!=e['side'] for x in events): r['reason']='Conflicting signal'; continue
            side=1 if e['side']=='BUY' else -1; entry=b['o']+side*half; units=int(min(balance*30,balance*.02*b['o']/(35*pip))//1000)*1000
            if units<1000: r['reason']='Insufficient capital'; continue
            r.update(status='Open',entry=entry,units=units,entryTime=t); pos=dict(row=r,side=side,entry=entry,units=units,t=t,stop=entry-side*35*pip,target=entry+side*70*pip,best=0.)
        if not pos: continue
        side=pos['side']; op=b['o']-side*half; worst=(b['l'] if side==1 else b['h'])-side*half; best=(b['h'] if side==1 else b['l'])-side*half
        if side*(op-pos['stop'])<=0: finish(op,t,'Stop / gap')
        elif side*(op-pos['target'])>=0: finish(op,t,'Target / gap')
        elif t-pos['t']>=48*3600000: finish(op,t,'48h timeout')
        elif side*(worst-pos['stop'])<=0: finish(pos['stop'],t+300000,'Stop / trailing')
        elif side*(best-pos['target'])>=0: finish(pos['target'],t+300000,'Target')
        else:
            pos['best']=max(pos['best'],side*(best-pos['entry'])/pip)
            if pos['best']>=35: pos['stop']=pos['entry']+side*max(side*(pos['stop']-pos['entry'])/pip,pos['best']-17.5)*pip
    if pos:
        px=bars[-1]['c']-pos['side']*half; r=pos['row']; r.update(pnl=round(pos['side']*(px-pos['entry'])*pos['units']/bars[-1]['c'],2),pips=round(pos['side']*(px-pos['entry'])/pip,1),reason='Unrealised at last completed M5')
    for e in events[i:]: rows.append(dict(**e,status='Pending',reason='Awaiting next completed M5 candle'))
    return rows

# Cache 90 calendar days of M5 candles; initial backfill is paginated.
HISTORY_DAYS=90
m30_cache=None; m30_at=0
def rolling_m30():
    global m30_cache,m30_at
    now=time.monotonic()
    if m30_cache is None or now-m30_at>=60:
        fresh=candles('M30',5000 if m30_cache is None or now-m30_at>86400 else 100)
        merged={b['t']:b for b in (m30_cache or [])+fresh}
        m30_cache=sorted(merged.values(),key=lambda b:b['t'])[-5000:]; m30_at=now
    return m30_cache

def replay_bars():
    global replay_cache,replay_at
    now=time.monotonic()
    if replay_cache is None or now-replay_at>=60:
        end=datetime.datetime.now(datetime.timezone.utc)
        start=end-datetime.timedelta(days=HISTORY_DAYS)
        if replay_cache is None or now-replay_at>86400:
            fresh=[]; cursor=start
            while cursor<end:
                stop=min(cursor+datetime.timedelta(days=14),end)
                fresh.extend(candles('M5',bounds={'from':cursor.isoformat(),'to':stop.isoformat()}))
                cursor=stop
            merged={b['t']:b for b in fresh}
        else:
            fresh=candles('M5',500)
            merged={b['t']:b for b in replay_cache+fresh}
        replay_cache=sorted((b for b in merged.values() if b['t']>=int(start.timestamp()*1000) and b['complete']),key=lambda b:b['t'])
        replay_at=now
    if not replay_cache: raise ValueError('No completed M5 candles')
    return replay_cache

def summarize(rows):
    closed=[r for r in rows if r['status']=='Closed']
    pnl=round(sum(r['pnl'] for r in closed),2)
    balance=closed[-1]['balance'] if closed else 3000.
    return dict(closed=len(closed),wins=sum(r['pnl']>0 for r in closed),pnl=round(balance-3000,2),balance=balance,skipped=sum(r['status']=='Skipped' for r in rows),outside=sum(r.get('reason')=='Outside entry windows' for r in rows),open=sum(r['status']=='Open' for r in rows))

def compare_windows(events,bars,signal_start):
    first=max(bars[0]['t'],signal_start)
    end=bars[-1]['t']+300000
    if first>=end: raise ValueError('No overlapping history')
    bars=[b for b in bars if b['t']>=first]
    events=[e for e in events if first<=e['time']]
    selected=strategy_replay(events,bars,True)
    unrestricted=strategy_replay(events,bars,False)
    return selected,dict(coverageStart=first,coverageEnd=end,restricted=summarize(selected),unrestricted=summarize(unrestricted),outcomes=unrestricted)

# StrategyAI: Strategy A research rules. Read-only, no broker orders.
def strategy_ai_signals(raw):
    # Same EWMA seed, stochastic window and recursive Fisher as research engine.
    cs=[c for c in raw if c['complete']]; chart,_=calc(cs,30,2)
    rs=[]; rawk=[]; kval=[]; mids=[]; closes=[]; ag=al=None; v=f=0.; prev=[False,False]; hits_history=[]; events=[]
    for i,c in enumerate(cs):
        p=c['c']; closes.append(p); mids.append((c['h']+c['l'])/2)
        if i:
            delta=p-closes[-2]; g=max(delta,0); l=max(-delta,0)
            ag=g if ag is None else (13*ag+g)/14; al=l if al is None else (13*al+l)/14
        r=(100-100/(1+ag/al) if al else (100. if ag else None)) if i>=14 else None
        rs.append(r); w=rs[-14:]; k0=None
        if len(w)==14 and all(x is not None for x in w) and max(w)>min(w): k0=100*(r-min(w))/(max(w)-min(w))
        rawk.append(k0); w=rawk[-3:]; k=sum(w)/3 if len(w)==3 and all(x is not None for x in w) else None
        kval.append(k); w=kval[-3:]; d=sum(w)/3 if len(w)==3 and all(x is not None for x in w) else None
        lo,hi=min(mids[-9:]),max(mids[-9:]); norm=2*(mids[-1]-lo)/(hi-lo)-1 if hi>lo else 0.; v=max(-.999,min(.999,.33*norm+.67*v)); old=f; f=.5*math.log((1+v)/(1-v))+.5*f
        upper=chart[i]['upper']; lower=chart[i]['lower']
        hits=[[d is not None and k<=20 and d<=20,i>0 and min(f,old)<=-1.5,lower is not None and c['l']<=lower],[d is not None and k>=80 and d>=80,max(f,old)>=1.5,upper is not None and c['h']>=upper]]
        hits_history.append(hits); recent=[[any(x[j][z] for x in hits_history[-3:]) for z in range(3)] for j in range(2)]
        setup=[all(x) for x in recent]; new=[setup[j] and not prev[j] for j in range(2)]; prev=setup
        signal=new[1] and not new[0]; chart[i].update(k=k,d=d,fisher=f,trigger=old,setup=[False,setup[1]],new=[False,signal],aiHits=recent[1]);
        if i>=40 and signal: events.append(dict(time=c['t']+1800000,side='SELL',price=p,tf='30m'))
        if i<40: chart[i]['new']=[False,False]
    return chart,events

def strategy_ai_replay(events,bars,signal_start=None):
    bars=sorted((b for b in bars if b['complete']),key=lambda b:b['t']); rows=[]; balance=3000.; peak=balance; dd=0.; pos=None; i=0; half=.0001; last_exit=None
    if not bars: raise ValueError('No completed M5 candles')
    events=sorted(events,key=lambda e:e['time']); first=max(bars[0]['t'],signal_start if signal_start is not None else bars[0]['t']); end=bars[-1]['t']+300000
    if first>=end: raise ValueError('No overlapping replay coverage')
    def finish(px,t,reason):
        nonlocal balance,pos,peak,dd,last_exit
        pnl=pos['units']*(pos['entry']-px)/px; balance+=pnl; peak=max(peak,balance); dd=max(dd,1-balance/peak); last_exit=t
        pos['row'].update(status='Closed',exit=px,exitTime=t,reason=reason,pnl=round(pnl,2),pips=round((pos['entry']-px)*10000,1),balance=round(balance,2)); pos=None
    for b in bars:
        t=b['t']
        while i<len(events) and events[i]['time']<=t:
            e=events[i]; i+=1; r=dict(**e,status='Skipped'); rows.append(r)
            if e['time']<first: r['reason']='Before replay coverage'; continue
            if e['time']!=t: r['reason']='No exact M5 entry candle'; continue
            if pos: r['reason']='Position already open'; continue
            entry=b['o']-half; units=math.floor(min(balance*ig_check.STRATEGY_AI_RISK*entry/.005,balance*30)/1000)*1000
            if units<1000: r['reason']='Insufficient capital'; continue
            r.update(status='Open',entry=entry,entryTime=t,units=units,stop=entry+.005,target=entry-.0075,openingBalance=round(balance,2)); pos=dict(row=r,entry=entry,units=units,t=t,stop=entry+.005,target=entry-.0075)
        if pos:
            op=b['o']+half; hi=b['h']+half; lo=b['l']+half
            if op>=pos['stop']: finish(op,t,'Stop / gap')
            elif op<=pos['target']: finish(pos['target'],t,'Target / gap')
            elif t-pos['t']>=48*3600000: finish(op,t,'48h timeout')
            elif hi>=pos['stop']: finish(pos['stop'],t+300000,'Stop')
            elif lo<=pos['target']: finish(pos['target'],t+300000,'Target')
    if pos:
        px=bars[-1]['c']+half; pos['row'].update(pnl=round(pos['units']*(pos['entry']-px)/px,2),pips=round((pos['entry']-px)*10000,1),reason='Unrealised at last completed M5')
    for e in events[i:]: rows.append(dict(**e,status='Pending',reason='Awaiting completed M5 entry candle'))
    closed=[r for r in rows if r['status']=='Closed']; wins=sum(r['pnl']>0 for r in closed)
    return dict(riskPct=ig_check.STRATEGY_AI_RISK*100,outcomes=rows,balance=round(balance,2),closed=len(closed),wins=wins,drawdown=dd,coverageStart=first,coverageEnd=end,openPosition=pos['row'] if pos else None)


# Public headline feeds; deterministic, conservative fundamental context, not a signal.
news_lock=threading.Lock(); news_snapshot=None
NEWS_FEEDS={
    'Market news (AU)': 'https://news.google.com/rss/search?q='+urllib.parse.quote('(RBA OR Australia inflation OR Australian jobs OR China stimulus OR iron ore) when:7d')+'&hl=en-AU&gl=AU&ceid=AU:en',
    'Market news (US)': 'https://news.google.com/rss/search?q='+urllib.parse.quote('(Federal Reserve OR US inflation OR US payrolls OR US jobs OR risk aversion) when:7d')+'&hl=en-US&gl=US&ceid=US:en',
    'Federal Reserve': 'https://www.federalreserve.gov/feeds/press_monetary.xml',
    'RBA': 'https://www.rba.gov.au/rss/rss-cb-media-releases.xml'
}
# Signs are relative to AUD/USD. Only clear policy/macro wording qualifies.
RULES=[
 ('RBA policy',1,r'(?:rba|reserve bank of australia|australian central bank).{0,55}(?:hawkish|rais(?:e|es|ed|ing) (?:interest |cash )?rates?|rate hike|higher for longer)'),
 ('RBA policy',-1,r'(?:rba|reserve bank of australia|australian central bank).{0,55}(?:dovish|cut(?:s|ting)? (?:interest |cash )?rates?|rate cut)'),
 ('Fed policy',-1,r'(?:fed(?:eral reserve)?|fomc).{0,55}(?:hawkish|rais(?:e|es|ed|ing) (?:interest )?rates?|rate hike|higher for longer)'),
 ('Fed policy',1,r'(?:fed(?:eral reserve)?|fomc).{0,55}(?:dovish|cut(?:s|ting)? (?:interest )?rates?|rate cut)'),
 ('Australia data',1,r'(?:australia(?:n)?|aussie).{0,55}(?:inflation|jobs|employment|gdp).{0,35}(?:beats? (?:forecasts?|expectations)|stronger than expected|above expectations)'),
 ('Australia data',-1,r'(?:australia(?:n)?|aussie).{0,55}(?:inflation|jobs|employment|gdp).{0,35}(?:misses? (?:forecasts?|expectations)|weaker than expected|below expectations)'),
 ('US data',-1,r'(?:\bus\b|u\.s\.).{0,55}(?:inflation|jobs|employment|payrolls|gdp).{0,35}(?:beats? (?:forecasts?|expectations)|stronger than expected|above expectations)'),
 ('US data',1,r'(?:\bus\b|u\.s\.).{0,55}(?:inflation|jobs|employment|payrolls|gdp).{0,35}(?:misses? (?:forecasts?|expectations)|weaker than expected|below expectations)'),
 ('China demand',1,r'china.{0,45}(?:unveils?|announces?|launches?).{0,30}stimulus'),
 ('China demand',-1,r'china.{0,50}(?:growth|demand|manufacturing).{0,30}(?:weaker than expected|misses? expectations|below expectations)'),
 ('Risk sentiment',-1,r'\brisk[- ]off\b|\brisk aversion\b'),
 ('Risk sentiment',1,r'\brisk[- ]on\b')
]
def headline_factors(title):
    h=title.lower()
    # Avoid asserting uncertain, speculative or negated changes.
    if re.search(r'\b(?:could|might|may|might not|not|unlikely|scenario|forecast|predicts?|preview|what if|will|whether|expects?|expected to|bets?|odds)\b|\?',h): return []
    matches={}
    for factor,sign,pattern in RULES:
        if re.search(pattern,h): matches.setdefault(factor,set()).add(sign)
    return [(k,next(iter(v))) for k,v in matches.items() if len(v)==1]

def fetch_news():
    now=int(time.time()*1000); items=[]; errors=[]; seen_titles=set()
    for label,url in NEWS_FEEDS.items():
        try:
            req=urllib.request.Request(url,headers={'User-Agent':'FXCommandCentre/8.14 RSS reader'})
            with urllib.request.urlopen(req,timeout=8) as response: root=ET.fromstring(response.read(2000000))
            for item in root.findall('.//item')[:60]:
                title=html.unescape(item.findtext('title','')).strip(); link=item.findtext('link','').strip()
                if not title or not link.startswith('https://'): continue
                try: stamp=int(email.utils.parsedate_to_datetime(item.findtext('pubDate','')).timestamp()*1000)
                except Exception: continue
                if not now-7*86400000<=stamp<=now+300000: continue
                key=re.sub(r'[^a-z0-9]','',title.lower())
                if key in seen_titles: continue
                seen_titles.add(key)
                publisher=item.findtext('source') or label
                relevant= headline_factors(title)
                items.append(dict(title=title[:350],url=link,source=publisher[:100],time=stamp,factors=[dict(name=k,sign=v) for k,v in relevant]))
        except Exception: errors.append(label)
    items.sort(key=lambda x:x['time'],reverse=True)
    # Latest 48h evidence per factor; opposing reports produce mixed (zero).
    evidence={}
    for item in items:
        if item['time']<now-48*3600000: continue
        for f in item['factors']:
            evidence.setdefault(f['name'],{}).setdefault(f['sign'],item)
    factors=[]
    for name,signs in evidence.items():
        sign=next(iter(signs)) if len(signs)==1 else 0
        factors.append(dict(name=name,sign=sign,evidence=[dict(title=x['title'],source=x['source'],time=x['time'],url=x['url']) for x in signs.values()]))
    score=sum(f['sign'] for f in factors)
    bias='Insufficient evidence' if len(factors)<2 else 'Bullish' if score>=2 else 'Bearish' if score<=-2 else 'Mixed / neutral'
    return dict(updated=now,bias=bias,score=score,factors=factors,items=items[:20],errors=errors)

def news_loop():
    global news_snapshot
    while True:
        try:
            result=fetch_news()
            with news_lock: news_snapshot=result
        except Exception: pass
        time.sleep(900)

def refresh():
    global snapshot,error
    while True:
        try:
            rows=[]; charts={}; alerts=[]; strategy_events=[]; ai_chart=[]; ai_events=[]
            for tf,gran in frames.items():
                minutes={'30m':30,'1H':60,'2H':120,'4H':240}[tf]; raw=rolling_m30() if tf=='30m' else candles(gran); series,events=calc(raw,minutes);
                if tf=='30m':
                    strategy_events=calc([c for c in raw if c['complete']],30,2)[1]
                    ai_chart,ai_events=strategy_ai_signals(raw)
                closed=[c for c in series if c['complete']]; a=closed[-1]; b=series[-1]; live=not b['complete']; row=dict(tf=tf,earlyBuy=live and b['new'][0],earlySell=live and b['new'][1],confirmedBuy=a['setup'][0],confirmedSell=a['setup'][1],lastBuy=a['lastBuy'],lastSell=a['lastSell'],atrPips=a['atrPips'],trendUp=a['trendUp'],trendDown=a['trendDown'],reversalBuy=a['reversalBuy'],reversalSell=a['reversalSell'],entryBuy=False,entrySell=False,k=b['k'],d=b['d'],fisher=b['fisher']); rows.append(row); charts[tf]=series[-120:]; alerts.extend(dict(tf=tf,**e) for e in events)
            result=dict(updated=int(time.time()*1000),symbol='OANDA AUD/USD midpoint',rows=rows,charts=charts,alerts=sorted(alerts,key=lambda x:x['time'],reverse=True)[:100]);
            result['strategyAI']=dict(version=2,riskPct=ig_check.STRATEGY_AI_RISK*100,chart=ai_chart[-120:],signals=ai_events,replay=None)
            try:
                bars=replay_bars()
                result['strategyOutcomes'],result['windowComparison']=compare_windows(strategy_events,bars,ai_chart[40]['t']+1800000)
            except Exception as exc:
                result['strategyOutcomes']=None
                print('Original historical replay failed:',type(exc).__name__,flush=True)
            try:
                if len(ai_chart)<41: raise ValueError('Insufficient Strategy A warmup')
                if replay_cache is None or time.monotonic()-replay_at>=120: raise ValueError('M5 replay data unavailable or stale')
                result['strategyAI']['replay']=strategy_ai_replay([e for e in ai_events if e['time']>=max(replay_cache[0]['t'],ai_chart[40]['t']+1800000)],replay_cache,ai_chart[40]['t']+1800000)
            except Exception as exc:
                result['strategyAI']['replayError']=type(exc).__name__+' — M5 replay unavailable'
                print('StrategyAI replay failed:',type(exc).__name__,flush=True)
            with lock: snapshot=result; error=''
        except Exception as e:
            with lock: error=type(e).__name__+' — provider unavailable or configuration missing'
        time.sleep(15)
# Historical export: one calendar month per request, no disk storage.
export_lock=threading.Lock()
def export_month(month):
    start=datetime.datetime.strptime(month,'%Y-%m').replace(tzinfo=datetime.timezone.utc)
    if start.strftime('%Y-%m')!=month or not '2024-09'<=month<='2026-12': raise ValueError('Month outside permitted range')
    end=(start.replace(day=28)+datetime.timedelta(days=4)).replace(day=1)
    start=max(start,datetime.datetime(2024,9,13,tzinfo=datetime.timezone.utc))
    end=min(end,datetime.datetime(2026,12,13,tzinfo=datetime.timezone.utc),datetime.datetime.now(datetime.timezone.utc))
    host='api-fxpractice.oanda.com' if os.getenv('OANDA_ENV','practice')=='practice' else 'api-fxtrade.oanda.com'
    buf=io.StringIO(); writer=csv.writer(buf); writer.writerow(['time_utc','open','high','low','close','volume'])
    cursor=start
    while cursor<end:
        stop=min(cursor+datetime.timedelta(days=14),end)
        params=urllib.parse.urlencode(dict(price='M',granularity='M5',**{'from':cursor.isoformat(),'to':stop.isoformat()},smooth='false'))
        req=urllib.request.Request(f'https://{host}/v3/instruments/AUD_USD/candles?'+params,headers={'Authorization':'Bearer '+os.environ['OANDA_TOKEN']})
        with urllib.request.urlopen(req,timeout=12) as r: data=json.load(r)
        for c in data['candles']:
            t=datetime.datetime.fromisoformat(c['time'][:26]+'+00:00')
            if c['complete'] and cursor<=t<stop: writer.writerow([c['time'],*(c['mid'][k] for k in ('o','h','l','c')),c['volume']])
        cursor=stop
    return buf.getvalue().encode()
class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        parsed=urllib.parse.urlsplit(self.path)
        if parsed.path=='/ig/check':
            with lock:
                events=(snapshot or {}).get('strategyAI',{}).get('signals',[])
                signal=events[-1] if events else None
            ig_check.serve(self,signal)
            return
        if parsed.path in ('/export','/history.csv'):
            secret=os.getenv('EXPORT_PASSWORD','')
            if len(secret)<16: self.send_error(503,'Export disabled: configure EXPORT_PASSWORD (16+ characters)'); return
            expected='Basic '+base64.b64encode(('fx:'+secret).encode()).decode()
            if not hmac.compare_digest(self.headers.get('Authorization',''),expected):
                self.send_response(401); self.send_header('WWW-Authenticate','Basic realm="FX historical export"'); self.send_header('Cache-Control','no-store'); self.end_headers(); return
            if parsed.path=='/export':
                months=[f'{y}-{m:02d}' for y in range(2024,2027) for m in range(1,13) if '2024-09'<=f'{y}-{m:02d}'<='2026-12']
                body=('<!doctype html><meta charset="utf-8"><title>FX history export</title><h1>AUD/USD M5 midpoint CSV</h1><p>Download one month at a time. UTC, completed candles only.</p><ul>'+''.join(f'<li><a href="/history.csv?month={m}">{m}</a></li>' for m in months)+'</ul>').encode()
                self.send_response(200); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(body); return
            month=urllib.parse.parse_qs(parsed.query).get('month',[''])[0]
            if not export_lock.acquire(blocking=False): self.send_error(429,'One export at a time'); return
            try:
                try: body=export_month(month)
                except ValueError: self.send_error(400,'Invalid month'); return
                except Exception: self.send_error(502,'Historical provider request failed'); return
                self.send_response(200); self.send_header('Content-Type','text/csv'); self.send_header('Content-Disposition',f'attachment; filename="AUDUSD_M5_{month}.csv"'); self.send_header('Cache-Control','no-store'); self.send_header('Content-Length',str(len(body))); self.end_headers(); self.wfile.write(body)
            finally: export_lock.release()
            return
        if parsed.path!='/snapshot': self.send_error(404); return
        with lock: data=dict(snapshot) if snapshot and not error else {'error':error}
        with news_lock: data['fundamentals']=news_snapshot
        self.send_response(200 if 'rows' in data else 503); self.send_header('Content-Type','application/json'); self.send_header('Access-Control-Allow-Origin',os.getenv('DASHBOARD_ORIGIN','https://striker6rv.github.io')); self.send_header('Cache-Control','no-store'); self.end_headers(); self.wfile.write(json.dumps(data,allow_nan=False).encode())
if __name__=='__main__':
    threading.Thread(target=news_loop,daemon=True).start(); threading.Thread(target=refresh,daemon=True).start(); ThreadingHTTPServer(('0.0.0.0',int(os.getenv('PORT','8000'))),Handler).serve_forever()
