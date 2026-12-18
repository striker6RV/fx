"""IG Australia live connection verification. No order submission capability."""
import os, json, urllib.request, urllib.parse, urllib.error, threading, time, re, math
import html, hmac, base64

BASE = 'https://api.ig.com/gateway/deal'
STRATEGY_AI_RISK = 0.01
lock = threading.Lock()
cache = None
cache_time = 0.0
session = None
session_time = 0.0
trace = []

class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None

opener = urllib.request.build_opener(NoRedirect)


class CheckError(Exception):
    pass

class HTTPCheckError(CheckError):
    def __init__(self, status, label, code=''):
        self.status=status
        super().__init__('IG HTTP '+str(status)+' · '+label+(' · '+code if code else ''))

def read_list(payload, keys, label):
    for key in keys:
        if isinstance(payload.get(key), list):
            return payload[key]
    raise CheckError(label+' returned an unexpected response; cannot verify exposure.')

def config():
    required = ['IG_API_KEY','IG_USERNAME','IG_PASSWORD','IG_ACCOUNT_ID']
    missing = [key for key in required if not os.getenv(key)]
    if missing:
        raise CheckError('Missing Render variables: ' + ', '.join(missing))
    if os.getenv('IG_ENV','LIVE').upper() != 'LIVE':
        raise CheckError('This verification package is for IG Australia LIVE only.')
    return {key:os.environ[key] for key in required}

def api(path, version, cfg, tokens=None, login=False):
    # Only login POST and read-only GET requests. No trading methods/routes.
    allowed = ('/session','/accounts','/positions','/workingorders','/working-orders')
    if login and path != '/session':
        raise CheckError('Unsupported login route')
    if not login and not (path in allowed or path.startswith('/markets?searchTerm=') or re.fullmatch(r'/markets/[A-Za-z0-9._]{6,30}',path)):
        raise CheckError('Unsupported IG route')
    label=('POST' if login else 'GET')+' '+path.split('?')[0]+' v'+str(version)
    headers = {'X-IG-API-KEY':cfg['IG_API_KEY'],'Version':str(version),
               'Content-Type':'application/json; charset=UTF-8','Accept':'application/json; charset=UTF-8'}
    if tokens: headers.update(tokens)
    body = json.dumps({'identifier':cfg['IG_USERNAME'],'password':cfg['IG_PASSWORD'],'encryptedPassword':False}).encode() if login else None
    req = urllib.request.Request(BASE+path, data=body, headers=headers, method='POST' if login else 'GET')
    try:
        with opener.open(req, timeout=12) as res:
            payload=json.load(res)
            trace.append(label+' — OK')
            return payload, res.headers
    except urllib.error.HTTPError as exc:
        # Do not print request data, broker response body or secrets.
        try:
            code=json.loads(exc.read(8192)).get('errorCode','')
            code=code if re.fullmatch(r'[a-zA-Z0-9_.-]{1,120}',str(code)) else ''
        except Exception: code=''
        trace.append(label+' — HTTP '+str(exc.code))
        raise HTTPCheckError(exc.code,label,code) from None
    except Exception:
        trace.append(label+' — connection/response failure')
        raise CheckError(label+' — IG connection could not be completed. Check network and retry later.') from None

def authenticate(cfg):
    global session, session_time
    if session and time.monotonic()-session_time < 1800:
        return session
    login,headers=api('/session',2,cfg,login=True)
    cst=headers.get('CST'); xst=headers.get('X-SECURITY-TOKEN')
    if not cst or not xst:
        raise CheckError('IG did not return session tokens.')
    active=login.get('currentAccountId') or login.get('accountId')
    if not active:
        active=api('/session',1,cfg,{'CST':cst,'X-SECURITY-TOKEN':xst})[0].get('accountId')
    if active != cfg['IG_ACCOUNT_ID']:
        raise CheckError('Active IG account does not match IG_ACCOUNT_ID. Check the CFD account selected in My IG.')
    session={'CST':cst,'X-SECURITY-TOKEN':xst}; session_time=time.monotonic()
    return session

