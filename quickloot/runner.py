"""QuickLoot v3 production entrypoint; old CLI retained for migration and rollback."""
import argparse
import json
import os
import sys
import time
from datetime import timedelta
from pathlib import Path
from zoneinfo import ZoneInfo
from dotenv import load_dotenv
from .market import now, timestamp, digest, product_key, record_quote, prune_market, latest_quotes, rupees
from .storage_v3 import Store, StoreError, prune_core
from .sources_v3 import collect, download_image, ocr
from .intelligence_v3 import enrich, reported_quote, coupon_codes
from .telegram_v3 import Telegram, Rejected, Uncertain, keyboard, clip
from .commands_v3 import process_updates
from .retailers import Instamart, RetailerError, fetch_feed

DEFAULTS={'source_adaptive':False,'health_alerts_enabled':True,'source_low_interval_minutes':10,'source_stale_hours':6,'ocr_enabled':True,'ocr_budget':4,'max_images':3,'quote_max_age_hours':2,'basket_max_stores':2,'retailer_poll_minutes':30,'max_retailer_queries':3,'commands_enabled':True,'source_scores':{},'max_alerts_per_run':12,'max_post_age_hours':.25,'allow_unknown_location':True,'strict_location':True,'preferred_city':'Navi Mumbai'}


def config_read():
    data=json.loads(Path('config.json').read_text())
    overlay=Path('quickloot_v3.json')
    config={**DEFAULTS,**data,**(json.loads(overlay.read_text()) if overlay.exists() else {})}
    channels=config.get('channels')
    if not isinstance(channels,list) or not channels or len(channels)>20 or len(set(channels))!=len(channels) or not all(isinstance(c,str) and c and c.replace('_','').isalnum() for c in channels): raise ValueError('Invalid channels')
    for k,lo,hi in [('max_post_age_hours',1/60,1),('max_alerts_per_run',1,30),('ocr_budget',0,12),('max_images',1,5),('quote_max_age_hours',.1,24),('basket_max_stores',1,3),('retailer_poll_minutes',15,1440),('max_retailer_queries',1,10),('source_low_interval_minutes',5,10),('source_stale_hours',1,168)]:
        if type(config[k]) not in (int,float) or not lo<=config[k]<=hi: raise ValueError('Invalid config: '+k)
        if k in ('max_alerts_per_run','ocr_budget','max_images','basket_max_stores','max_retailer_queries') and type(config[k]) is not int: raise ValueError('Expected integer: '+k)
    return config


def fresh(post,config):
    return post.published is not None and -60<=(now()-post.published).total_seconds()<=config['max_post_age_hours']*3600


def choose_channels(config,health):
    # Never adapt unless explicitly enabled. A 10m ceiling preserves a chance of
    # catching 15m flash offers, but cannot guarantee delivery during queue delays.
    due=[]
    for name in config['channels']:
        s=health['sources'].get(name,{})
        last=timestamp(s.get('last_fetch'))
        last_fresh=timestamp(s.get('last_fresh') or s.get('first_fetch'))
        quiet=last_fresh is not None and now()-last_fresh>=timedelta(hours=24)
        interval=config['source_low_interval_minutes'] if config['source_adaptive'] and quiet else 5
        if interval==5 or last is None or (now()-last).total_seconds()>=interval*60-5: due.append(name)
    return due


def source_status(health,config,results,errors):
    for name,posts in results.items():
        s=health['sources'].setdefault(name,{})
        newest=max((p.published for p in posts if p.published),default=None)
        newest_id=max((int(p.id.rsplit('/',1)[1]) for p in posts),default=0)
        s['scans']=s.get('scans',0)+1
        s['last_fetch']=now().isoformat(); s.setdefault('first_fetch',s['last_fetch']); s['errors_consecutive']=0
        s['posts']=s.get('posts',0)+len(posts)
        fresh_count=sum(fresh(p,config) and int(p.id.rsplit('/',1)[1])>s.get('latest_id',0) for p in posts)
        s['fresh']=s.get('fresh',0)+fresh_count
        if fresh_count: s['last_fresh']=now().isoformat()
        if newest_id>s.get('latest_id',0): s['last_new']=now().isoformat(); s['latest_id']=newest_id
        s['newest_published']=newest.isoformat() if newest else None
        age=(now()-newest).total_seconds()/3600 if newest else float('inf')
        s['status']='stale_preview' if age>config['source_stale_hours'] else 'ok'
        if s['status']=='stale_preview': print(f'SOURCE_STALE {name} newest_age_hours={age:.1f}')
        print(f'SOURCE {name} posts={len(posts)} new_fresh={fresh_count} status={s["status"]}')
    for name in errors:
        s=health['sources'].setdefault(name,{})
        s['last_fetch']=now().isoformat(); s['status']='fetch_failed'; s['errors_consecutive']=s.get('errors_consecutive',0)+1
        print(f'SOURCE_ERROR {name}')


