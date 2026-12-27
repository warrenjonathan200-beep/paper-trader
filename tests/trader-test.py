import json,os,sys,datetime,glob,threading,urllib.request,urllib.error,http.server; sys.path.insert(0,"/opt/paper-trader")
import trader as T
os.makedirs("st",exist_ok=True)
for f in glob.glob("st/*"): os.remove(f)
clock=[datetime.datetime(2026,12,28,9,40,tzinfo=T.NY).timestamp()]; now=lambda:clock[0]
PX={}; EX={}
def q(sym,**k):
    d=datetime.datetime.fromtimestamp(now(),T.NY); o=d.replace(hour=9,minute=30,second=0).timestamp()
    cl=[((d.date()-datetime.timedelta(days=80-i)).isoformat(),100+i*.5) for i in range(80)]
    r=dict(price=PX.get(sym,100.),at=now(),open=o,close=o+6.5*3600,closes=cl,dividends=[],splits=[],name=sym+" Inc",type="EQUITY"); r.update(EX.get(sym,{})); r.update(k); return r
near=lambda a,b,e=.01:abs(a-b)<e
assert T.FEE==T.SLIP==0; z=T.Account(None,now); z.buy("KO",50.,400,"t"); z.sell("KO",50.,1,"t"); assert abs(z.value()-1000)<1e-9 and z.s["costs"]==0      # free as shipped
T.FEE=T.SLIP=.0005      # the rest also checks that costs add up if ever turned on
K=(T.MAX_RISKY,T.STOP,T.KEEP); T.MAX_RISKY=100; T.STOP,T.KEEP=2,0
P=lambda **k:{"summary":"s","portfolio":[{"symbol":a,"percent":b,"reason":"r "+a} for a,b in k.items()]}
def bad(f,*x):
    try: f(*x)
    except (ValueError, TypeError, KeyError) as e: return str(e)
    raise AssertionError("accepted")
a=T.Account("st/a.json",now); st=lambda:json.dumps([a.s["cash"],a.s["positions"],a.s["trades"]])
def due(name):
    a.step({"SPY":q("SPY")}); s=a.slot(); assert s and s.endswith(name),(s,name); a.make_brief(s,{"SPY":q("SPY")}); return s
a.step({"SPY":q("SPY")}); assert a.slot() is None and near(a.hold_value(),999,.02) and a.value()==1000   # too early in the day
clock[0]+=1800; s=due("am"); json.dumps(a.brief)
# answers that break the rules change nothing
b=st()
for ans in (P(AAPL=31),P(AAPL=-5),P(**{k:11 for k in "ABCDEFGHIJ"}),P(**{k:5 for k in "ABCDEFGHIJK"}),{"portfolio":[]},None,[],P(**{"A;B":5}),
            {"summary":"s","portfolio":[{"symbol":"A","percent":5},{"symbol":"a","percent":5}]},P(AAPL=float("nan"))): bad(a.decide,s,ans,"m",q)