def market_summary(m):
    ins=m.get('instrument') or {}
    snap=m.get('snapshot') or {}
    rules=m.get('dealingRules') or {}
    return {'epic':ins.get('epic'),'name':ins.get('name'),'type':ins.get('type'),
            'expiry':ins.get('expiry'),'unit':ins.get('unit'),'lotSize':ins.get('lotSize'),
            'contractSize':ins.get('contractSize'),'valueOfOnePip':ins.get('valueOfOnePip'),
            'onePipMeans':ins.get('onePipMeans'),'currencies':[x.get('code') for x in ins.get('currencies',[])],
            'scalingFactor':snap.get('scalingFactor'),'marketStatus':snap.get('marketStatus'),
            'delayTime':snap.get('delayTime'),'bid':snap.get('bid'),'offer':snap.get('offer'),
            'minDealSize':rules.get('minDealSize'),'minNormalStopOrLimitDistance':rules.get('minNormalStopOrLimitDistance')}

def check():
    global session
    cfg=config()
    tokens=authenticate(cfg)
    # Reconfirm selected account each time before reading account-specific positions.
    active=api('/session',1,cfg,tokens)[0].get('accountId')
    if active != cfg['IG_ACCOUNT_ID']:
        session=None
        raise CheckError('Active IG account changed. Verification aborted.')
    acct=next((a for a in api('/accounts',1,cfg,tokens)[0].get('accounts',[]) if a.get('accountId')==active),None)
    if not acct or acct.get('accountType')!='CFD' or acct.get('currency')!='AUD':
        raise CheckError('Selected account is not an AUD-denominated CFD account.')
    if acct.get('status')!='ENABLED':
        raise CheckError('Selected account is not enabled.')
    def read_versioned(path, keys):
        try: result=api(path,2,cfg,tokens)[0]
        except HTTPCheckError as exc:
            if exc.status not in (404,405): raise
            result=api(path,1,cfg,tokens)[0]
        return read_list(result,keys,path)
    positions=read_versioned('/positions',('positions',))
    try: working=read_versioned('/workingorders',('workingOrders','working-orders'))
    except HTTPCheckError as exc:
        if exc.status not in (404,405): raise
        working=read_versioned('/working-orders',('workingOrders','working-orders'))
    candidates=[]; last_search_error=None; search_succeeded=False
    # Explicit percent encoding avoids treating the slash as an unescaped URL delimiter.
    # Fall back to the compact pair name and base currency if the search is unavailable or empty.
    for term in ('AUD/USD','AUDUSD','AUD'):
        try:
            markets=read_list(api('/markets?'+urllib.parse.urlencode({'searchTerm':term}),1,cfg,tokens)[0],('markets',),'AUD/USD market search')
            search_succeeded=True
        except HTTPCheckError as exc:
            if exc.status not in (404,405): raise
            last_search_error=exc
            continue
        candidates=[m for m in markets if m.get('instrumentType')=='CURRENCIES' and re.sub(r'[^A-Z]','',str(m.get('instrumentName','')).upper()).startswith('AUDUSD')]
        if candidates: break
    if not search_succeeded and last_search_error: raise last_search_error
    configured=os.getenv('IG_EPIC','').strip()
    if configured:
        if not re.fullmatch(r'[A-Za-z0-9._]{6,30}',configured):
            raise CheckError('Invalid IG_EPIC format.')
        if configured not in [m.get('epic') for m in candidates]:
            raise CheckError('IG_EPIC does not match an AUD/USD currency market returned by IG.')
        candidates=[m for m in candidates if m.get('epic')==configured]
    summaries=[]
    for m in candidates[:6]:
        epic=m.get('epic','')
        if not re.fullmatch(r'[A-Za-z0-9._]{6,30}',epic): continue
        try: summaries.append(market_summary(api('/markets/'+epic,3,cfg,tokens)[0]))
        except CheckError:
            # Version 1 is documented as well; no orders are sent.
            try: summaries.append(market_summary(api('/markets/'+epic,1,cfg,tokens)[0]))
            except CheckError as exc: summaries.append({'epic':epic,'name':m.get('instrumentName'),'error':str(exc)})
    return {'connected':True,'accountCurrency':acct['currency'],'accountType':acct['accountType'],
            'accountStatus':acct['status'],'positions':len(positions),'workingOrders':len(working),
            'candidates':summaries,'candidateCount':len(candidates),'checked':int(time.time()),
            'execution':'DISABLED — verification only'}

def cached_check():
    global cache, cache_time, session
    with lock:
        if cache is not None and time.monotonic()-cache_time<60:
            return cache
        trace.clear()
        try: cache=check()
        except CheckError as e:
            session=None
            cache={'connected':False,'error':str(e),'checked':int(time.time()),'execution':'DISABLED — verification only'}
        except Exception:
            session=None
            cache={'connected':False,'error':'Unexpected verification error. Check Render configuration.','checked':int(time.time()),'execution':'DISABLED — verification only'}
        cache['trace']=list(trace)
        cache_time=time.monotonic()
        return cache

