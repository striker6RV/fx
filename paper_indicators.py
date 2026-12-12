import math,statistics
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
            v=i>=40 and all(x is not None and i-x<=2 for x in last[j]); setup.append(v); new.append(v and not prev[j]); prev[j]=v
            if new[j] and c['complete']:
                stamps[j]=c['t']+minutes*60000; events.append(dict(time=stamps[j],side=['BUY','SELL'][j],price=p))
        out.append(dict(**c,k=k,d=d,fisher=f,trigger=trigger,upper=upper,lower=lower,basis=basis,setup=setup,new=new,lastBuy=stamps[0],lastSell=stamps[1],atrPips=atr*10000 if atr else None,trendUp=e50>e200,trendDown=e50<e200,reversalBuy=f>trigger and lower is not None and p>lower,reversalSell=f<trigger and upper is not None and p<upper))
    return out,events