for k in (dict(at=now()-3600),dict(price=2.),dict(type="CRYPTOCURRENCY")): EX["ZZ"]=k; bad(a.decide,s,P(ZZ=10),"m",q)
def broken(k): raise OSError
bad(a.decide,s,P(AAPL=10),"m",broken); bad(a.decide,"2020-01-01 am",P(AAPL=10),"m",q); assert st()==b
# a good one
assert a.decide(s,P(AAPL=30,SCHD=30,KO=20),"m",q)==3 and near(a.s["cash"],200,.01) and near(a.value(),1000-800*.001,.02)
bad(a.decide,s,P(AAPL=10),"m",q); assert a.slot() is None                                                # once per slot
# afternoon: trim, add, drop, tiny change ignored
clock[0]+=5*3600; PX["AAPL"]=110.; s=due("pm"); w=a.value(); n=a.decide(s,{**P(AAPL=20,SCHD=29.5,MSFT=15),"sold":{"KO":"done"}},"m",q); tr=a.s["trades"][-n:]
assert [(t["kind"],t["sym"]) for t in tr]==[("SELL","AAPL"),("SELL","KO"),("BUY","MSFT")],tr
assert tr[1]["why"]=="done" and "KO" not in a.s["positions"] and near(a.s["positions"]["AAPL"]["shares"]*110,a.value()*.2,.5) and tr[0]["profit"]>0
# adding to a holding averages the cost
c0=a.s["positions"]["SCHD"]["cost"]
# dividend once, holders only, both sides
clock[0]+=86400-5*3600; ex=int(now()-1800); sh=a.s["positions"]["SCHD"]["shares"]; c=a.s["cash"]; h=a.s["hold"]["shares"]["SPY"]
EX["SCHD"]=dict(dividends=[(ex-91*86400*n,.5) for n in (3,2,1,0)]); EX["SPY"]=dict(dividends=[(ex-91*86400*n,1.) for n in (3,2,1,0)])
for _ in range(3): a.step({"SCHD":q("SCHD"),"SPY":q("SPY"),"KO":q("KO")})
assert near(a.s["cash"]-c,sh*2/365,1e-9) and near(a.s["dividends"],sh*2/365,1e-9) and near(a.s["hold"]["cash"],h*4/365,1e-9)
clock[0]+=3*86400; a.step({"SCHD":q("SCHD")}); assert near(a.s["dividends"],4*sh*2/365,1e-9); clock[0]-=0
m=[(int(now())-30*86400*n,.35) for n in range(12,-1,-1)]; assert near(T.yearly({"dividends":m},now()),4.2,.01) and T.yearly({"dividends":[]},now())==0
r=T.Account("st/a.json",now); a.save(); r=T.Account("st/a.json",now); assert near(r.value(),a.value(),1e-9); r.step({"SCHD":q("SCHD")}); assert near(r.s["dividends"],a.s["dividends"],1e-9)
v=a.value(); PX["MSFT"]=25.; a.step({"MSFT":q("MSFT",splits=[(int(now()-600),4.)])}); assert near(a.value(),v)
a.step({"AAPL":q("AAPL",price=9.)}); assert "AAPL" in a.errors and near(a.value(),v)
PX["SCHD"]=90.; s=due("am"); a.decide(s,P(SCHD=30,AAPL=20,MSFT=15),"m",q); assert a.s["positions"]["SCHD"]["cost"]<c0
clock[0]+=5*3600; s=due("pm"); a.decide(s,P(),"m",q); assert not a.s["positions"] and near(a.value(),a.s["cash"],1e-9)   # all to cash
json.dumps(a.report())
# web: page, status, and only this Pi may trade
w=http.server.ThreadingHTTPServer(("127.0.0.1",8099),T.Web); w.accts={"careful":T.Account(None,now),"wild":a}; threading.Thread(target=w.serve_forever,daemon=True).start()
def hit(p,body=None,h={}):
    try: 
        with urllib.request.urlopen(urllib.request.Request("http://127.0.0.1:8099"+p,body,h),timeout=5) as r: return r.status,r.read()
    except urllib.error.HTTPError as e: return e.code,e.read()