def source_quality(s):
    # Heuristic, not a calibrated reliability probability. Avoid strong scores
    # on a tiny sample, penalize stale/failed previews and repeated copies.
    if s.get('scans',0)<12: return 5
    scans=s['scans']; qualifying=s.get('qualifying',0); duplicates=s.get('duplicates',0)
    score=5+min(2,s.get('fresh',0)/scans*8)
    if qualifying: score+=min(2,s.get('sent',0)/qualifying*2)-min(2,duplicates/qualifying*2)
    if s.get('status')=='stale_preview': score-=2
    if s.get('status')=='fetch_failed': score-=min(4,s.get('errors_consecutive',1))
    return max(0,min(10,round(score)))


def delivery(store,bot,ident,send,*,post_id=None,fingerprint=None):
    """Persist an intent before external send; ambiguous outcomes are not retried."""
    core=store.data['core']; ledger=core['delivery']; old=ledger.get(ident,{})
    if old.get('status') in ('pending','delivered','uncertain'): return 'suppressed'
    if old.get('attempts',0)>=2: return 'suppressed'
    retry_at=timestamp(old.get('retry_at'))
    if retry_at and now()<retry_at: return 'deferred'
    ledger[ident]={'status':'pending','at':now().isoformat(),'attempts':old.get('attempts',0)+1}
    store.save('core')
    try:
        result,mode=send()
    except Rejected as e:
        ledger[ident].update(status='failed',code=e.code,at=now().isoformat(),retry_at=(now()+timedelta(seconds=e.retry_after)).isoformat())
        store.save('core'); print(f'DELIVERY_REJECTED {e.code}'); return 'failed'
    except Uncertain:
        ledger[ident].update(status='uncertain',at=now().isoformat())
        store.save('core'); print('DELIVERY_UNCERTAIN; not retrying'); return 'uncertain'
    ids=[r.get('message_id') for r in result] if isinstance(result,list) else [result.get('message_id')] if isinstance(result,dict) else []
    ledger[ident].update(status='delivered',at=now().isoformat(),mode=mode,message_ids=ids)
    if post_id: core['seen'][post_id]=now().isoformat()
    if fingerprint: core['sent_hashes'][fingerprint]=now().isoformat()
    store.save('core')
    return mode


OCR_MARKER = '[Image text, may contain errors]'


def display_body(text):
    # OCR is internal evidence, not notification copy. Preserve the original
    # caption (and any watchlist prefix), but never display the OCR dump.
    return text.split(OCR_MARKER, 1)[0].strip() or 'Product details are in the original image or source post.'


