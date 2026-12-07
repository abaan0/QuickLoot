"""Single-owner Telegram command interface. All prices are observations, not orders."""
from .market import Quote, now, money, rupees, norm, product_key, record_quote, latest_quotes, history, optimize_basket, quote_rows
from .telegram_v3 import Rejected, Uncertain

HELP='''QUICKLOOT 3.0 | Commands
/today, /food, /grocery, /coupons, /search words
/track Product 500g | 220 (target ₹)
/untrack Product 500g
/watchlist
/quote Product 500g | Zepto | 219 | in
/compare Product 500g
/history Product 500g [| retailer]
/location delivery area or PIN (same scope across quotes)
/basket add Product 500g | 2
/basket remove Product 500g
/basket list, /basket plan, /basket clear
/fees Zepto | 25 (estimated total store fees)
/save deal ID, /saved, /feedback deal ID
/stats, /settings, /pause, /resume
/bought Product | actual saving in ₹
/savings, /help
/purge_retailer confirm (delete connected retailer observations)
Prices are observed, not guaranteed checkout totals. Commands are picked up at the next scan.'''


def fields(args,n):
    parts=[p.strip() for p in args.split('|')]
    if len(parts)!=n or any(not p or len(p)>160 for p in parts): raise ValueError('Use | between fields; see /help.')
    return parts


def amount(x):
    p=money(x)
    if p is None: raise ValueError('Enter a valid rupee amount.')
    return p


def deal_list(core,predicate=lambda d:True):
    day=now().astimezone(__import__('zoneinfo').ZoneInfo('Asia/Kolkata')).date()
    rows=[]
    for d in sorted(core.get('recent',{}).values(),key=lambda d:d['at'],reverse=True):
        try: date=__import__('datetime').datetime.fromisoformat(d['at']).astimezone(__import__('zoneinfo').ZoneInfo('Asia/Kolkata')).date()
        except (ValueError,TypeError): continue
        if date!=day or not predicate(d): continue
        rows.append(f"{d['id']} | {d['category']} | {d['text'][:100]}\n{d['url']}")
        if len(rows)>=8: break
    return '\n\n'.join(rows) if rows else 'No matching deals recorded today.'


def feedback(core,prefs,ident,kind):
    deal=core.get('recent',{}).get(ident)
    if not deal: return 'Deal not found or expired.'
    if kind=='save':
        prefs['saved'][ident]=deal
        while len(prefs['saved'])>100: prefs['saved'].pop(next(iter(prefs['saved'])))
        return 'Saved. Use /saved.'
    # Mute this exact fingerprint, not the entire food/grocery category.
    key=deal['fingerprint']
    if key not in prefs['muted']: prefs['muted'].append(key)
    prefs['muted']=prefs['muted'][-200:]
    return 'Similar exact offer muted. Use /unmute to clear all mutes.'