assert hit("/")[0]==200 and set(json.loads(hit("/api/status")[1])["accounts"])=={"careful","wild"} and hit("/../trader.py")[0]==404
assert hit("/api/decision",b"{}")[0]==403 and hit("/api/decision",b"[1]",{"X-Paper-Trader":"ai"})[0]==400 and hit("/api/decision",b"{}",{"X-Paper-Trader":"ai"})[0]==400
# --- safety rules
T.MAX_RISKY,T.STOP,T.KEEP=K; assert K==(40,.08,.95); PX.clear(); EX.clear(); clock[0]=datetime.datetime(2027,3,1,10,5,tzinfo=T.NY).timestamp()
a=T.Account("st/b.json",now); s=due("am"); assert a.brief["safety"]["most_%_in_stocks_now"]==40
for x in (P(SCHD=25,KO=16),P(SCHD=30,KO=30,SGOV=40),P(SCHD=31),P(SGOV=101)): bad(a.decide,s,x,"m",q)
assert not a.s["trades"]; assert a.decide(s,P(SGOV=60,SCHD=25,KO=15),"m",q)==3
R=lambda *k:a.step({x:q(x) for x in ("SPY",)+k})
PX["KO"]=93.; R("KO"); assert "KO" in a.s["positions"]; PX["KO"]=110.; R("KO"); PX["KO"]=101.; R("KO"); assert "KO" not in a.s["positions"] and "Safety" in a.s["trades"][-1]["why"]
clock[0]+=5*3600; s=due("pm"); assert "can't be bought" in bad(a.decide,s,P(SGOV=60,KO=10),"m",q); a.decide(s,P(SGOV=60,SCHD=25,XLV=15),"m",q)
r=T.Account("st/b.json",now); assert r.s["blocked"] and r.s["peak"]==a.s["peak"]      # remembered over a restart
# stops only act on fresh prices in market hours
PX["XLV"]=80.; a.step({"XLV":q("XLV",at=now()-3600)}); assert "XLV" in a.s["positions"]
# a crash: everything but the safe fund is sold, and the AI can't buy back in
a.s["positions"]["SCHD"]["high"]=0; a.s["peak"]=1040.; PX["XLV"]=93.; PX["SCHD"]=97.; R("XLV","SCHD","SGOV")
assert a.s["safe_only"] and list(a.s["positions"])==["SGOV"] and a.value()>930,(a.s["positions"],a.value())
clock[0]+=86400-5*3600; s=due("am"); assert "most allowed right now is 0%" in bad(a.decide,s,P(V=10),"m",q); a.decide(s,P(SGOV=100),"m",q)
PX["SGOV"]=105.; R("SGOV"); assert not a.s["safe_only"]
json.dumps(a.report())
# --- the wild account: no caps, no stops, no floor
PX.clear(); EX.clear(); clock[0]=datetime.datetime(2027,4,1,10,5,tzinfo=T.NY).timestamp()
b=T.Account("st/w.json",now,rules=False); a=T.Account("st/c.json",now); s=due("am"); b.step({"SPY":q("SPY")}); b.make_brief(s,{"SPY":q("SPY")})
PX["TQQQ"]=3.; n0=len(a.s["trades"]); assert b.decide(s,P(TQQQ=100),"m",q)==1; bad(a.decide,s,P(TQQQ=100),"m",q); assert len(a.s["trades"])==n0
PX["TQQQ"]=2.; b.step({"TQQQ":q("TQQQ")}); assert "TQQQ" in b.s["positions"] and not b.s["safe_only"] and b.value()<700
bad(b.decide,s,P(TQQQ=100),"m",q); assert "over" in bad(T.check,P(AA=101),40,(),False) and "too many" in bad(T.check,P(AA=60,BB=60),40,(),False)
# a glitch price is ignored, a real crash is accepted after 5 looks
PX["TQQQ"]=1.; [b.step({"TQQQ":q("TQQQ")}) for _ in range(4)]; assert b.s["prices"]["TQQQ"]==2; b.step({"TQQQ":q("TQQQ")}); assert b.s["prices"]["TQQQ"]==1 and not b.errors
e=T.everything({"careful":a,"wild":b}); json.dumps(e); assert e["accounts"]["wild"]["floor"] is None and e["accounts"]["careful"]["floor"]==950 and len(e["history"][-1])==4
# --- price triggers, partial shares, crypto, lessons
PX.clear(); EX.clear(); clock[0]=datetime.datetime(2027,5,3,10,5,tzinfo=T.NY).timestamp()
a=T.Account("st/t.json",now); b=T.Account("st/u.json",now,rules=False); s=due("am"); b.step({"SPY":q("SPY")}); b.make_brief(s,{"SPY":q("SPY"),"TQQQ":q("TQQQ")},{"TQQQ":[[1]]}); a.make_brief(s,{"SPY":q("SPY"),"TQQQ":q("TQQQ")},{"TQQQ":[[1]]})
assert "TQQQ" not in json.dumps(a.brief) and "TQQQ" in json.dumps(b.brief)
Q=lambda port,wait=(),**k:{"summary":"s","portfolio":list(port),"waiting":list(wait),"lessons":["l1"],**k}; L=lambda sym,pct,**k:dict(symbol=sym,percent=pct,reason="r",**k)
for x in (Q([L("KO",10,stop=101)]),Q([L("KO",10,target=99)]),Q([],[L("KO",10)]),Q([],[L("KO",10,buy_below=101)]),Q([],[L("KO",10,buy_above=99)]),Q([],[L("KO",10,buy_above=105,buy_below=95)]),
          Q([L("KO",25)],[L("PG",20,buy_below=95)]),Q([L("KO",5)],[L("KO",5,buy_below=95)]),Q([L("BTC-USD",5)]),Q([L("KO",5,stop=-3)]),Q([],"x"),Q([],[L("KO",10,buy_below="x")])): bad(a.decide,s,x,"m",q); assert not a.s["trades"]