def render(post,deal,text,ident):
    text = display_body(text)
    head=f'QUICKLOOT | {deal.category}'+(f' · {deal.retailer}' if deal.retailer else '')
    price=''
    if deal.price is not None:
        price='\nReported price: '+rupees(deal.price)
        if deal.reference: price+=' | reference '+rupees(deal.reference)
    timing=post.published.astimezone(ZoneInfo('Asia/Kolkata')).strftime('%d %b %I:%M %p IST')
    footer=f'\n\n{deal.location_label}\nPosted {timing} · Score {deal.score}/100 (heuristic)\nPrice/stock unverified.'
    if deal.conditions: footer+=' Conditions apply.'
    coupons=coupon_codes(text)
    if coupons: footer+='\nReported code(s): '+', '.join(coupons[:3])
    footer+=f'\nID: {ident}\nOriginal: {post.url}'
    # Source and deal ID retained even when the body must be shortened.
    link=f'\nOffer (unverified): {post.offer}' if post.offer else ''
    full=head+price+'\n\n'+text[:1700]+footer+link
    caption_head=head+price+'\n\n'
    caption_footer=footer+link
    if len(caption_footer.encode('utf-16-le'))//2>600: caption_footer=footer
    budget=max(0,1024-len((caption_head+caption_footer).encode('utf-16-le'))//2)
    return full,caption_head+clip(text,budget)+caption_footer


def retailer_scan(store,config,deadline):
    data=store.data; prefs=data['prefs']; health=data['health']; market=data['market']
    location=prefs.get('location',config['preferred_city']); configured=os.getenv('QUICKLOOT_RETAILER_LOCATION','')
    enabled=os.getenv('QUICKLOOT_RETAILER_ENABLED','').lower()=='true'
    if not enabled: return False
    if os.getenv('QUICKLOOT_RETAILER_DATA_APPROVED','').lower()!='true':
        print('RETAILER_DISABLED: provider permission for automated monitoring and retention not confirmed'); return True
    # A label must represent the same specific delivery area across providers.
    if not configured or configured!=location:
        print('RETAILER_DISABLED: configured delivery location does not match /location'); return True
    last=timestamp(health.get('last_retailer_poll'))
    if last and (now()-last).total_seconds()<config['retailer_poll_minutes']*60: return False
    health['last_retailer_poll']=now().isoformat()
    failed=False; quotes=[]; feed=os.getenv('QUICKLOOT_PRICE_FEED_URL',''); token=os.getenv('SWIGGY_MCP_ACCESS_TOKEN',''); address=os.getenv('SWIGGY_ADDRESS_ID','')
    if feed:
        try: quotes.extend(fetch_feed(feed,os.getenv('QUICKLOOT_PRICE_FEED_TOKEN',''),location))
        except RetailerError: print('RETAILER_FEED_ERROR'); failed=True
    if token and address and time.monotonic()<deadline-40:
        products=list(dict.fromkeys([v['product'] for v in prefs['watch'].values()]+[v['product'] for v in prefs['basket'].values()]))
        if products:
            cursor=health.get('retailer_cursor',0)%len(products)
            ordered=products[cursor:]+products[:cursor]; queried=0
            try:
                with Instamart(token,address,location) as api:
                    for p in ordered[:config['max_retailer_queries']]:
                        if time.monotonic()>deadline-25: break
                        quotes.extend(api.search(p)); queried+=1
            except RetailerError: print('INSTAMART_ERROR: access or search failed'); failed=True
            health['retailer_cursor']=(cursor+queried)%len(products)
    if not feed and not(token and address): print('RETAILER_ENABLED_WITHOUT_CREDENTIALS'); failed=True
    for q in quotes: record_quote(market,q)
    health['retailer_status']='error' if failed else 'ok'; print(f'RETAILER_QUOTES {len(quotes)}')
    store.save('health','market')
    return failed


def watch_alerts(store,bot,config,deadline):
    data=store.data; prefs=data['prefs']; market=data['market']; core=data['core']; errors=0
    if prefs['paused']: return 0
    location=prefs.get('location',config['preferred_city'])
    # Alert once per observed target crossing; meaningful price changes can re-alert.
    status=prefs.setdefault('watch_state',{}); active=set()
    for k,w in prefs['watch'].items():
        for q in latest_quotes(market,w['product'],location,config['quote_max_age_hours'],comparable=False,evidence=('manual','retailer')):
            if q.evidence=='reported': continue  # community alerts already carry original report
            key=digest(k,q.retailer,location,q.evidence)
            if q.in_stock is False or q.conditions or q.price>w['target']:
                status.pop(key,None); continue
            active.add(key)
            if status.get(key,{}).get('price')==q.price: continue
            if time.monotonic()>deadline-20: continue
            text=f'QUICKLOOT | Watchlist target reached\n{q.product}\n{q.retailer}: {rupees(q.price)} (target {rupees(w["target"])})\n{location} · {q.evidence}\n'+('Stock reported available at observation time.' if q.in_stock is True else 'Stock unverified.')+' Verify checkout price.'
            ident=digest('watch',key,q.price,q.observed)
            result=delivery(store,bot,ident,lambda:(bot.message(text),'text'))
            if result in ('text','suppressed','uncertain'):
                status[key]={'price':q.price,'at':now().isoformat()}; store.save('prefs')
            if result in ('failed','uncertain'): errors+=1
    for k in list(status):
        dt=timestamp(status[k].get('at'))
        if not dt or now()-dt>timedelta(days=30): status.pop(k,None)
    return errors


def scan(config,store,bot=None,dry=False):
    deadline=time.monotonic()+205
    data=store.load(); core=data['core']; market=data['market']; prefs=data['prefs']; health=data['health']
    if not dry:
        prune_core(core); prune_market(market)
        # On migration the first command save commits all sections, preserving v2 history.
        if config['commands_enabled']:
            try: process_updates(bot,store,config,limit=10)
            except (Rejected,Uncertain): print('COMMAND_POLL_FAILED; scanner continues')
    due=choose_channels(config,health) if not dry else config['channels']
    results,errors=collect(due); source_status(health,config,results,errors)
    config={**config,'source_scores':{**{name:source_quality(s) for name,s in health['sources'].items()},**config.get('source_scores',{})}}
    posts=[p for rows in results.values() for p in rows]
    if not core['initialized'] and not dry and posts:
        for p in posts: core['seen'][p.id]=now().isoformat()
        core['initialized']=True; store.save('core','health'); print('BOOTSTRAP: existing posts recorded without historical alerts'); posts=[]
    candidates=[]; counts={'seen':0,'stale':0,'location':0,'classification':0,'duplicates':0,'sent':0,'photo':0,'album':0,'errors':0,'deferred':0}
    image_budget=config['ocr_budget']
    for post in sorted(posts,key=lambda p:p.published or now()-timedelta(days=365),reverse=True):
        if time.monotonic()>deadline-35: counts['deferred']+=1; continue
        if post.id in core['seen'] and not dry: counts['seen']+=1; continue
        if not fresh(post,config):
            counts['stale']+=1
            if post.published and (now()-post.published).total_seconds()>config['max_post_age_hours']*3600: core['seen'][post.id]=now().isoformat()
            continue
        text=post.text; images=[]; decision,reason=enrich(post,text,config,prefs)
        # OCR only when needed: image-only, unknown product/price, or unclassified.
        if not dry and config['ocr_enabled'] and image_budget and post.images and reason!='location' and (not decision or decision.price is None or not decision.product):
            for url in post.images[:min(2,image_budget)]:
                if time.monotonic()>deadline-40: break
                image_budget-=1; image=download_image(url)
                if image: images.append((url,image)); extra=ocr(image)
                else: extra=''
                if extra.strip(): text=(text+'\n[Image text, may contain errors]\n'+extra).strip()
            if text!=post.text: decision,reason=enrich(post,text,config,prefs)
        if not decision:
            counts[reason]+=1
            hs=health['sources'].setdefault(post.source,{}); hs[reason]=hs.get(reason,0)+1
            # Failed image-only extraction may be retried while fresh.
            if reason=='location' or not post.images or (decision is None and text!=post.text): core['seen'][post.id]=now().isoformat()
            continue
        q=reported_quote(post,decision)
        if q: record_quote(market,q)
        candidates.append((decision,post,text,dict(images)))
        hs=health['sources'].setdefault(post.source,{}); hs['qualifying']=hs.get('qualifying',0)+1
    candidates.sort(key=lambda row:(row[0].score,row[1].published),reverse=True)
    recent=core.setdefault('recent',{})
    from .filtering import fingerprint as legacy_fingerprint
    for deal,post,text,images in candidates:
        if dry:
            print(f'MATCH {deal.category} {deal.location} {post.url} score={deal.score}'); continue
        if time.monotonic()>deadline-25 or counts['sent']>=config['max_alerts_per_run']: counts['deferred']+=1; continue
        oldfp=legacy_fingerprint(post.text or text); ident=digest('deal',deal.fingerprint)
        if deal.fingerprint in core['sent_hashes'] or oldfp in core['legacy_hashes'] or deal.fingerprint in prefs['muted']:
            core['seen'][post.id]=now().isoformat(); counts['duplicates']+=1
            hs=health['sources'].setdefault(post.source,{}); hs['duplicates']=hs.get('duplicates',0)+1
            continue
        if core['delivery'].get(ident,{}).get('status') in ('pending','uncertain','delivered'):
            core['seen'][post.id]=now().isoformat(); counts['duplicates']+=1
            hs=health['sources'].setdefault(post.source,{}); hs['duplicates']=hs.get('duplicates',0)+1
            continue
        if prefs['paused']:
            core['seen'][post.id]=now().isoformat(); continue
        # Download original bytes only for qualifying alerts. OCR image cache is reused.
        photos=[]
        for url in post.images[:config['max_images']]:
            if time.monotonic()>deadline-25: break
            image=images.get(url) or download_image(url)
            if image: photos.append(image)
        if not fresh(post,config): counts['stale']+=1; core['seen'][post.id]=now().isoformat(); continue
        short=ident[:12]
        w=prefs['watch'].get(product_key(deal.product)) if deal.product else None
        if w and deal.price is not None and deal.price<=w['target'] and not deal.conditions:
            text='WATCHLIST TARGET REACHED (reported) · '+rupees(w['target'])+'\n'+text
        full,caption=render(post,deal,text,short)
        recent[short]={'id':short,'at':now().isoformat(),'category':deal.category,'text':display_body(text)[:500],'url':post.url,'fingerprint':deal.fingerprint,'conditions':deal.conditions,'coupons':coupon_codes(post.text)}
        def send(): return bot.send(full,caption,photos,keyboard(short,post.offer,post.url))
        outcome=delivery(store,bot,ident,send,post_id=post.id,fingerprint=deal.fingerprint)
        if outcome in ('photo','album','text'):
            counts['sent']+=1; s=health['sources'].setdefault(post.source,{})
            s['sent']=s.get('sent',0)+1; s['last_alert_age_seconds']=round((now()-post.published).total_seconds(),1); s[outcome]=s.get(outcome,0)+1
            s['average_alert_age_seconds']=round((s.get('average_alert_age_seconds',0)*(s['sent']-1)+s['last_alert_age_seconds'])/s['sent'],1)
            if outcome!='text': counts[outcome]+=1
            print(f'SENT {post.url} mode={outcome} age_seconds={s["last_alert_age_seconds"]}')
            time.sleep(.25)
        elif outcome in ('failed','uncertain'): counts['errors']+=1
    if not dry:
        for k in sorted(recent,key=lambda k:recent[k]['at'])[:-300]: recent.pop(k,None)
        # Store no-op core writes are skipped, health tracked separately.
        health['last_scan']=now().isoformat()
        for k,v in counts.items(): health['totals'][k]=health['totals'].get(k,0)+v
        store.save()
        if time.monotonic()<deadline-35:
            if retailer_scan(store,config,deadline): counts['errors']+=1
            counts['errors']+=watch_alerts(store,bot,config,deadline)
            if config.get('health_alerts_enabled') and not prefs['paused'] and time.monotonic()<deadline-20:
                states=[health['sources'].get(c,{}).get('status') for c in config['channels']]
                if states and all(s in ('stale_preview','fetch_failed') for s in states):
                    ident=digest('health',now().astimezone(ZoneInfo('Asia/Kolkata')).date())
                    outcome=delivery(store,bot,ident,lambda:(bot.message('QuickLoot source health: all configured previews are stale or unavailable. This may reflect quiet channels or delayed previews. Use /stats to inspect.'),'text'))
                    if outcome in ('failed','uncertain'): counts['errors']+=1
        store.save()
    print('SCAN_SUMMARY '+json.dumps(counts,sort_keys=True)+f' source_errors={len(errors)}')
    return int(bool(errors or counts['errors'] or (due and not results)))


def main():
    parser=argparse.ArgumentParser(); parser.add_argument('--dry-run',action='store_true'); args=parser.parse_args()
    load_dotenv(); config=config_read(); store=Store()
    bot=None if args.dry_run else Telegram(os.getenv('TELEGRAM_BOT_TOKEN','').strip(),os.getenv('TELEGRAM_CHAT_ID','').strip(),owner=os.getenv('QUICKLOOT_OWNER_CHAT_ID','').strip() or None)
    with store.lease(readonly=args.dry_run): return scan(config,store,bot,args.dry_run)

if __name__=='__main__':
    try: raise SystemExit(main())
    except (StoreError,ValueError,RuntimeError,OSError) as e:
        # Error class only: never log credential-bearing URL or response body.
        print('QUICKLOOT_ERROR '+type(e).__name__,file=sys.stderr); raise SystemExit(1) from None
