"""Conservative enrichment on top of the proven v2 classification and location rules."""
from dataclasses import dataclass
import re
from .market import norm, money, digest, product_key, Quote, now, rupees, PACK, MULTIPACK
from urllib.parse import urlsplit, urlunsplit, parse_qsl, urlencode

RETAILERS={'swiggy instamart':'Instamart','instamart':'Instamart','blinkit':'Blinkit','zepto':'Zepto','jiomart':'JioMart','jio mart':'JioMart','bigbasket':'BigBasket','big basket':'BigBasket','swiggy':'Swiggy','zomato':'Zomato','eatclub':'EatClub','eatsure':'EatSure','magicpin':'Magicpin','dmart':'DMart','d mart':'DMart','amazon fresh':'Amazon Fresh','flipkart minutes':'Flipkart Minutes'}
CONDITION=re.compile(r'\b(?:first order|new user|new account|selected users?|minimum order|min(?:imum)? spend|credit card|debit card|coupon|promo code|use code|cashback|membership|members only|buy \d+ get|bogo|buy one get one)\b',re.I)
PRICE=re.compile(r'(?:₹|\brs\.?\s*|\binr\s*)(\d[\d,]*(?:\.\d{1,2})?)',re.I)
EXPLICIT=re.compile(r'\b(?:offer price|deal price|sale price|selling price|now|only|at)\s*[:=]?\s*(?:₹|rs\.?\s*|inr\s*)\s*(\d[\d,]*(?:\.\d{1,2})?)',re.I)
MRP=re.compile(r'\b(?:mrp|was|original price)\s*[:=]?\s*(?:₹|rs\.?\s*|inr\s*)\s*(\d[\d,]*(?:\.\d{1,2})?)',re.I)
PRODUCT=re.compile(r'^\s*(?:product|item)\s*[:=-]\s*(.{3,100})$',re.I|re.M)
COUPON=re.compile(r'\b(?:use\s+code|apply\s+code|promo\s+code|coupon\s+code|coupon)\s*[:=-]?\s*([A-Z0-9][A-Z0-9_-]{3,19})\b',re.I)

def coupon_codes(text):
    return list(dict.fromkeys(m.upper() for m in COUPON.findall(text) if m.casefold() not in ('code','codes','available','valid','offer','discount','applied','apply','eligible','required')))

@dataclass(frozen=True)
class Deal:
    category:str
    location:str
    location_label:str
    retailer:str
    product:str
    price:int|None
    reference:int|None
    conditions:str
    score:int
    fingerprint:str


def extract_prices(text):
    all_prices=[money(v) for v in PRICE.findall(text)]
    explicit={money(v) for v in EXPLICIT.findall(text)}-{None}
    ref={money(v) for v in MRP.findall(text)}-{None}
    # Don't guess from a multi-price caption, a standalone MRP, or a basket total.
    if len(explicit)==1: price=next(iter(explicit))
    elif len(all_prices)==1 and not ref: price=all_prices[0]
    else: price=None
    reference=next(iter(ref)) if len(ref)==1 and price is not None and next(iter(ref))>=price else None
    return price,reference


def match_product(text, watch):
    # Exact name + equivalent pack size; don't infer a product from multi-item
    # or complex multipack advertisements. Restrict matching to the same line.
    matches=[]
    clean_lines=[re.sub(r'https?://\S+',' ',line) for line in text.splitlines()]
    for w in watch.values():
        name=w['product']; key=product_key(name)
        packs=list(PACK.finditer(name))
        if len(packs)==1 and not MULTIPACK.search(name):
            base=norm(name[:packs[0].start()]+' '+name[packs[0].end():])
            for line in clean_lines:
                if not base or MULTIPACK.search(line): continue
                sizes=list(PACK.finditer(line))
                if len(sizes)!=1: continue
                m=sizes[0]
                # Same name phrase immediately beside the pack, or separated by
                # benign punctuation; equivalent g/kg or ml/l quantities allowed.
                before=norm(line[:m.start()]); after=norm(line[m.end():])
                if ((' '+before+' ').endswith(' '+base+' ') or (' '+after+' ').startswith(' '+base+' ')) and product_key(base+' '+m.group())==key:
                    matches.append(name); break
        elif ' '+norm(name)+' ' in ' '+norm(text)+' ': matches.append(name)
    if len(matches)==1: return matches[0]
    if matches: return ''
    m=PRODUCT.search(text)
    if m:
        label=m.group(1).strip()
        return label if not PRICE.search(label) else label[:PRICE.search(label).start()].strip(' -:|')
    # Conservative untracked discovery: one size and one price on a short line,
    # no conditions/second product, and a known retailer elsewhere in the post.
    if not retailer_name(text) or CONDITION.search(text): return ''
    candidates=[]
    for line in clean_lines:
        prices=list(PRICE.finditer(line)); sizes=list(PACK.finditer(line))
        if len(prices)!=1 or len(sizes)!=1 or MULTIPACK.search(line) or sizes[0].end()>prices[0].start(): continue
        title=line[:prices[0].start()].strip(' -:|₹')
        title=re.sub(r'\b(?:loot|deal|offer|now|only|at)\s*$','',title,flags=re.I).strip(' -:|')
        for label in sorted(RETAILERS,key=len,reverse=True):
            title=re.sub(r'^'+re.escape(label)+r'\b\s*[-:|]*\s*','',title,flags=re.I)
        if 5<=len(title)<=100 and len(norm(title).split())>=2 and not re.search(r'[+&/]|\band\b',title,re.I): candidates.append(title)
    return candidates[0] if len(candidates)==1 else ''