def esc(value):
    return html.escape(str(value if value is not None else '—'))

def page(data, signal=None):
    t=time.strftime('%Y-%m-%d %H:%M:%S UTC',time.gmtime(data['checked']))
    fields=['epic','name','error','type','expiry','unit','lotSize','contractSize','valueOfOnePip','onePipMeans','currencies','scalingFactor','marketStatus','delayTime','bid','offer','minDealSize','minNormalStopOrLimitDistance']
    rows=''.join('<tr><th>'+esc(f)+'</th>'+''.join('<td>'+esc(m.get(f))+'</td>' for m in data.get('candidates',[]))+'</tr>' for f in fields)
    found='<p>No matching AUD/USD cash currency market was returned. Check IG access.</p>' if not data.get('candidates') else '<div class="scroll"><table>'+rows+'</table></div>'
    content=('<div class="grid"><div>Account check<strong>AUD CFD verified</strong></div><div>Open positions<strong>'+esc(data['positions'])+'</strong></div><div>Working orders<strong>'+esc(data['workingOrders'])+'</strong></div></div><h2>AUD/USD market specifications</h2>'+found+'<p>Confirm the exact mini-contract EPIC, pip value, minimum size and quote scale before enabling any trade execution. Candidate count: '+esc(data.get('candidateCount'))+'.</p>') if data['connected'] else '<p class="bad">'+esc(data['error'])+'</p>'
    diagnostics='<h2>IG API diagnostics</h2><p>Read-only checks; no credentials shown.</p><ul>'+''.join('<li>'+esc(x)+'</li>' for x in data.get('trace',[]))+'</ul>'
    sig='<p>Latest StrategyAI signal: '+esc(signal.get('side'))+' at '+esc(signal.get('price'))+' · '+esc(time.strftime('%Y-%m-%d %H:%M UTC',time.gmtime(signal['time']/1000)))+' (historical/research feed; no order).</p>' if signal else '<p>No StrategyAI signal currently available.</p>'
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>IG live verification</title><style>body{font:16px system-ui;background:#24313c;color:#e9eef5;margin:0}main{max-width:1000px;margin:auto;padding:20px}section{background:#2b3945;border:1px solid #415264;border-radius:12px;padding:18px;margin:14px 0}h1{font-size:24px}h2{font-size:18px}p{color:#b8c7d5;line-height:1.5}.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px}.grid div{padding:12px;background:#31414d;border-radius:8px}.grid strong{display:block;font-size:18px;margin-top:6px}.scroll{overflow:auto}th,td{padding:10px;border-bottom:1px solid #415264;text-align:left;vertical-align:top}.bad{color:#ff9a9a}a{color:#8ab4ff}</style><main><h1>StrategyAI · IG live verification v8.16.2</h1><p>Checked '+esc(t)+' · <strong>ORDER EXECUTION DISABLED</strong></p><section>'+content+'</section><section>'+diagnostics+'</section><section><h2>Strategy rules preserved</h2><p>SELL only · 30m · 1% of remaining allocated capital (A$3,000 initial; A$30 initial planned risk) · 50 pip SL · 75 pip TP · no trailing · 48h maximum · one open position.</p>'+sig+'</section><p>Reload to recheck (60-second cache). This page cannot place, amend or close trades.</p></main></html>').encode()

def serve(handler, signal=None):
    secret=os.getenv('IG_STATUS_PASSWORD','')
    if len(secret)<24:
        handler.send_error(503,'Configure IG_STATUS_PASSWORD (24+ characters) first'); return
    expected='Basic '+base64.b64encode(('igcheck:'+secret).encode()).decode()
    if not hmac.compare_digest(handler.headers.get('Authorization',''),expected):
        handler.send_response(401)
        handler.send_header('WWW-Authenticate','Basic realm="Private IG verification", charset="UTF-8"')
        handler.send_header('Cache-Control','no-store')
        handler.end_headers(); return
    body=page(cached_check(), signal)
    handler.send_response(200)
    handler.send_header('Content-Type','text/html; charset=utf-8')
    handler.send_header('Cache-Control','no-store, private')
    handler.send_header('X-Content-Type-Options','nosniff')
    handler.send_header('X-Frame-Options','DENY')
    handler.send_header('Referrer-Policy','no-referrer')
    handler.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
    handler.send_header('Content-Length',str(len(body)))
    handler.end_headers(); handler.wfile.write(body)