def execute(text,data,config):
    core,market,prefs,health=(data[s] for s in ('core','market','prefs','health'))
    parts=text.strip().split(maxsplit=1)
    if not parts or not parts[0].startswith('/'): return None
    command=parts[0].split('@')[0].lower(); args=parts[1].strip() if len(parts)>1 else ''
    location=prefs.get('location',config.get('preferred_city','Navi Mumbai'))
    hours=config.get('quote_max_age_hours',2)
    if command in ('/help','/start'): return HELP
    if command=='/track':
        product,target=fields(args,2); key=product_key(product)
        if not key or len(prefs['watch'])>=30 and key not in prefs['watch']: raise ValueError('Watchlist limit: 30 products.')
        prefs['watch'][key]={'product':product,'target':amount(target)}
        return f'Tracking {product} at or below {rupees(prefs["watch"][key]["target"])}. Exact pack sizes only. Automatic checks require a connected source; reported offers can also match.'
    if command=='/untrack':
        key=product_key(args); removed=prefs['watch'].pop(key,None)
        return 'Removed.' if removed else 'Not on your watchlist.'
    if command=='/watchlist':
        lines=[]
        for w in prefs['watch'].values():
            rows=latest_quotes(market,w['product'],location,hours,comparable=False)
            current='; '.join(f'{q.retailer} {rupees(q.price)} ({q.evidence}, {"out of stock" if q.in_stock is False else "stock confirmed" if q.in_stock else "stock unknown"})' for q in rows[:3]) or 'no recent observations'
            lines.append(f'{w["product"]}: target {rupees(w["target"])}\n{current}')
        return '\n\n'.join(lines) or 'Watchlist empty. Use /track Product 500g | 220.'
    if command=='/quote':
        product,retailer,price,stock=fields(args,4)
        if stock.lower() not in ('in','out'): raise ValueError('Stock must be in or out.')
        q=Quote(product,retailer,amount(price),location,now().isoformat(),'manual','manual',stock.lower()=='in')
        record_quote(market,q)
        return f'Recorded {product} at {retailer}: {rupees(q.price)} ({location}, manually observed).'
    if command=='/compare':
        if not args: raise ValueError('Use /compare Product 500g.')
        rows=latest_quotes(market,args,location,hours)
        if not rows: return f'No comparable in-stock observations for {args} at {location} in the past {hours}h. Use /quote or connect a retailer feed.'
        lines=[f'QUICKLOOT | {args}\nLocation: {location} · Observed within {hours}h']
        for q in rows[:10]: lines.append(f'{q.retailer}: {rupees(q.price)} ({q.evidence}; {q.observed[:16]} UTC)')
        if len(rows)>1: lines.append(f'Difference: {rupees(rows[-1].price-rows[0].price)} before fees.')
        else: lines.append('Only one comparable store; no cross-store comparison yet.')
        return '\n'.join(lines)+'\nStock and checkout price can change.'
    if command=='/history':
        p,_,retailer=args.partition('|'); result=history(market,p.strip(),location,retailer.strip() or None)
        if not result:
            reported=[q for q in quote_rows(market,p.strip(),location,30*24) if q.evidence=='reported' and (not retailer.strip() or norm(q.retailer)==norm(retailer.strip()))]
            if reported: return f'Community-reported history only: lowest reported {rupees(min(q.price for q in reported))} across {len(reported)} observations. Stock, price and conditions unverified; not comparable checkout data.'
            return 'No usable 30-day history for that exact product and delivery location.'
        return f'{p.strip()} | 30-day observed history\nLowest: {rupees(result["lowest"])}\nMedian daily/store price: {rupees(result["median"])}\n{result["observations"]} observations across {result["days"]} days. Not an all-time or market-wide price.'
    if command=='/location':
        if not args: return f'Current quote location: {location}'
        if len(args)>60: raise ValueError('Use a short delivery area or PIN, not a street address.')
        prefs['location']=args
        return f'Quote location set to {args}. Old observations remain under their original locations; community region filtering is configured separately.'
    if command=='/fees':
        retailer,fee=fields(args,2); prefs['fees'][norm(retailer)]=amount(fee)
        return f'Estimated total fees for {retailer}: {rupees(amount(fee))}. Include delivery, handling and any other store fees.'
    if command=='/basket':
        action,_,rest=args.partition(' '); action=action.lower(); basket=prefs['basket']
        if action=='add':
            product,qty=fields(rest,2); n=int(qty)
            if not 1<=n<=99 or len(basket)>=25 and product_key(product) not in basket: raise ValueError('Basket: up to 25 products, quantity 1–99.')
            basket[product_key(product)]={'product':product,'quantity':n}; return 'Added to basket.'
        if action=='remove': return 'Removed.' if basket.pop(product_key(rest),None) else 'Item not found.'
        if action=='clear': basket.clear(); return 'Basket cleared.'
        if action in ('list',''):
            return '\n'.join(f'{v["quantity"]} × {v["product"]}' for v in basket.values()) or 'Basket empty.'
        if action=='plan':
            if not basket: return 'Basket empty. /basket add Product 500g | 2'
            if not prefs['fees']: return 'Set estimated fees with /fees Store | 25 before planning.'
            res=optimize_basket(market,{v['product']:v['quantity'] for v in basket.values()},location,prefs['fees'],config.get('basket_max_stores',2),hours)
            if not res['plan']: return 'No complete basket plan from recent, comparable quotes and configured store fees. Missing: '+(', '.join(res['missing']) or 'coverage within allowed store count')
            lines=['QUICKLOOT | Estimated best basket']
            for q,n in res['plan']: lines.append(f'{n} × {q.product} from {q.retailer}: {rupees(q.price*n)}')
            return '\n'.join(lines)+f'\nSubtotal {rupees(res["subtotal"])} + fees {rupees(res["fees"])} = {rupees(res["total"])}\n{res["stores"]} store(s). Excludes unknown minimum-order rules and coupons. Verify in app.'
        return 'Use /basket add, remove, list, plan or clear.'
    if command=='/today': return deal_list(core)
    if command=='/food': return deal_list(core,lambda d:d['category'] in ('Food delivery','Food & snacks'))
    if command=='/grocery': return deal_list(core,lambda d:d['category'] in ('Groceries','Household essentials'))
    if command=='/coupons': return deal_list(core,lambda d:bool(d.get('coupons')) or 'coupon' in d['text'].lower() or 'use code' in d['text'].lower())+'\nReported codes only; expiry and eligibility unverified.'
    if command=='/search': return deal_list(core,lambda d:norm(args) in norm(d['text']))
    if command=='/save': return feedback(core,prefs,args,'save')
    if command=='/feedback': return feedback(core,prefs,args,'mute')
    if command=='/unmute': prefs['muted'].clear(); return 'Offer mutes cleared.'
    if command=='/saved': return '\n\n'.join(f"{d['id']} | {d['text'][:120]}\n{d['url']}" for d in list(prefs['saved'].values())[-10:]) or 'No saved offers.'
    if command in ('/pause','/resume'):
        prefs['paused']=command=='/pause'; return 'Alerts paused. Scans and command replies continue.' if prefs['paused'] else 'Alerts resumed.'
    if command=='/bought':
        product,saving=fields(args,2); prefs['savings'].append({'product':product,'amount':amount(saving),'at':now().isoformat()}); prefs['savings']=prefs['savings'][-500:]
        return 'Recorded your stated saving, not a calculated or verified saving.'
    if command=='/savings':
        month=now().strftime('%Y-%m'); rows=[s for s in prefs['savings'] if s['at'].startswith(month)]
        return f'This month: {rupees(sum(s["amount"] for s in rows))} self-reported savings across {len(rows)} purchases.'
    if command=='/stats':
        lines=['QUICKLOOT | Source health',f'Last scan: {health["last_scan"] or "none"}']
        for name,s in health['sources'].items(): lines.append(f'{name}: {s.get("status","unknown")} | latest post {s.get("newest_published") or "unknown"} | fresh {s.get("fresh",0)} | alerts {s.get("sent",0)} | duplicates {s.get("duplicates",0)} | photos/albums {s.get("photo",0)+s.get("album",0)} | avg age {s.get("average_alert_age_seconds",0)}s')
        return '\n'.join(lines)
    if command=='/purge_retailer':
        if args!='confirm': return 'Use /purge_retailer confirm to delete connected retailer observations. Disable retailer polling first.'
        removed=0
        for section in ('quotes','latest'):
            records=market.get(section,{})
            for k,v in list(records.items()):
                if v.get('evidence')=='retailer': records.pop(k); removed+=1
        prefs.pop('watch_state',None)
        return f'Removed {removed} retailer records (including latest copies). Manual and community observations retained. Disable retailer polling to prevent re-collection.'
    if command=='/settings': return f'Location: {location}\nAlerts: {"paused" if prefs["paused"] else "active"}\nFreshness: {config.get("max_post_age_hours",.25)*60:g} min\nComparison max age: {hours}h\nBasket max stores: {config.get("basket_max_stores",2)}\nWatchlist: {len(prefs["watch"])} products'
    return 'Unknown command. Use /help.'