def retailer_name(text):
    t=norm(text)
    found=[]
    for k,v in RETAILERS.items():
        if ' '+k+' ' in ' '+t+' ': found.append(v)
    if 'Instamart' in found: found=[x for x in found if x!='Swiggy']
    return found[0] if len(set(found))==1 else ''


def location_decision(text, config, assessor=None):
    if assessor is None:
        from .location import assess_location as assessor
    loc=assessor(text,preferred_pincodes=config.get('preferred_pincodes'),strict=config.get('strict_location',True),allow_unknown=config.get('allow_unknown_location',True))
    if not loc.allowed: return loc.status,loc.label,False
    # Location mentions alone are weaker than reported availability. Conflicting
    # outside-only restrictions are conservatively rejected even if a local PIN appears.
    from .location import OTHER_AREAS, LOCAL_AREAS
    clean=re.sub(r'https?://\S+',' ',text.casefold())
    if config.get('strict_location',True):
        for city in OTHER_AREAS:
            if re.search(r'\b(?:only|exclusively)\s+(?:available\s+)?(?:in\s+|at\s+|for\s+)?'+re.escape(city)+r'\b|\b'+re.escape(city)+r'\s+only\b',clean):
                return 'blocked','Conflicting outside-region restriction',False
    if loc.status=='local' and 'local area mentioned'==loc.reason:
        local='|'.join(re.escape(x) for x in sorted(LOCAL_AREAS,key=len,reverse=True))
        strong=re.search(r'\b(?:available|works|working|valid|live|delivery|outlet|location|only|in|at|near)\s+(?:in\s+|at\s+|for\s+)?(?:'+local+r')\b|(?:^|\n)\s*(?:'+local+r')\s*[:\n-]',clean)
        if not strong:
            return 'unknown','Local name mentioned; availability unconfirmed',bool(config.get('allow_unknown_location',True))
    label=loc.label
    if loc.status=='local' and loc.reason.startswith('local PIN:'):
        label += ' ('+loc.reason+')'
    return loc.status,label,True


# Match product phrases, not individual food words inside appliance names.
# Normalize punctuation and OCR line breaks first. Reject mixed appliance posts
# conservatively rather than accidentally reporting an appliance as a grocery.
APPLIANCE = re.compile(r'\b(?:rice cookers?|pressure cookers?|electric cookers?|slow cookers?|multi cookers?|multicookers?|induction stoves?|electric kettles?|electric hot pots?|sandwich makers?|bread makers?|coffee makers?|coffee machines?|air fryers?|airfryers?|microwave ovens?|food processors?|mixer grinders?|juicer machines?|toasters?)\b')


def classify_v3(text, classifier=None):
    if APPLIANCE.search(norm(re.sub(r'https?://\S+', ' ', text))):
        return None
    if classifier is None:
        from .filtering import classify as classifier
    # Safe narrow exemptions, not general removal of blocked product terms.
    cleaned=re.sub(r'\boven[- ]baked\b','baked',text,flags=re.I)
    cleaned=re.sub(r'\b(?:free|complimentary)\s+cookware\b','free bonus',cleaned,flags=re.I)
    decision=classifier(cleaned,preferred_city='')
    if not decision.category: return None
    t=norm(text)
    retailer=retailer_name(text)
    if retailer in ('Swiggy','Zomato','EatClub','EatSure','Magicpin') and decision.category=='Food & snacks': return 'Food delivery'
    if decision.category=='Food & snacks' and re.search(r'\b(?:milk|curd|paneer|bread|eggs|rice|atta|butter|cheese|yogurt|yoghurt)\b',t) and not re.search(r'\b(?:milkshake|chocolate|ice cream|cake|sandwich|pizza)\b',t): return 'Groceries'
    return decision.category


def canonical_link(link):
    try:
        p=urlsplit(link)
        query=[(k,v) for k,v in parse_qsl(p.query,keep_blank_values=True) if not k.casefold().startswith('utm_') and k.casefold() not in ('fbclid','gclid')]
        return urlunsplit((p.scheme,p.netloc.casefold(),p.path,urlencode(sorted(query)),''))
    except ValueError: return link


def enrich(post,text,config,prefs,*,classifier=None):
    loc,label,allowed=location_decision(text,config)
    if not allowed: return None,'location'
    category=classify_v3(text,classifier)
    if not category: return None,'classification'
    retailer=retailer_name(text)
    product=match_product(text,prefs.get('watch',{}))
    price,reference=extract_prices(text)
    condition=CONDITION.search(text)
    # Preserve full condition-bearing text in identity to avoid false duplicates.
    conditions='See original offer conditions' if condition else ''
    if product and retailer and price is not None and not conditions:
        fp=digest('structured',product_key(product),retailer,price,loc, label)
    else:
        fp=digest('text',norm(re.sub(r'https?://\S+',' ',text)),canonical_link(post.offer))
    score={'local':30,'nationwide':22,'metro':12,'unknown':5}.get(loc,0)
    score+=20 if product and any(product_key(w['product'])==product_key(product) for w in prefs.get('watch',{}).values()) else 5
    if reference and price is not None and reference>price: score+=min(25,int((reference-price)/reference*35))
    if post.published: score+=max(0,15-int((now()-post.published).total_seconds()/60))
    score+=min(10,int(config.get('source_scores',{}).get(post.source,5)))
    return Deal(category,loc,label,retailer,product,price,reference,conditions,max(0,min(100,score)),fp),''


def reported_quote(post,deal):
    # Reported prices are not retailer stock checks and cannot enter basket totals.
    if not deal.product or not deal.retailer or deal.price is None or not post.published: return None
    return Quote(deal.product,deal.retailer,deal.price,'Navi Mumbai' if deal.location=='local' else deal.location,post.published.isoformat(),post.id,'reported',None,post.offer or post.url,deal.reference,deal.conditions)