a.decide(s,Q([L("SGOV",60),L("KO",15,stop=96,target=110)],[L("PG",15,buy_below=95,stop=90),L("V",10,buy_above=104)]),"m",q); assert a.s["lessons"]==["l1"] and len(a.s["waiting"])==2
G=lambda *k:a.step({x:q(x) for x in ("SPY",)+k}); have=lambda:set(a.s["positions"])
G("KO","PG","V"); assert have()=={"SGOV","KO"}
PX["PG"]=94.; G("PG"); assert "PG" in have() and a.s["positions"]["PG"]["stop"]==90 and near(a.s["positions"]["PG"]["shares"]*94,150,1)
r=T.Account("st/t.json",now); assert r.s["waiting"][0]["symbol"]=="V" and r.s["positions"]["KO"]["target"]==110
PX["KO"]=95.9; G("KO"); assert "KO" not in have() and "stop-loss" in a.s["trades"][-1]["why"]
clock[0]+=86400; PX["V"]=120.; G("V"); assert "V" not in have() and not a.s["waiting"]      # expired overnight
s=due("am"); a.decide(s,Q([L("SGOV",60),L("KO",15,target=100)]),"m",q); PX["KO"]=101.; n=len(a.s["trades"]); G("KO"); assert "target" in a.s["trades"][-1]["why"] and "KO" not in have()
G("KO"); assert len(a.s["trades"])==n+1
clock[0]+=3.2*3600; G(); assert a.slot().endswith("mid"); json.dumps(a.report())
# no coins for anyone, but stock-market crypto funds are fine
clock[0]-=3.2*3600; EX["BTC-USD"]=EX["BTC"]=dict(type="CRYPTOCURRENCY"); b.step({"SPY":q("SPY")}); s=b.slot(); b.make_brief(s,{"SPY":q("SPY")})
for x in ("BTC-USD","BTC"): bad(b.decide,s,Q([L(x,10)]),"m",q); bad(b.decide,s,Q([],[L(x,10,buy_below=90)]),"m",q)
assert not b.s["trades"] and not any("USD" in k for k in T.WILD_WATCH); b.decide(s,Q([L("IBIT",100,stop=50)]),"m",q); assert "IBIT" in b.s["positions"]
# --- early looks: optional, capped, for both
PX.clear(); EX.clear(); o=datetime.datetime(2027,6,1,9,30,tzinfo=T.NY).timestamp()
for rules in (True,False):
    clock[0]=o+2000; a=T.Account(None,now,rules=rules); s=due("am"); assert a.brief["early_looks_left_today"]==6
    a.decide(s,Q([L("KO",10)]),"m",q); clock[0]+=3600; a.step({"SPY":q("SPY")}); assert a.slot() is None                 # didn't ask: no extra look
    a.s["plan"]={"day":T.day(now()),"at":None,"watch":["KO"]}; a.notice("PG",["jumped"]); assert a.slot() is None
    clock[0]+=1; a.notice("KO",["jumped 2% quickly"]); s=a.slot(); assert s[-3]==":" and "KO jumped" in a.woken_by
    a.make_brief(s,{"SPY":q("SPY")}); clock[0]+=60; a.step({"SPY":q("SPY")}); assert a.slot()==s and a.brief["early_looks_left_today"]==5
    a.decide(s,Q([L("KO",10)],look_again_minutes=1,wake_me_on=["ko","b@d"]),"m",q); assert a.s["plan"]["watch"]==["KO"] and a.s["decisions"][-1]["why_now"].startswith("KO")
    n=1; clock[0]=o+3.3*3600; s=due("mid"); a.decide(s,Q([L("KO",10)],look_again_minutes=5),"m",q)
    for _ in range(100):
        clock[0]+=60; a.step({"SPY":q("SPY")}); s=a.slot()
        if s: assert s[-3]==":"; n+=1; a.make_brief(s,{"SPY":q("SPY")}); a.decide(s,Q([L("KO",10)],look_again_minutes=15),"m",q)
        if now()>o+5.4*3600: break
    assert n==6,n
    clock[0]=o+86400+2000; s=due("am"); assert a.brief["early_looks_left_today"]==6
base=[[900*k+(int(o)//900-60)*900,100,100.1,99.9,100+.05*(k%2),1000] for k in range(60)]; end=base[-1][0]+900
assert T.signals(base,end)==[] and T.signals([],end)==[] and T.signals(base[:5],end)==[]
assert "jumped" in T.signals(base+[[end+60,102,102,102,102,0]],end+60)[0] and "below" in " ".join(T.signals(base+[[end+60,99.7,99.7,99.7,99.7,0]],end+60))
print("rules ok")