def process_updates(bot,store,config,limit=30):
    prefs=store.data['prefs']; offset=prefs['offset']
    updates=bot.updates(offset)
    for u in sorted(updates,key=lambda u:u.get('update_id',0))[:limit]:
        uid=u.get('update_id')
        if not isinstance(uid,int) or (offset is not None and uid<offset): continue
        message=u.get('message') or {}; callback=u.get('callback_query') or {}
        cb_message=callback.get('message') or {}
        # Authorize both chat and sender, particularly callback buttons in groups.
        # Private owner chat ID is required for command mutations.
        target=message if message else cb_message
        sender=message.get('from',{}) if message else callback.get('from',{})
        chat=target.get('chat',{})
        owner=getattr(bot,'owner',bot.chat)
        valid=(str(sender.get('id'))==owner and ((chat.get('type')=='private' and str(chat.get('id'))==owner) or (bool(callback) and str(chat.get('id'))==bot.chat)))
        reply=None
        if valid:
            try:
                if callback:
                    kind,_,ident=callback.get('data','').partition(':')
                    reply=feedback(store.data['core'],prefs,ident,kind) if kind in ('save','mute') else 'Unknown action.'
                elif isinstance(message.get('text'),str): reply=execute(message['text'],store.data,config)
            except (ValueError,TypeError) as e: reply=str(e)[:180]
        offset=uid+1; prefs['offset']=offset
        # Persist changes and offset before replies, preventing duplicated mutations
        # if Telegram accepts a reply but the network connection fails.
        store.save('prefs','market')
        if valid and reply:
            try:
                if callback: bot.answer_callback(callback['id'],reply)
                else: bot.message(reply,chat_id=owner)
            except (Rejected,Uncertain): print('COMMAND_REPLY_FAILED')
    return len(updates)
